"""Synthetic OCR and a deterministic engine to isolate pipeline behavior from lexicon data."""
import threading

import pytest

from linguaglass.devices import Devices
from linguaglass.languages import DEFAULT_PAIR
from test_pipeline_glossary import AREA, lines, live


class Engine:
    def __init__(self, entries, context):
        self.name = entries.get("ToolApp")
        self.signature = (("ToolApp", self.name),) if self.name else ()
        self.context = context

    def contains(self, text):
        return bool(self.name and "ToolApp" in text and text != "ToolApp")

    def translate(self, texts, run):
        if not self.name:
            return run(texts)
        # Marker replacement simulates a protected name around ordinary inference.
        return [value.replace("<TERM>", self.name)
                for value in run([t.replace("ToolApp", "<TERM>") for t in texts])]

    def resolve(self, rows):
        result = {}
        if self.context:
            for i, row in enumerate(rows):
                if i and row.text == "Open":
                    meaning = {"File": "打开", "Hours": "营业中"}.get(rows[i - 1].text)
                    if meaning:
                        result[i] = meaning
        return result


@pytest.fixture
def fake_engine(monkeypatch):
    def make(entries, context):
        return Engine(entries, context) if context or entries.get("ToolApp") else None

    monkeypatch.setattr("linguaglass.context.make_context", make)


HEADINGS = {"File": "文件", "Hours": "时间"}


def test_contextual_duplicates_are_not_merged_or_persisted(live, fake_engine):
    p = live.pipe
    reports = []
    p.stats_ready.connect(reports.append)
    p.set_glossary(DEFAULT_PAIR, HEADINGS, context=True)
    live.pages[1] = lines("File", "Open", "Hours", "Open")
    p.start(AREA, 40)
    live.expect("文件", "打开", "时间", "营业中")
    live.wait(lambda: any(s.get("completed_scan", {}).get("rows") == 4 for s in reports))
    assert not live.opens and "Open" not in p._cache
    assert reports[-1]["translation_cached"] and reports[-1]["cache_hits"] == 4
    p.set_glossary(DEFAULT_PAIR, {**HEADINGS, "OPEN": "强制修正"}, context=True)
    live.expect("文件", "强制修正", "时间", "强制修正")
    p.set_glossary(DEFAULT_PAIR, HEADINGS, context=True)
    live.expect("文件", "打开", "时间", "营业中")
    assert "Open" not in p._cache and not live.opens


def test_duplicate_generic_row_still_uses_model(live, fake_engine):
    p = live.pipe
    live.pages[1] = lines("Open", "Hours", "Open", "File", "Open")
    p.set_glossary(DEFAULT_PAIR, HEADINGS, context=True)
    p.start(AREA, 40)
    live.expect("模型 Open", "时间", "营业中", "文件", "打开")
    assert p._cache["Open"] == "模型 Open"
    p.set_glossary(DEFAULT_PAIR, HEADINGS, context=False)
    live.expect("模型 Open", "时间", "模型 Open", "文件", "模型 Open")
    p.set_glossary(DEFAULT_PAIR, HEADINGS, context=True)
    live.expect("模型 Open", "时间", "营业中", "文件", "打开")
    assert live.translated == [["Open"]]


def test_neighbor_change_and_reroute_replace_only_context_rows(live, fake_engine):
    p = live.pipe
    live.pages = {1: lines("File", "Open"), 2: lines("Hours", "Open")}
    p.set_glossary(DEFAULT_PAIR, HEADINGS, context=True)
    p.start(AREA, 40)
    live.expect("文件", "打开")
    live.page = 2
    live.expect("时间", "营业中")
    assert p.reroute(Devices(), 3)
    assert [r.text for r in p._current_translations()] == ["时间", "营业中"]
    p.stop()
    assert p._current_translations() == [] and not p._row_translations
    live.page = 1
    p.start(AREA, 40)
    live.expect("文件", "打开")
    assert not live.opens


def test_normal_translation_remains_when_context_disabled(live, fake_engine):
    p = live.pipe
    live.pages[1] = lines("Hours", "Open")
    p.set_glossary(DEFAULT_PAIR, HEADINGS)
    p.start(AREA, 40)
    live.expect("时间", "模型 Open")
    p.set_glossary(DEFAULT_PAIR, HEADINGS, context=True)
    live.expect("时间", "营业中")
    p.set_glossary(DEFAULT_PAIR, {**HEADINGS, "Open": "覆盖"}, context=True)
    live.expect("时间", "覆盖")
    p.set_glossary(DEFAULT_PAIR, HEADINGS)
    live.expect("时间", "模型 Open")
    assert live.translated == [["Open"]]


def test_inline_term_edit_and_deletion_refresh_only_affected_rows(live, fake_engine):
    p = live.pipe
    live.pages[1] = lines("Use ToolApp", "No name")
    p.start(AREA, 40)
    live.expect("模型 Use ToolApp", "模型 No name")
    for name in ("应用", "软件"):
        p.set_glossary(DEFAULT_PAIR, {"ToolApp": name})
        live.expect("模型 Use " + name, "模型 No name")
        p.set_glossary(DEFAULT_PAIR, {"ToolApp": name, "Other": "无关"}, context=True)
        assert p._cache.get("Use ToolApp") == "模型 Use " + name
    p.set_glossary(DEFAULT_PAIR, {})
    live.expect("模型 Use ToolApp", "模型 No name")
    assert sum("No name" in batch for batch in live.translated) == 1
    assert sum("Use <TERM>" in batch for batch in live.translated) == 2
    assert len(live.translated) == 4


def test_inline_replacement_while_whole_line_override_active(live, fake_engine):
    p = live.pipe
    live.pages[1] = lines("Use ToolApp")
    p.set_glossary(DEFAULT_PAIR, {"ToolApp": "旧名"})
    p.start(AREA, 40)
    live.expect("模型 Use 旧名")
    p.set_glossary(DEFAULT_PAIR, {"ToolApp": "旧名", "Use ToolApp": "人工"})
    live.expect("人工")
    p.set_glossary(DEFAULT_PAIR, {"ToolApp": "新名", "Use ToolApp": "人工"})
    assert p._cache.get("Use ToolApp") == "人工"
    p.set_glossary(DEFAULT_PAIR, {"ToolApp": "新名"})
    live.expect("模型 Use 新名")
    assert len(live.translated) == 2


def test_foreign_language_never_resolves_or_protects_terms(live, fake_engine):
    p = live.pipe
    live.pages[1] = lines("Hours", "Open", "Use ToolApp")
    entries = {**HEADINGS, "ToolApp": "应用"}
    p.set_glossary(DEFAULT_PAIR, entries, context=True)
    p.set_glossary(("fr", "zh"), entries, context=True)
    p.start(AREA, 40, source="fr")
    live.expect("时间", "模型 Open", "模型 Use ToolApp")
    p.set_glossary(DEFAULT_PAIR, {**entries, "ToolApp": "新名"}, context=True)
    assert p._cache["Use ToolApp"] == "模型 Use ToolApp"
    p.start(AREA, 40)
    live.expect("时间", "营业中", "模型 Use 新名")


@pytest.mark.parametrize("before,after", [(None, "新版"), ("旧版", None), ("旧版", "新版")])
def test_slow_old_names_cannot_replace_new_translation(live, fake_engine, before, after):
    p = live.pipe
    live.pages[1] = lines("Use ToolApp", "Other")
    entered, release = threading.Event(), threading.Event()

    def slow(batch):
        if not entered.is_set():
            entered.set()
            release.wait(4)
        return ["模型 " + t for t in batch]

    live.translate = slow
    if before:
        p.set_glossary(DEFAULT_PAIR, {"ToolApp": before})
    p.start(AREA, 40)
    try:
        live.wait(entered.is_set)
        p.set_glossary(DEFAULT_PAIR, {"ToolApp": after} if after else {})
    finally:
        release.set()
    expected = "模型 Use " + (after or "ToolApp")
    live.expect(expected, "模型 Other")
    assert p._cache["Use ToolApp"] == expected
    assert all(not row or not row[0] or row[0] == expected for row in live.ready)
    assert sum("Other" in batch for batch in live.translated) == 1


def test_nonmodel_result_does_not_require_initialized_model_slot(live, fake_engine, monkeypatch):
    p = live.pipe
    monkeypatch.setattr(Engine, "translate", lambda self, texts, run: ["免推理"] * len(texts))
    p.set_glossary(DEFAULT_PAIR, HEADINGS, context=True)
    p.start(AREA, 40)
    live.expect("免推理")
    assert not live.opens and p.running


def test_real_prompts_and_neighbor_rules_without_model_then_toggle(live):
    from linguaglass.context import make_context
    from linguaglass.daily import PRODUCTS

    p = live.pipe
    name = PRODUCTS["Microsoft Edge"]
    entries = {"Microsoft Edge": name, "Default browser": "默认浏览器"}
    assert not make_context(entries, True).contains("Microsoft Edge")
    live.pages[1] = lines("Edge", "Default browser", "Open in Microsoft Edge")
    p.set_glossary(DEFAULT_PAIR, entries, context=True)
    p.start(AREA, 40)
    live.expect(name, "默认浏览器", f"在{name}中打开")
    assert "Edge" not in p._cache and "Open in Microsoft Edge" not in p._cache
    assert not live.opens
    p.set_glossary(DEFAULT_PAIR, entries)
    live.expect("模型 Edge", "默认浏览器", f"在{name}中打开")
    p.set_glossary(DEFAULT_PAIR, entries, context=True)
    live.expect(name, "默认浏览器", f"在{name}中打开")
    p.set_glossary(DEFAULT_PAIR, {**entries, "EDGe": "自定义", "Open in Microsoft Edge": "自订整句"},
                   context=True)
    live.expect("自定义", "默认浏览器", "自订整句")
    p.set_glossary(DEFAULT_PAIR, entries, context=False)
    live.expect("模型 Edge", "默认浏览器", f"在{name}中打开")
    assert live.translated == [["Edge"]]


def test_real_inline_term_normal_cache_and_correction_priority(live):
    p = live.pipe
    phrase = "You can use Microsoft Edge here."
    live.pages[1] = lines("Microsoft Edge", phrase, "Unrelated")
    live.translate = lambda batch: [{"Microsoft Edge": "微软边缘", phrase: "这里可用微软边缘。",
                                     "Unrelated": "其他"}[s] for s in batch]
    p.start(AREA, 40)
    live.expect("微软边缘", "这里可用微软边缘。", "其他")
    p.set_glossary(DEFAULT_PAIR, {"Microsoft Edge": "新浏览器"})
    live.expect("新浏览器", "这里可用新浏览器。", "其他")
    p.set_glossary(DEFAULT_PAIR, {"Microsoft Edge": "新浏览器", phrase: "人工修正。"})
    live.expect("新浏览器", "人工修正。", "其他")
    p.set_glossary(DEFAULT_PAIR, {"Microsoft Edge": "新浏览器"})
    live.expect("新浏览器", "这里可用新浏览器。", "其他")
    p.set_glossary(DEFAULT_PAIR, {})
    live.expect("微软边缘", "这里可用微软边缘。", "其他")
    assert [t for batch in live.translated for t in batch] == [
        "Microsoft Edge", phrase, "Unrelated", phrase, phrase]


def test_real_adjacent_and_distant_labels_with_same_text(live):
    p = live.pipe
    from linguaglass.types import OCRLine, Box
    live.pages[1] = [
        OCRLine("Sound", Box(2, 1, 72, 18)), OCRLine("Volume", Box(2, 22, 80, 18)),
        OCRLine("Disk", Box(330, 1, 72, 18)), OCRLine("Volume", Box(330, 22, 80, 18)),
        OCRLine("Volume", Box(200, 180, 80, 18))]
    p.set_glossary(DEFAULT_PAIR, {"Sound": "声音", "Disk": "磁盘"}, context=True)
    p.start(AREA, 40)
    live.expect("声音", "磁盘", "音量", "卷", "模型 Volume")
    assert live.translated == [["Volume"]]
    assert p._cache["Volume"] == "模型 Volume"
