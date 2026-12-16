"""Guard against applying an isolated title or a nearby clue to unrelated prose."""
from PySide6.QtCore import QSettings
from linguaglass.app import MainWindow
from linguaglass.devices import Inventory
from linguaglass.diagnostics import check_context_flow
from linguaglass.context import make_context
from linguaglass.daily import DAILY
from linguaglass.types import OCRLine, Box


def rows(*items):
    return [OCRLine(t, Box(0, i*34, 230, 21)) for i, t in enumerate(items)]


def test_fallback_only_with_local_unambiguous_evidence():
    engine = make_context(DAILY, True)
    assert engine.resolve(rows("Default browser", "Edge")) == {1: "微软 Edge 浏览器"}
    assert not engine.resolve(rows("Default browser", "Edge", "Shape"))
    assert not engine.resolve(rows("Edge of the table", "Default browser"))
    assert not engine.resolve(rows("The edge of the cliff is high.", "Edge"))
    assert engine.resolve(rows("Browser extensions", "Chrome")) == {1: "谷歌浏览器"}
    assert engine.resolve(rows("Metal", "Chrome")) == {1: "铬"}
    assert engine.resolve(rows("Voice", "Pitch")) == {1: "音高"}
    assert engine.resolve(rows("Winter", "Spring")) == {1: "春季"}
    assert engine.resolve(rows("Coil", "Spring")) == {1: "弹簧"}
    assert engine.resolve(rows("Audio", "Volume")) == {1: "音量"}
    assert engine.resolve(rows("Partition", "Volume")) == {1: "卷"}
    assert engine.resolve(rows("Battery", "Charge")) == {1: "充电"}
    assert engine.resolve(rows("Payment", "Charge")) == {1: "费用"}
    for box in (Box(970, 30, 180, 22), Box(5, 640, 150, 20)):
        assert not engine.resolve([*rows("Edge"), OCRLine("Default browser", box)])


def test_user_product_names_and_no_disabled_product_matches():
    source = rows("Open in Microsoft Edge", "Download Google Chrome", "Default browser", "Edge")
    active = make_context({"Microsoft Edge": "我选的浏览器", "Gmail": "邮箱"}, True)
    assert active.resolve(source) == {0: "在我选的浏览器中打开", 3: "我选的浏览器"}
    assert not make_context({"Google Chrome": "浏览器"}, True).resolve(rows("Edge", "Default browser"))
    off = make_context(DAILY, False)
    assert off.resolve(source) == {0: "在微软 Edge 浏览器中打开", 1: "下载谷歌浏览器"}
    assert not off.resolve(rows("Open in Edge", "Browser", "Edge"))
    assert not active.contains("Microsoft Edge")
    assert not active.contains("https://www.youtube.com/")
    for text in ("Microsoft Edges", "NotMicrosoft Edge", "a@GitHub.com", "GitHub.exe"):
        assert not off.contains(text)


def test_templates_slang_punctuation_without_changing_other_sentences():
    engine = make_context(DAILY, False)
    assert engine.resolve(rows("Make Google Chrome your default browser.", "No worries!",
                               "My bad.", "Touch grass!", "You’re welcome", "Using Touch grass")) == {
        0: "将谷歌浏览器设为默认浏览器。", 1: "没事儿！", 2: "我的错。",
        3: "少上点网，出去走走吧！", 4: "不客气"}
    assert engine.resolve(rows("  Open  in  MICROSOFT  Edge?")) == {0: "在微软 Edge 浏览器中打开？"}


def test_single_pass_no_substitutions_without_source_and_literal_personal_name():
    inputs = ["Use Google Chrome or Microsoft Edge.", "The edge is blue.", "Open GitHub Desktop"]
    observed = []
    def translate(batch):
        observed.append(batch)
        return ["使用谷歌颜色或微软边缘。", "微软边缘", "打开 GitHub Desktop"]
    daily = {**DAILY, "Google Chrome": r"Edge\1", "Microsoft Edge": "我的浏览器"}
    engine = make_context(daily, True)
    assert engine.translate(inputs, translate) == [r"使用Edge\1或我的浏览器。", "微软边缘", "打开 GitHub 桌面版"]
    assert observed == [inputs]


def test_context_control_visibility_language_and_persistence(tmp_path):
    path = str(tmp_path / "temporary.ini")
    def new():
        return MainWindow(settings=QSettings(path, QSettings.IniFormat), inventory=Inventory(),
                          register_hotkeys=False, auto_tune=False)
    w = new()
    try:
        assert check_context_flow(w)
        w.context_switch.click()
        w._set_languages("en", "fr")
        assert not w.context_switch.isEnabled()
        assert w.context_switch.isChecked()
        w._set_languages("en", "zh")
        assert w.context_switch.isEnabled() and w.pipeline._english_context.enabled
    finally:
        w.close()
    w = new()
    try:
        assert w.context_switch.isChecked() and w.pipeline._english_context.enabled
    finally:
        w.close()



def test_daily_prefix_one_call_private_overrides_and_local_only():
    e = make_context(DAILY, False)
    assert e.resolve(rows("FYI: Remember to save your work.", "BTW, Google Chrome",
                          "TL;DR: No worries!", "IMO, Open in Microsoft Edge")) == {
        0: "供你参考：记得保存当前的工作内容。", 1: "顺便说一句，谷歌浏览器",
        2: "太长不看版：没事儿！", 3: "我觉得，在微软 Edge 浏览器中打开"}
    seen = []
    def batch(texts):
        seen.append(texts)
        return ["微软边缘今天更新了。", "新内容", "普通文本"]
    custom = make_context({**DAILY, "FYI": "提醒一下"}, True)
    assert custom.signature != e.signature
    assert e.contains("FYI: A new sentence") and not e.contains("FYI")
    assert custom.translate(["FYI: Microsoft Edge was updated today.", "BTW, New content", "Normal text"], batch) == [
        "提醒一下：微软 Edge 浏览器今天更新了。", "顺便说一句，新内容", "普通文本"]
    assert seen == [["Microsoft Edge was updated today.", "New content", "Normal text"]]
    only = make_context({"Microsoft Edge": "微软 Edge 浏览器"}, True)
    unchanged = ["FYI: Just some words", "fyi@example.com", "on the edge of the table"]
    assert only.translate(unchanged, lambda texts: texts) == unchanged
    assert not e.resolve(rows("MYFYI: Remember to save your work.", "FYI is an acronym"))
