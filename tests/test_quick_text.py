"""Text-only translation tests. No real clipboard, settings or desktop access."""
import re
from threading import Event, get_ident
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QScrollArea, QVBoxLayout, QWidget

from linguaglass import quick_text as qt
from linguaglass.appearance import stylesheet
from linguaglass.glass import Workspace
from linguaglass.glossary import GlossaryPage, Term
from linguaglass.languages import DEFAULT_PAIR


@pytest.fixture
def page(tmp_path, monkeypatch):
    owner = QWidget()
    owner.settings = QSettings(str(tmp_path / "isolated.ini"), QSettings.IniFormat)
    owner.workspace = QScrollArea()
    owner.workspace.setWidgetResizable(True)
    root = Workspace()
    root.setObjectName("root")
    owner.workspace.setWidget(root)
    owner.glass_enabled = owner.dark_theme = owner.managing_packs = False
    owner.language_pair = DEFAULT_PAIR
    owner.pack_root = None
    owner.missing_resources = frozenset()
    owner.context_switch = QCheckBox()
    owner.history = Mock()
    owner.pipeline = Mock()
    owner.refresh_glossary = Mock()
    owner.glossary_page = GlossaryPage(owner, QWidget())
    owner.glossary_page.set_extensions(DEFAULT_PAIR, {"Live only": "屏幕模式"})
    owner.clip = Mock()
    monkeypatch.setattr(qt, "QApplication", SimpleNamespace(clipboard=lambda: owner.clip))
    initial = owner.settings.allKeys()
    ui = qt.QuickTranslatePage(owner)
    layout = QVBoxLayout(root)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(ui)
    owner.workspace.resize(700, 560)
    owner.workspace.show()
    QApplication.processEvents()
    yield ui
    ui.shutdown()
    assert owner.settings.allKeys() == initial
    assert not owner.history.mock_calls and not owner.pipeline.mock_calls
    assert not owner.refresh_glossary.called
    assert owner.glossary_page.entries(DEFAULT_PAIR)["Live only"] == "屏幕模式"
    for window in (owner.workspace, owner.glossary_page, owner.context_switch, owner):
        window.close()
        window.deleteLater()


def _wait(page, timeout=10):
    until = monotonic() + timeout
    while page.is_busy() and monotonic() < until:
        QApplication.processEvents()
        sleep(.005)
    assert not page.is_busy(), page.status.text()


@pytest.fixture
def model(monkeypatch):
    calls = []

    class Translator:
        def __init__(self, *, device, source, target, cache_size):
            self.config = device, source, target, cache_size

        def translate(self, lines):
            calls.append((get_ident(), self.config, lines))
            return ["译-" + s for s in lines]

    monkeypatch.setattr(qt, "LocalTranslator", Translator)
    return calls


def test_explicit_paste_shortcut_copy_reverse_and_clear(page, model):
    page.focus_input()
    QApplication.processEvents()
    assert not page.owner.clip.mock_calls
    page.owner.clip.text.return_value = "Tomb Raider\n\nUnlisted fjord 391.\n"
    page.paste_button.click()
    page.owner.clip.text.assert_called_once()
    assert not page.is_busy() and page.output_edit.isReadOnly()
    QTest.keyClick(page.input_edit, Qt.Key_Return, Qt.ControlModifier)
    _wait(page)
    result = "古墓丽影\n\n译-Unlisted fjord 391.\n"
    assert page.output_edit.toPlainText() == result
    assert len(model) == 1 and model[0][0] != get_ident()
    assert model[0][1:] == (("cpu", "en", "zh", 0), ["Unlisted fjord 391."])
    page.owner.clip.setText.assert_not_called()
    page.copy_button.click()
    page.owner.clip.setText.assert_called_once_with(result)
    page.swap_button.click()
    assert page.input_edit.toPlainText() == result and not page.output_edit.toPlainText()
    assert page.language_pair == ("zh", "en") and page.owner.language_pair == DEFAULT_PAIR
    page.clear_button.click()
    assert not page.input_edit.toPlainText() and not page.translate_button.isEnabled()
    assert not page.copy_button.isEnabled()


def test_custom_disabled_and_directional_terms_precede_model(page, model):
    glossary = page.owner.glossary_page
    for term in (Term(DEFAULT_PAIR, "TOMB RAIDER", "寻迹"), Term(DEFAULT_PAIR, "Google Chrome", "旧", False),
                 Term(("ja", "zh"), "そら", "个人词")):
        glossary.terms[term.key] = term
    page.input_edit.setPlainText("tomb   raider\nGoogle Chrome\nManage search engines")
    page.translate_button.click()
    _wait(page)
    assert page.output_edit.toPlainText() == "寻迹\n译-Google Chrome\n管理搜索引擎"
    page.source_combo.setCurrentIndex(page.source_combo.findData("ja"))
    page.input_edit.setPlainText("そら")
    page.submit()
    _wait(page)
    assert page.output_edit.toPlainText() == "个人词" and len(model) == 1
    assert page.owner.language_pair == DEFAULT_PAIR


def test_context_and_removed_resources(page, model):
    page.owner.context_switch.setChecked(True)
    page.input_edit.setPlainText("Default browser\nEdge")
    page.submit()
    _wait(page)
    assert "Edge" in page.output_edit.toPlainText().split("\n")[1]
    assert "译-Edge" not in page.output_edit.toPlainText()
    page.owner.missing_resources = frozenset({"ko", "eslav", "lex_en"})
    page.resources_changed()
    assert all(page.source_combo.findData(k) >= 0 for k in ["ko", "ru", "uk"])
    page.input_edit.setPlainText("Manage search engines")
    page.submit()
    _wait(page)
    assert page.output_edit.toPlainText() == "译-Manage search engines"
    page.source_combo.setCurrentIndex(page.source_combo.findData("ko"))
    page.owner.missing_resources = frozenset({"multi"})
    page.resources_changed()
    assert page.language_pair == DEFAULT_PAIR and not page.swap_button.isEnabled()
    assert page.source_combo.count() == page.target_combo.count() == 1
    assert "已切回" in page.status.text()
    page.owner.managing_packs = True
    page.submit()
    assert not page.is_busy() and "正在更新" in page.status.text()


@pytest.mark.parametrize("text", ["  \n ", "字" * (qt.MAX_CHARS + 1), "a\n" * qt.MAX_LINES])
def test_invalid_input_is_not_truncated(page, text, model):
    page.input_edit.setPlainText(text)
    page.submit()
    assert not page.is_busy() and not page.translate_button.isEnabled() and not model
    assert page.input_edit.toPlainText() == text
    assert str(qt.MAX_CHARS) in page.status.text()


@pytest.mark.parametrize("change", ["revision", "pair", "clear", "terms", "shutdown"])
def test_stale_worker_results_are_discarded(page, monkeypatch, change):
    started, resume = Event(), Event()

    def slow(job, cancelled):
        started.set()
        resume.wait(3)
        return "obsolete", ""

    monkeypatch.setattr(qt, "_translate", slow)
    page.input_edit.setPlainText("first")
    page.submit()
    assert page.is_busy() and started.wait(2)
    try:
        if change == "revision":
            page.input_edit.setPlainText("second")
            page.input_edit.setPlainText("first")
        elif change == "pair":
            page.swap_button.click()
        elif change == "clear":
            page.clear_button.click()
        elif change == "terms":
            term = Term(DEFAULT_PAIR, "first", "最先")
            page.owner.glossary_page.terms[term.key] = term
    finally:
        resume.set()
    if change == "shutdown":
        page.shutdown()
    _wait(page)
    assert not page.output_edit.toPlainText() and not page.copy_button.isEnabled()


def test_private_text_not_in_error_and_retry_succeeds(page, monkeypatch):
    def fail(job, cancelled):
        raise RuntimeError(job.text)

    monkeypatch.setattr(qt, "_translate", fail)
    page.input_edit.setPlainText("private")
    page.submit()
    _wait(page)
    assert "private" not in page.status.text() and "重试" in page.status.text()
    monkeypatch.setattr(qt, "_translate", lambda *args: ("好了", ""))
    page.submit()
    _wait(page)
    assert page.output_edit.toPlainText() == "好了"


@pytest.mark.parametrize("dark,glass", [(False, False), (True, False), (True, True), (False, True)])
def test_responsive_editor_and_styles(page, dark, glass):
    owner = page.owner
    owner.workspace.setStyleSheet(stylesheet(dark, glass))
    owner.workspace.widget().set_surface(glass, dark)
    page.apply_theme(dark, glass)
    for width, height in [(260, 360), (760, 560)]:
        owner.workspace.resize(width, height)
        QApplication.processEvents()
        assert page.horizontalScrollBar().maximum() == 0
        assert page.shortcut_hint.isVisible() == (width > 360)
        assert not page.grab().isNull()
    assert page.verticalScrollBar().maximum() == 0


def test_real_offline_cpu_translation(page):
    page.input_edit.setPlainText("The garden is full of flowers today.\n\nTomb Raider")
    page.submit()
    _wait(page, 45)
    result = page.output_edit.toPlainText()
    assert result.endswith("\n\n古墓丽影"), page.status.text()
    assert re.search(r"[\u4e00-\u9fff]", result.split("\n")[0])
