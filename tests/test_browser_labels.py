"""Browser terms must survive OCR segmentation, with the active glossary in control."""

import pytest

from linguaglass.context import make_context
from linguaglass.daily import DAILY
from linguaglass.languages import DEFAULT_PAIR
from linguaglass.types import Box, OCRLine
from test_pipeline_glossary import AREA, lines, live


@pytest.mark.parametrize("enabled", [False, True])
def test_ocr_variants_and_browser_prompts_use_current_term(enabled):
    names = {"Google Chrome": "甲浏览器", "Microsoft Edge": "乙浏览器"}
    engine = make_context(names, enabled)
    cases = {
        "GoogleChrome": "甲浏览器", "GOOGLECHROME": "甲浏览器",
        "GOOGLE   CHROME": "甲浏览器", "GoogIe Chr0me": "甲浏览器",
        "G oogle Chro me": "甲浏览器", "Google-Chrome": "甲浏览器",
        "Chrome": "甲浏览器", "CHROME": "甲浏览器", "GoogleChrome?": "甲浏览器？",
        "Chrome Browser": "甲浏览器", "Google Chrome (1)": "甲浏览器 (1)",
        "Chrome (2)": "甲浏览器 (2)", "GoogleChrome(64-bit)": "甲浏览器 (64 位)",
        "New Tab-Google Chrome": "新建标签页 - 甲浏览器",
        "Google Chrome Web Browser": "甲浏览器",
        "Welcome to Chrome": "欢迎使用甲浏览器", "ChromeSetup": "甲浏览器设置",
        "Download Chrome for Windows": "下载 Windows 版甲浏览器",
        "InstallGoogleChrome": "安装甲浏览器", "Installing Chrome": "正在安装甲浏览器",
        "Configure Chrome": "配置甲浏览器", "Chrome Settings": "甲浏览器设置",
        "Chrome is up to date": "甲浏览器已是最新版本",
        "Customize and control Chrome": "自定义及控制甲浏览器",
        "MicrosoftEdge": "乙浏览器", "Microsoft Ed ge": "乙浏览器",
        "Open in MicrosoftEdge": "在乙浏览器中打开",
        "Make Edge your default browser": "将乙浏览器设为默认浏览器",
    }
    for source, expected in cases.items():
        assert engine.resolve(lines(source)) == {0: expected}, source
    other = make_context({"Mozilla Firefox": "火狐"}, enabled)
    assert other.resolve(lines(*cases)) == {}


def test_no_global_replacement_of_colour_metal_geography_or_identifiers():
    engine = make_context(DAILY, True)
    for source in (
        "chrome", "edge", "Chrome finish", "Chrome steel", "chrome plating", "Chrome alloy",
        "Use polished chrome for windows.", "The edge of the table is sharp.",
        "Google Color", "Google colours", "Google Chroma", "MyGoogleChrome", "GoogleChromeOS",
        "Chrome.exe", "GoogleChrome.exe", "Download ChromeSetup.exe", "MicrosoftEdge.lnk",
        "me@GoogleChrome.com", "https://domain.test/GoogleChrome", "https://domain.test/?q=GoogleChrome",
        r"C:\Downloads\GoogleChrome", "GoogleChrome-beta", "Chromebook",
    ):
        assert not engine.resolve(lines(source)), source
        assert not engine.contains(source), source
        assert engine.translate([source], lambda batch: batch) == [source]
    assert engine.resolve(lines("Chrome", "Steel"))[0] == "铬"
    assert engine.resolve(lines("CHROME", "Metal"))[0] == "铬"
    assert engine.resolve(lines("chrome", "Default browser"))[0] == "谷歌浏览器"
    assert engine.resolve(lines("chrome", "Setup"))[0] == "谷歌浏览器"
    assert not engine.resolve(lines("Steel", "Chrome", "Browser"))
    assert not make_context(DAILY, False).resolve(lines("chrome", "Default browser"))


def test_sentence_repairs_preserve_batch_count_and_non_brand_output():
    observed = []

    def model(batch):
        observed.append(batch)
        return ["请安装谷歌颜色。", "谷歌色调和微软边缘。", "谷歌颜色", "镀铬", "谷歌色彩已更新。"]

    engine = make_context(DAILY, False)
    source = ["Please install Chrome.", "GoogleChrome and MicrosoftEdge.", "Google Color",
              "Chrome plating", "Google Chro me was updated."]
    assert engine.translate(source, model) == [
        "请安装谷歌浏览器。", "谷歌浏览器和微软 Edge 浏览器。", "谷歌颜色", "镀铬", "谷歌浏览器已更新。"]
    assert observed == [["Please install Google Chrome.", "Google Chrome and Microsoft Edge.",
                         "Google Color", "Chrome plating", "Google Chrome was updated."]]
    disabled = make_context({"Gmail": "谷歌邮箱"}, True)
    assert disabled.translate(source, lambda batch: batch) == source
    assert not any(map(disabled.contains, source))


def test_split_labels_keep_geometry_and_restore_original_boxes_on_disable(live):
    p = live.pipe
    page = [OCRLine("Google", Box(0, 10, 56, 21), .89),
            OCRLine("Chrome", Box(68, 12, 66, 20), .99),
            OCRLine("Microsoft", Box(250, 45, 90, 20)),
            OCRLine("Edge", Box(273, 67, 43, 22))]
    live.pages[1] = page
    p.set_glossary(DEFAULT_PAIR, DAILY)
    p.start(AREA, 50)
    live.expect("谷歌浏览器", "微软 Edge 浏览器")
    assert not live.opens and p._view.lines == page
    assert p._detected == [OCRLine("Google Chrome", Box(0, 10, 134, 22), .89),
                           OCRLine("Microsoft Edge", Box(250, 45, 90, 44))]
    p.set_glossary(DEFAULT_PAIR, {**DAILY, "Google Chrome": "我的浏览器"})
    live.expect("我的浏览器", "微软 Edge 浏览器")
    p.set_glossary(DEFAULT_PAIR, {**DAILY, "Chrome": "自己的译名"})
    live.expect("模型 Google", "自己的译名", "微软 Edge 浏览器")
    p.set_glossary(DEFAULT_PAIR, {})
    live.expect("模型 Google", "模型 Chrome", "模型 Microsoft", "模型 Edge")
    assert p._detected == page
    p.set_glossary(DEFAULT_PAIR, DAILY)
    live.expect("谷歌浏览器", "微软 Edge 浏览器")


def test_separate_columns_are_not_merged_and_manual_ocr_correction_wins(live):
    p = live.pipe
    page = [OCRLine("Google", Box(10, 10, 56, 20)), OCRLine("Chrome", Box(210, 10, 66, 21)),
            OCRLine("GoogleChrome", Box(40, 63, 105, 19))]
    live.pages[1] = page
    p.set_glossary(DEFAULT_PAIR, {**DAILY, "GoogleChrome": "人工改正"})
    p.start(AREA, 50)
    live.expect("模型 Google", "谷歌浏览器", "人工改正")
    assert p._detected == page
    p.set_glossary(DEFAULT_PAIR, DAILY)
    live.expect("模型 Google", "谷歌浏览器", "谷歌浏览器")
    p.set_glossary(DEFAULT_PAIR, {})
    live.expect("模型 Google", "模型 Chrome", "模型 GoogleChrome")
    assert [row.source for row in p._current_translations()] == [row.text for row in page]


def test_single_direction_mode_releases_inactive_lookups_and_english_context(live):
    p = live.pipe
    p.set_glossary(DEFAULT_PAIR, DAILY)
    p.set_glossary(("en", "fr"), {"One": "Un"})
    assert len(p._glossaries) == 2 and p._english_context
    p.set_glossary(("de", "zh"), {"Hallo": "你好"}, retain_other_pairs=False)
    assert list(p._glossaries) == [("de", "zh")]
    assert p._lookup is None and p._english_context is None
    live.pages[1] = lines("Hallo")
    p.start(AREA, 50, source="de")
    live.expect("你好")
    p.set_glossary(DEFAULT_PAIR, DAILY, retain_other_pairs=False)
    assert list(p._glossaries) == [DEFAULT_PAIR] and p._english_context
    live.pages[1] = lines("GoogleChrome")
    p.start(AREA, 50)
    live.expect("谷歌浏览器")
    p.set_glossary(DEFAULT_PAIR, {}, retain_other_pairs=False)
    live.expect("模型 GoogleChrome")
    assert not p._glossaries and p._english_context is None
