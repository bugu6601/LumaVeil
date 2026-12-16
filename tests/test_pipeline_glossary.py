"""End-to-end glossary tests with generated pixels and a controllable fake translator."""
import threading
from types import SimpleNamespace
import time

import numpy as np
import pytest

from linguaglass.devices import Devices
from linguaglass.languages import DEFAULT_PAIR
from linguaglass.pipeline import Pipeline
from linguaglass.types import Box, CaptureRegion, OCRLine


AREA = CaptureRegion(0, 0, 500, 200)


def lines(*texts):
    return [OCRLine(text, Box(0, i * 24, 200, 22)) for i, text in enumerate(texts)]


@pytest.fixture
def live(qt_application):
    state = SimpleNamespace(page=1, pages={1: lines("Tomb Raider"), 2: lines("Hello")},
                            ready=[], translated=[], errors=[], opens=[])

    class Capture:
        def grab(self, region):
            return np.full((200, 500, 4), 100 * state.page, dtype=np.uint8)

        def close(self):
            pass

    class Translator:
        def __init__(self):
            state.opens.append(True)

        def translate(self, batch):
            state.translated.append(batch)
            return state.translate(batch)

    def wait(predicate, timeout=4):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            qt_application.processEvents()
            if predicate():
                return
            time.sleep(.01)
        raise AssertionError((state.ready, state.translated, state.errors))

    def expect(*texts):
        wait(lambda: state.ready and state.ready[-1] == list(texts))

    state.translate = lambda batch: ["模型 " + t for t in batch]
    state.wait = wait
    state.expect = expect
    p = state.pipe = Pipeline(capture_factory=Capture,
                              ocr_factory=lambda: lambda frame: state.pages[frame[0, 0, 0] // 100],
                              translator_factory=Translator)
    p.lines_ready.connect(lambda data: state.ready.append([line.text for line in data]))
    p.error.connect(state.errors.append)
    try:
        yield state
        assert not state.errors
    finally:
        p.shutdown()


def test_hit_skips_model_and_static_edit_repaints_then_unsets(live):
    pipe = live.pipe
    entries = {"tomb   RAIDER": "古墓丽影"}
    pipe.set_glossary(DEFAULT_PAIR, entries)
    entries.clear()
    pipe.start(AREA, 50)
    live.expect("古墓丽影")
    pipe.set_glossary(DEFAULT_PAIR, {"Tomb Raider": "古墓丽影（游戏）"})
    live.expect("古墓丽影（游戏）")
    assert not live.opens and not live.translated
    pipe.set_glossary(DEFAULT_PAIR, {})
    live.expect("模型 Tomb Raider")
    assert live.translated == [["Tomb Raider"]]


def test_plain_model_translation_is_saved_across_overrides(live):
    pipe = live.pipe
    pipe.start(AREA, 50)
    live.expect("模型 Tomb Raider")
    for text in ("中文名称", "古墓丽影", "更新后的名称"):
        pipe.set_glossary(DEFAULT_PAIR, {"Tomb Raider": text})
        live.expect(text)
    assert pipe.reroute(Devices(), 3)
    live.expect("更新后的名称")
    pipe.set_glossary(DEFAULT_PAIR, {})
    live.expect("模型 Tomb Raider")
    assert live.translated == [["Tomb Raider"]]


def test_exact_match_skip_substrings_and_deduplicate_missing(live):
    pipe = live.pipe
    live.pages[1] = lines("Tomb Raider", "Play Tomb Raider again", "Play Tomb Raider again", "TOMB RAIDER")
    pipe.set_glossary(DEFAULT_PAIR, {"tomb raider": "古墓丽影"})
    pipe.start(AREA, 50)
    live.expect("古墓丽影", "模型 Play Tomb Raider again", "模型 Play Tomb Raider again", "古墓丽影")
    assert live.translated == [["Play Tomb Raider again"]]


def test_pair_isolation_non_english_case_and_restart_while_stopped(live):
    pipe = live.pipe
    pipe.set_glossary(DEFAULT_PAIR, {"Tomb Raider": "古墓丽影"})
    pipe.set_glossary(("de", "zh"), {"Tomb   Raider": "德语词条", "TOMB RAIDER": "另一词条"})
    pipe.start(AREA, 50)
    live.expect("古墓丽影")
    pipe.start(AREA, 50, source="de")
    live.expect("德语词条")
    pipe.stop()
    pipe.set_glossary(DEFAULT_PAIR, {"Tomb Raider": "停用期间变更"})
    pipe._drain()
    assert not pipe.running and live.ready[-1] == []
    pipe.start(AREA, 50)
    live.expect("停用期间变更")
    pipe.start(AREA, 50, target="ja")
    live.expect("模型 Tomb Raider")
    assert live.translated == [["Tomb Raider"]]


@pytest.mark.parametrize("new_page", [False, True])
def test_correction_wins_over_inflight_result_even_if_page_changes(live, new_page):
    pipe = live.pipe
    processing = threading.Event()
    release = threading.Event()

    def slow(batch):
        if batch == ["Tomb Raider"]:
            processing.set()
            release.wait(4)
        return ["旧模型 " + t for t in batch]

    live.translate = slow
    pipe.start(AREA, 25)
    try:
        live.wait(processing.is_set)
        if new_page:
            live.page = 2
            live.wait(lambda: pipe._detected == live.pages[2])
        pipe.set_glossary(DEFAULT_PAIR, {"Tomb Raider": "纠正"})
        if not new_page:
            live.expect("纠正")
    finally:
        release.set()
    live.wait(lambda: pipe._overrides.get("Tomb Raider") == "旧模型 Tomb Raider")
    if new_page:
        live.expect("旧模型 Hello")
        live.page = 1
    live.expect("纠正")
    assert ["旧模型 Tomb Raider"] not in live.ready
    pipe.set_glossary(DEFAULT_PAIR, {})
    live.expect("旧模型 Tomb Raider")
    assert live.translated.count(["Tomb Raider"]) == 1


def test_steady_frames_never_renormalize_visible_hits(monkeypatch, live):
    from linguaglass import pipeline
    pipe = live.pipe
    pipe.set_glossary(DEFAULT_PAIR, {**{f"entry {i}": str(i) for i in range(10_000)},
                                     "Tomb Raider": "古墓丽影"})
    raw = pipeline._term_key
    calls = []
    monkeypatch.setattr(pipeline, "_term_key", lambda k, en: calls.append(k) or raw(k, en))
    pipe._detected = lines("Tomb Raider", "not yet translated")
    for _ in range(60):
        assert pipe._queue_visible(1, 0.) == ["not yet translated"]
        assert pipe._current_translations()[0].text == "古墓丽影"
    assert calls == ["Tomb Raider", "not yet translated"]


def test_bounded_cache_preserves_visible_hits_and_evictions(live):
    pipe = live.pipe
    pipe.set_glossary(DEFAULT_PAIR, {f"game {i}": str(i) for i in range(2200)})
    pipe._detected = lines(*(f"game {i}" for i in range(2000)))
    assert not pipe._queue_visible(1, 0.)
    pipe._detected = lines("game 0", "game 2000")
    assert not pipe._queue_visible(1, 0.)
    assert [line.text for line in pipe._current_translations()] == ["0", "2000"]
    assert len(pipe._cache) == len(pipe._overrides) == 2000
    assert "game 1" not in pipe._overrides
    pipe.set_glossary(DEFAULT_PAIR, {})
    assert not pipe._cache and not pipe._overrides
