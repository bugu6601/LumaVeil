"""Only complete, active English process labels may bypass inference."""
import pytest

from linguaglass.daily import DAILY
from linguaglass.languages import DEFAULT_PAIR as EN
from linguaglass.pipeline import _term_lookup
from test_pipeline_glossary import AREA, lines, live


@pytest.mark.parametrize("name, expected", [
    ("Node.js JavaScript Runtime", "Node.js JavaScript 运行时"),
    ("Node.jsJavaScript Runtime", "Node.js JavaScript 运行时"),
    ("WPS Presentation (32 位)", "WPS 演示 (32 位)"),
    ("WPS Presentation（64-bit）", "WPS 演示 （64 位）"),
    ("WPS Presentation (32-bit) (7)", "WPS 演示 (32 位) (7)"),
    ("Prome CEF SubProcess (32 ...", "Prome CEF 子进程 (32 ..."),
    ("Prome CEF SubProcess (32…", "Prome CEF 子进程 (32…"),
    ("Prome CEF Sub Process (32 位)", "Prome CEF 子进程 (32 位)"),
    ("WebView2 Manager (7)", "WebView2 管理器 (7)"),
    ("Windows Command Processor (32-bit)", "Windows 命令处理程序 (32 位)"),
    ("WMI Provider Host", "WMI 提供程序主机"),
    ("Windows Session Manager", "Windows 会话管理器"),
    ("ms-wx-file-watcher", "ms-wx 文件监视器"),
    ("SakuraCat", "SakuraCat"), ("Aha Doctor", "Aha Doctor"),
])
def test_exact_title_with_process_suffix(name, expected):
    assert _term_lookup(EN, DAILY, phrases=DAILY)(name) == expected


def test_no_process_guesses_in_filenames_sentences_or_other_languages():
    lookup = _term_lookup(EN, DAILY, phrases=DAILY)
    for name in ("Node.js JavaScript Runtime.exe", "Download WPS Presentation",
                 "I use WPS Presentation (32 位)", "WPS Presentation (beta)",
                 "Prome CEF SubProcess (72 ...", "Example SubProcess", "Aha Doctor Online"):
        assert lookup(name) is None
    assert not _term_lookup(("en", "ja"), DAILY)("Node.js JavaScript Runtime")
    assert not _term_lookup(EN, {"Task Manager": "任务管理器"})("Node.js JavaScript Runtime")


def test_personal_process_title_preserves_user_corrections_and_disable():
    title = "WPS Presentation (32 位)"
    for phrases in ((), DAILY):
        custom = {title: "我的演示程序"}
        assert _term_lookup(EN, {**DAILY, **custom}, phrases=phrases, personal=custom)(title) == custom[title]
        assert not _term_lookup(EN, DAILY, phrases=phrases, personal={title: None})(title)


def test_process_titles_bypass_the_live_decoder(live):
    live.pages[1] = lines("SakuraCat", "WPS Presentation (32 位)", "Node.js JavaScript Runtime",
                          "Prome CEF SubProcess (32 ...", "Aha Doctor")
    live.pipe.set_glossary(EN, DAILY, phrases=DAILY)
    live.pipe.start(AREA, 50)
    live.expect("SakuraCat", "WPS 演示 (32 位)", "Node.js JavaScript 运行时", "Prome CEF 子进程 (32 ...", "Aha Doctor")
    assert not live.translated and not live.opens
