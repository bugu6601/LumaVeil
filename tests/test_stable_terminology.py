"""Regression checks for screen names, transfer units and decoder additions."""
from types import SimpleNamespace

import pytest
import numpy as np

from linguaglass.context import join_browser_labels
from linguaglass.daily import DAILY
from linguaglass.dynamic import classify
from linguaglass.glossary import BUILTINS, Term
from linguaglass.languages import DEFAULT_PAIR as EN
from linguaglass.ocr_decode import screen_candidate, decode_ocr_result, without_label_carets
from linguaglass.output_guard import checked_result, model_input
from linguaglass.pipeline import _term_lookup
from linguaglass.quick_text import _Request, _translate
from linguaglass.types import Box, OCRLine
from test_pipeline_glossary import AREA, lines, live


@pytest.mark.parametrize("name, expected", [
    ("NVIDIA", "英伟达"), ("NVlDlA", "英伟达"), ("NVIDlA", "英伟达"),
    ("NVIDIA® GeForce RTX™ 4090", "英伟达 GeForce RTX 4090"),
    ("NVIDIA Control Panel", "英伟达控制面板"),
    ("NVIDIA GeForce RTX 4060 Laptop GPU", "英伟达 GeForce RTX 4060 笔记本电脑显卡"),
    ("TRAE CN (5)", "TRAE CN (5)"), ("TRAECN", "TRAE CN"),
    ("Intel(R) Core(TM) i7-14700HX", "英特尔 酷睿 i7-14700HX"),
])
def test_technical_label_with_active_dictionary(name, expected):
    assert _term_lookup(EN, DAILY)(name) == expected


def test_technical_label_is_bounded_and_respects_removal_and_overrides():
    exact = "NVIDIA GeForce RTX 4060"
    assert _term_lookup(EN, {"NVIDIA": "自订厂商"})(exact) == "自订厂商 GeForce RTX 4060"
    assert _term_lookup(EN, {"Other": "其他"})(exact) is None
    for phrases in ((), DAILY):
        lookup = _term_lookup(EN, DAILY, phrases=phrases, personal={exact: None})
        assert lookup(exact) is None
        for name in ["notNVIDIA", "NVIDIA.exe", "NVIDIA makes chips.", "TRAECNY", "https://nvidia.com"]:
            assert not lookup(name)
    assert _term_lookup(("en", "ja"), {"NVIDIA": "会社名"})(exact) is None


@pytest.mark.parametrize("head, tail", [("TRAE", "CN"), ("Google", "Chrome"), ("Microsoft", "Edge")])
def test_two_parts_of_a_single_name_and_separate_table_cells(head, tail):
    entries = {**DAILY, "Google": "谷歌", "Microsoft": "微软"}
    lookup = _term_lookup(EN, entries, phrases=entries)
    left = OCRLine(head, Box(20, 10, 89, 22))
    close = [left, OCRLine(tail, Box(115, 10, 60, 22))]
    far = [left, OCRLine(tail, Box(215, 10, 60, 22))]
    assert [r.text for r in join_browser_labels(close, lookup)] == [head + " " + tail]
    assert join_browser_labels(far, lookup) == far
    personal = {head: "自定义"}
    custom = _term_lookup(EN, {**entries, **personal}, phrases=entries, personal=personal)
    assert join_browser_labels(close, custom) == close


@pytest.mark.parametrize("source, output, expected", [
    ("TRAECN", "TRAECN（美国）", "TRAECN"), ("TRAE CN", "TRAE CN（那瓦加）", "TRAE CN"),
    ("Settings", "设置（中文）", "设置"), ("Status", "状态 (US)", "状态"),
    ("Sign in", "登录（英语）（美国）", "登录"),
    ("English (United States)", "英语（美国）", "英语（美国）"),
    ("Chinese", "汉语（中文）", "汉语（中文）"),
    ("Japan", "东京（日本）", "东京（日本）"),
    ("Settings (5)", "设置（5）", "设置（5）"), ("Chapter 2 (beta)", "第二章（测试版）", "第二章（测试版）"),
])
def test_only_unsubstantiated_model_additions_are_removed(source, output, expected):
    assert checked_result(source, output, EN) == expected
    assert checked_result(source, output, ("en", "ja")) == output


def test_units_embedded_in_prose_are_not_exposed_to_the_decoder():
    source = "The speed rose to 0.2 MB/秒 today."
    assert model_input(source, EN) == "The speed rose to 0.2 today."
    assert checked_result(source, "今天速度上升到 0.2。", EN) == "今天速度上升到 0.2 兆字节/秒。"
    assert model_input(source, ("en", "fr")) == source


@pytest.mark.parametrize("source", ["0.2 B/秒", "0.2 MB/秒", "0.2ＭＢ／秒"])
def test_rate_passes_real_ocr_decode(source):
    assert screen_candidate(source, "en")
    raw = SimpleNamespace(boxes=[[(0, 0), (99, 0), (99, 22), (0, 22)]], txts=[source])
    row, = decode_ocr_result(raw)
    assert "字节/秒" in classify(row.text, EN).render(())


def test_quick_text_personal_correction_is_not_cleaned_or_overridden():
    private = (Term(EN, "TRAE CN", "我的工具（美国）"), Term(EN, "0.2 MB/秒", "保留（中文）"))
    job = _Request("TRAE CN\n0.2 MB/秒\nNVIDIA\n84 Mbps", EN, None,
                   frozenset(), tuple(BUILTINS.values()), private, True)
    result, error = _translate(job, lambda: False)
    assert not error and result == "我的工具（美国）\n保留（中文）\n英伟达\n84 兆比特/秒"


@pytest.mark.parametrize("ending", ["I", "|", "l", "1"])
def test_cursor_needs_known_name_and_taller_isolated_solid_bar(ending):
    row = OCRLine("TRAE CN" + ending, Box(0, 0, 150, 42))
    frame = np.zeros((42, 150, 3), np.uint8)
    frame[9:33, 8:134:5] = 255
    frame[9:33, 140:142] = 255
    assert without_label_carets(frame, [row]) == [row]  # a real capital I
    frame[7:35, 140:142] = 255
    fixed, = without_label_carets(frame, [row])
    assert fixed.text == "TRAE CN" and fixed.box.right == 140
    other = OCRLine("Chapter I", row.box)
    assert without_label_carets(frame, [other]) == [other]
    frame[15, 140] = 0
    assert without_label_carets(frame, [row]) == [row]


def test_live_signals_deduplicate_and_real_changes_update(live):
    live.pages = {1: lines("NVIDIA", "0.2 MB/秒"), 2: lines("NVIDIA", "0.3 MB/s")}
    p = live.pipe
    p.set_glossary(EN, DAILY, phrases=DAILY)
    p.start(AREA, 50)
    live.expect("英伟达", "0.2 兆字节/秒")
    count = len(live.ready)
    for _ in range(4):
        with p._lock:
            p._mailbox["lines"] = p._token, p._current_translations()
        p._drain()
    assert len(live.ready) == count
    live.page = 2
    live.expect("英伟达", "0.3 兆字节/秒")
    assert not live.translated and not live.opens
