"""Dynamic rows through the real pipeline and manual translation, with synthetic inputs."""
from collections import OrderedDict
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import numpy as np
import pytest

from linguaglass import quick_text
from linguaglass.dml_translation import DmlTranslator
from linguaglass.glossary import Term
from linguaglass.languages import DEFAULT_PAIR
from linguaglass.output_guard import checked_result
from linguaglass.pipeline import Pipeline
from linguaglass.translation import LocalTranslator
from linguaglass.types import Box, CaptureRegion, OCRLine


AREA = CaptureRegion(0, 0, 500, 200)
METERS = ("12345", "18.0 MB", "20.6 GB ( 4.0 GB )", "3.72 GHz", "CPU 89%", "52％")
WORDS = {"Memory": "内存", "Iron": "铁", "Gold": "黄金", "one": "一"}
LOOP = "维基百科中的相关条目" * 4


@pytest.fixture
def live(qt_application):
    state = SimpleNamespace(page=0, pages={}, ready=[], calls=[], errors=[], opened=[], release=Event())
    state.release.set()

    class Capture:
        def grab(self, region):
            return np.full((200, 500, 4), 60 * state.page, dtype=np.uint8)

        def close(self):
            pass

    class Translator:
        def __init__(self):
            state.opened.append(True)

        def translate(self, batch):
            state.calls.append(tuple(batch))
            assert state.release.wait(5)
            return [WORDS[s] for s in batch]

    def wait(predicate):
        deadline = monotonic() + 4
        while monotonic() < deadline:
            qt_application.processEvents()
            assert not state.errors
            if predicate():
                return
            sleep(.005)
        raise AssertionError((state.page, state.ready, state.calls))

    def show(*texts):
        page = state.page + 1
        state.pages[page] = [OCRLine(t, Box(10, i * 26, 240, 20)) for i, t in enumerate(texts)]
        state.page = page
        if page == 1:
            state.pipe.start(AREA, 25)
        wait(lambda: state.pipe._view.lines == state.pages[page])

    def expect(*texts):
        wait(lambda: state.ready and tuple(t for _, t in state.ready[-1]) == texts)

    state.wait, state.show, state.expect = wait, show, expect
    pipe = state.pipe = Pipeline(capture_factory=Capture, translator_factory=Translator,
                                 ocr_factory=lambda: lambda frame: state.pages[frame[0, 0, 0] // 60])
    pipe.lines_ready.connect(lambda rows: state.ready.append([(r.source, r.text) for r in rows]))
    pipe.error.connect(state.errors.append)
    try:
        yield state
        assert not state.errors
    finally:
        state.release.set()
        pipe.shutdown()


def test_monitor_rows_keep_pixels_but_live_personal_edits_take_priority(live):
    live.show(*METERS)
    live.expect()
    assert not live.pipe._detected
    custom = {"18.0 MB": "用户指定容量", "CPU 89%": "处理器忙碌"}
    live.pipe.set_glossary(DEFAULT_PAIR, custom, personal=custom)
    live.expect(*custom.values())
    assert live.ready[-1] == list(custom.items())
    live.pipe.set_glossary(DEFAULT_PAIR, {})
    live.expect()
    live.show("3.91 GHz", "CPU 30%", "50 hamburgers")
    live.expect("50个汉堡")
    assert not live.calls and not live.opened


def test_reuse_only_translatable_fragments_and_honor_live_corrections(live):
    live.show("Memory 18.0 GB", "Obtained Iron", "48 hamburgers", "one", "16 MB")
    live.expect("内存 18.0 GB", "获得了铁", "48个汉堡", "一")
    live.show("Memory 21.3 GB", "Obtained Gold", "60 hamburgers")
    live.expect("内存 21.3 GB", "获得了黄金", "60个汉堡")
    live.show("Memory 22.2 GB", "Obtained Iron", "60 hamburgers")
    live.expect("内存 22.2 GB", "获得了铁", "60个汉堡")
    custom = {"Memory": "内存占用", "Iron": "铁块", "60 hamburgers": "六十份汉堡"}
    live.pipe.set_glossary(DEFAULT_PAIR, custom, personal=custom)
    live.expect("内存占用 22.2 GB", "获得了铁块", "六十份汉堡")
    live.pipe.set_glossary(DEFAULT_PAIR, {})
    live.expect("内存 22.2 GB", "获得了铁", "60个汉堡")
    assert live.calls == [("Memory", "Iron", "one"), ("Gold",)]


def test_delayed_result_reuses_label_with_latest_value_and_never_paints_old_item(live):
    live.release.clear()
    live.show("Memory 18.0 GB", "Obtained Iron")
    live.wait(lambda: live.calls == [("Memory", "Iron")])
    live.show("Memory 24.5 GB", "Obtained Gold")
    live.wait(lambda: live.pipe._detected == live.pages[2])
    live.release.set()
    live.expect("内存 24.5 GB", "获得了黄金")
    assert live.ready[-1] == [("Memory 24.5 GB", "内存 24.5 GB"), ("Obtained Gold", "获得了黄金")]
    assert live.calls == [("Memory", "Iron"), ("Gold",)]
    assert all("18.0" not in value and "铁" not in value for frame in live.ready for _, value in frame)


def manual(text, personal=(), pair=DEFAULT_PAIR):
    job = quick_text._Request(text, pair, None, frozenset({"lex_en"}), (), personal, False)
    result, warning = quick_text._translate(job, lambda: False)
    assert not warning
    return result


def test_manual_preserves_monitors_and_newlines_without_loading_model(monkeypatch):
    monkeypatch.setattr(quick_text, "LocalTranslator", lambda **kwargs: pytest.fail("unexpected model"))
    untouched = "\n".join(METERS) + "\n\n"
    assert manual(untouched + "48 hamburgers") == untouched + "48个汉堡"
    assert manual("五十个汉堡\n四十八个汉堡\n六十个汉堡", pair=("zh", "en")) == (
        "50 hamburgers\n48 hamburgers\n60 hamburgers")
    terms = (Term(DEFAULT_PAIR, "CPU 89%", LOOP), Term(DEFAULT_PAIR, "Iron", "铁块"),
             Term(DEFAULT_PAIR, "50 hamburgers", "五十份汉堡"))
    assert manual("CPU 89%\nObtained Iron\n50 hamburgers", terms) == LOOP + "\n获得了铁块\n五十份汉堡"


def test_manual_translates_only_unique_unknown_fragments(monkeypatch):
    calls = []

    def translate(batch):
        calls.append(batch)
        return [WORDS[s] for s in batch]

    monkeypatch.setattr(quick_text, "LocalTranslator", lambda **kw: SimpleNamespace(translate=translate))
    result = manual("Memory 18 GB\nObtained Iron\nMemory 19 GB\nObtained Iron\nObtained Gold\none")
    assert result == "内存 18 GB\n获得了铁\n内存 19 GB\n获得了铁\n获得了黄金\n一"
    assert calls == [["Memory", "Iron", "Gold", "one"]]


def test_output_guard_keeps_short_or_source_repetitions_and_rejects_expansion():
    assert checked_result("Test", LOOP) == "Test"
    assert checked_result("Test", "短" * 8) == "短" * 8
    assert checked_result("Go" * 4, LOOP) == LOOP
    assert checked_result("Yes", "".join(chr(0x4e00 + i) for i in range(100))) == "Yes"


@pytest.mark.parametrize("directml", [False, True])
def test_model_adapters_skip_meters_and_never_cache_decoder_loops(directml):
    # Use the actual batching / decoding guards without requiring either native runtime.
    encoded = []

    def encode(key, out_type):
        encoded.append(key)
        return [key]

    tokenizer = SimpleNamespace(encode=encode, decode=lambda tokens: LOOP)
    adapter = SimpleNamespace(_cache=OrderedDict(), cache_hits=0, translated_lines=0, cache_size=8)
    if directml:
        adapter._sp, adapter._index, adapter._unk, adapter._length = tokenizer, {}, 0, 128
        adapter._decode = lambda tokens: LOOP
        translate = DmlTranslator.translate
    else:
        def infer(chunks, **kwargs):
            return [SimpleNamespace(hypotheses=[["token"]]) for _ in chunks]

        adapter.pair, adapter._tokenizer = DEFAULT_PAIR, tokenizer
        adapter._target_prefix = adapter.multilingual = adapter.parallel = False
        adapter._engine = SimpleNamespace(translate_batch=infer)
        translate = LocalTranslator._translate_ct2
    rows = [*METERS, "Test"]
    assert translate(adapter, rows) == rows
    assert translate(adapter, rows) == rows
    assert encoded == ["Test"] and adapter.translated_lines == 1
    assert adapter._cache == {"Test": "Test"} and adapter.cache_hits == 1
