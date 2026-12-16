"""Only use synthetic files, independent settings and an offscreen main window."""
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from linguaglass import app, lexicons, packs, transfer
from linguaglass.devices import Inventory
from linguaglass.languages import DEFAULT_PAIR, LANGUAGES
from test_packs import ALL, offline_zip, check


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / "installation"
    for name, value in ALL.items():
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(value)
    transfer.write_manifest(root)
    # Synthetic resources each carry just one term.
    monkeypatch.setattr(lexicons, "PHRASE_COUNTS", {})
    monkeypatch.setattr(lexicons, "COUNTS", dict.fromkeys(LANGUAGES, 1))
    monkeypatch.delenv("YIMU_BUNDLE", raising=False)
    monkeypatch.setattr(app, "release_root", lambda: root)
    monkeypatch.setattr(app, "set_titlebar_dark", lambda *args: True)
    prefs = QSettings(str(tmp_path / "test.ini"), QSettings.IniFormat)
    prefs.setValue("language/source", "ko")
    prefs.setValue("language/target", "en")
    windows = []

    def create():
        w = app.MainWindow(settings=prefs, inventory=Inventory(), register_hotkeys=False, auto_tune=False)
        w.show()
        w.navigation.button(3).click()
        assert w.page_title.text() == "词库管理"
        w.glossary_page.setCurrentIndex(1)
        QApplication.processEvents()
        windows.append(w)
        return w

    yield root, create
    for w in windows:
        w.close()


def test_individual_source_removal_preserves_target_and_limits_swap(setup, tmp_path):
    root, create = setup
    w = create()
    assert w.language_pair == ("ko", "en")
    w.pack_page._run_task({"ko"}, None)
    check(root, {"ko"})
    assert w.language_pair == DEFAULT_PAIR
    assert w.source_combo.findData("ko") == -1
    w.target_combo.setCurrentIndex(w.target_combo.findData("ko"))
    assert w.language_pair == ("en", "ko") and not w.swap_button.isEnabled()
    w.pack_page._run_task({"ko"}, offline_zip(tmp_path / "local.zip"))
    check(root, set())
    assert w.language_pair == ("en", "ko") and w.swap_button.isEnabled()
    w.swap_button.click()
    assert w.language_pair == ("ko", "en")


def test_lite_cancel_delete_reload_restore_full(setup, tmp_path, monkeypatch):
    root, create = setup
    w = create()
    page = w.pack_page
    roles = []

    def answer():
        box = QApplication.activeModalWidget()
        if isinstance(box, QMessageBox):
            role = roles.pop(0)
            next(b for b in box.buttons() if box.buttonRole(b) == role).click()

    def click(button, role):
        roles.append(role)
        QTimer.singleShot(25, answer)
        button.click()
        assert not roles

    click(page.lite, QMessageBox.RejectRole)
    check(root, set())
    click(page.lite, QMessageBox.DestructiveRole)
    check(root, packs.SLIM_REMOVALS)
    assert not page.lite.isEnabled()
    assert page.actions["lex_en"].text() == page.actions["lex_zh"].text() == "删除"
    assert page.actions["lex_ja"].text() == "恢复"
    assert "2/23" in page.lexicons.text()
    assert w.language_pair == DEFAULT_PAIR
    w.close()
    w = create()
    assert w.source_combo.count() == w.target_combo.count() == 1
    assert w.language_pair == DEFAULT_PAIR and not w.swap_button.isEnabled()
    bundle = offline_zip(tmp_path / "model.zip")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(bundle), ""))
    click(w.pack_page.actions["lex_ja"], QMessageBox.AcceptRole)
    check(root, packs.SLIM_REMOVALS - {"lex_ja"})
    assert w.source_combo.count() == w.target_combo.count() == 1
    click(w.pack_page.restore_all, QMessageBox.AcceptRole)
    check(root, set())
    assert w.source_combo.count() == w.target_combo.count() == 23
    assert w.language_pair == DEFAULT_PAIR


def test_lexicons_do_not_disable_languages_or_swap_and_refresh_owner(setup, tmp_path):
    root, create = setup
    w = create()
    page = w.pack_page
    assert w.glossary_page.entries(("ko", "en")).get("Example ko") == "Example en"
    w.resources_changed = Mock(wraps=w.resources_changed)
    removed = frozenset(packs.LEXICON_PACKS)
    page._run_task(removed, None)
    w.resources_changed.assert_called_once_with(removed)
    check(root, removed)
    assert w.language_pair == ("ko", "en")
    assert "Example ko" not in w.glossary_page.entries(("ko", "en"))
    assert w.source_combo.count() == w.target_combo.count() == len(LANGUAGES)
    assert w.swap_button.isEnabled() and not w.source_combo.toolTip()
    assert "0/23" in page.lexicons.text()
    assert page.actions["lex_ko"].text() == "恢复" and page.actions["ko"].text() == "删除"
    assert page.counts["lex_ko"].text().startswith("1 条 · ") and " B" in page.counts["lex_ko"].text()
    page._run_task(removed, offline_zip(tmp_path / "lexicons.zip"))
    w.resources_changed.assert_called_with(frozenset())
    assert w.resources_changed.call_count == 2 and "23/23" in page.lexicons.text()
    assert w.glossary_page.entries(("ko", "en")).get("Example ko") == "Example en"
    check(root, set())
    QApplication.processEvents()
    assert page.verticalScrollBar().maximum() > 0
    page.ensureWidgetVisible(page.actions["lex_hu"])
    assert page.verticalScrollBar().value() > 0


def test_while_running_removal_is_rejected(setup, monkeypatch):
    root, create = setup
    w = create()
    calls = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: calls.append(args))
    w.running = True
    w.pack_page.lite.click()
    assert calls and "暂停" in calls[0][2]
    assert w.running and not w.managing_packs
    check(root, set())


def test_delete_all_and_restore_one_without_changing_models_or_personal_terms(setup, tmp_path):
    from linguaglass.glossary import Term, reload_builtins
    from linguaglass.types import Box, OCRLine

    root, create = setup
    w = create()
    w._set_languages(*DEFAULT_PAIR)
    p = w.glossary_page
    page = w.pack_page
    entry = Term(DEFAULT_PAIR, "Save this phrase", "保留本条")
    assert p.model.rowCount() == 0
    assert p.commit({entry.key: entry})
    assert p.entries(DEFAULT_PAIR)["Google Chrome"] == "谷歌浏览器"
    assert p.entries(DEFAULT_PAIR)["Tomb Raider"] == "古墓丽影"
    assert w.pipeline._english_context
    archive = offline_zip(tmp_path / "external.zip")

    def choose(role):
        win = QApplication.activeModalWidget()
        assert isinstance(win, QMessageBox)
        assert "不经过回收站" in win.text() and "个人词条" in win.text()
        assert "日常词库" in win.text() and "游戏词库" in win.text()
        assert "23 份扩展词库" in win.text()
        assert win.buttonRole(win.defaultButton()) == QMessageBox.RejectRole
        next(b for b in win.buttons() if win.buttonRole(b) == role).click()

    try:
        QTimer.singleShot(30, lambda: choose(QMessageBox.RejectRole))
        page.erase_dictionaries.click()
        check(root, set())
        QTimer.singleShot(30, lambda: choose(QMessageBox.DestructiveRole))
        page.erase_dictionaries.click()
        check(root, packs.DICTIONARIES)
        assert not list((root / "_internal/lexicons").glob("*.json"))
        assert not page.erase_dictionaries.isEnabled()
        assert not p.daily_switch.isEnabled()
        assert p.model.rowCount() == 1
        assert p.entries(DEFAULT_PAIR) == {entry.source: entry.target}
        assert w.pipeline._english_context is None
        assert w.source_combo.count() == w.target_combo.count() == 23
        assert "0 B" in page.dict_size.text()
        w.close()
        w = create()
        p, page = w.glossary_page, w.pack_page
        assert p.entries(DEFAULT_PAIR) == {entry.source: entry.target}
        page._run_task({"game"}, archive)
        assert "Google Chrome" not in p.entries(DEFAULT_PAIR)
        assert p.entries(DEFAULT_PAIR)["Tomb Raider"] == "古墓丽影"
        assert p.model.rowCount() == 1
        page._run_task({"daily"}, archive)
        assert p.daily_switch.isEnabled() and p.daily_switch.isChecked()
        assert p.entries(DEFAULT_PAIR)["Google Chrome"] == "谷歌浏览器"
        assert w.pipeline._english_context.resolve(
            [OCRLine("GoogleChrome", Box(0, 0, 150, 28))]) == {0: "谷歌浏览器"}
        check(root, packs.LEXICON_PACKS)
        page._run_task({"daily"}, None)
        assert not w.pipeline._english_context
        assert "Google Chrome" not in p.entries(DEFAULT_PAIR)
        assert p.entries(DEFAULT_PAIR)["Tomb Raider"] == "古墓丽影"
    finally:
        reload_builtins()
