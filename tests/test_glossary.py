"""Glossary, recording and correction tests, always using an offscreen temporary profile."""
import json
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QContextMenuEvent, QTextCursor
from PySide6.QtWidgets import QApplication, QFileDialog, QMenu, QMessageBox, QWidget

from linguaglass import glossary as g
from linguaglass.languages import DEFAULT_PAIR


@pytest.fixture
def owner(tmp_path, qt_application):
    window = QWidget()
    window.settings = QSettings(str(tmp_path / "profile.ini"), QSettings.IniFormat)
    window.language_pair = DEFAULT_PAIR
    window.refresh_glossary = Mock()
    window.history = g.TranslationHistory(window)
    window.glossary_page = g.GlossaryPage(window, QWidget())
    window.glossary_page.confirm = Mock(return_value=True)
    yield window
    window.close()
    window.deleteLater()


def test_history_correction_uses_recorded_pair_preserves_arrows_and_updates_matching_rows(owner, monkeypatch):
    history, page = owner.history, owner.glossary_page
    owner.show()
    history.resize(520, 400)
    history.show()
    for source, target, pair in [
        ("Go → left", "wrong → left", DEFAULT_PAIR),
        ("GO  →  LEFT", "wrong again", DEFAULT_PAIR),
        ("Go → left", "French", ("en", "fr")),
    ]:
        history.append_entry(source, target, pair)
    owner.language_pair = ("ja", "zh")
    QApplication.processEvents()
    cursor = QTextCursor(history.document().firstBlock())
    pos = history.cursorRect(cursor).center()

    from PySide6.QtCore import QTimer
    from PySide6.QtTest import QTest
    names = []

    def choose():
        menu = QApplication.activePopupWidget()
        if isinstance(menu, QMenu):
            names.extend(item.text() for item in menu.actions())
            menu.setActiveAction(menu.actions()[0])
            QTest.keyClick(menu, Qt.Key_Return)

    event = QContextMenuEvent(QContextMenuEvent.Mouse, pos, history.viewport().mapToGlobal(pos))
    guard = QTimer()
    guard.timeout.connect(lambda: QApplication.activePopupWidget() and QApplication.activePopupWidget().close())
    guard.start(600)
    QTimer.singleShot(10, choose)
    try:
        QApplication.sendEvent(history.viewport(), event)
    finally:
        guard.stop()
    assert names[0] == "纠正翻译" and len(names) > 2
    d = page.editor
    assert d and d.windowTitle() == "纠正翻译"
    assert d.target_edit.text() == "wrong → left" and d.source_edit.text() == "Go → left"
    assert d.source_edit.isReadOnly() and not d.lang_from.isEnabled()
    assert (d.lang_from.currentData(), d.lang_to.currentData()) == DEFAULT_PAIR
    d.target_edit.setText("向左")
    d.save_button.click()
    assert page.editor is None
    assert history.toPlainText().count("向左") == 2 and "French" in history.toPlainText()
    owner.refresh_glossary.assert_called_once()
    saved = g.GlossaryPage(owner, QWidget())
    assert saved.entries(DEFAULT_PAIR)["Go → left"] == "向左"
    assert "Go → left" not in saved.entries(("ja", "zh"))


def test_rolling_history_uses_block_metadata_and_discards_old_records(owner):
    history = owner.history
    history.document().setMaximumBlockCount(4)
    for index in range(50):
        history.append_entry(f"Part {index}", "translated", DEFAULT_PAIR)
    history.append_entry("Part 49", "translated", DEFAULT_PAIR)
    assert history.document().blockCount() == 4
    assert history.document().firstBlock().userData().term.source == "Part 46"
    history.append_entry("Part 49", "first\nsecond", ("de", "zh"))
    assert history.document().lastBlock().userData().term.pair == ("de", "zh")
    assert history.toPlainText().endswith("first second")
    history.clear()
    assert history.document().firstBlock().userData() is None


def test_personal_override_hides_default_then_delete_reverts_record_and_translation(owner):
    p = owner.glossary_page
    assert p.entries(DEFAULT_PAIR)["Tomb Raider"] == "古墓丽影"
    assert p.entries(DEFAULT_PAIR)["Shadow of the Tomb Raider"] == "古墓丽影：暗影"
    assert not p.entries(("en", "de"))
    assert not p.terms and p.model.rowCount() == 0
    assert p.pairs.count() == 1 and not p.export_action.isEnabled()
    assert "来源" not in p.model.headings
    owner.history.append_entry("Tomb Raider", "古墓丽影", DEFAULT_PAIR)
    p.correct(owner.history.document().lastBlock().userData().term)
    p.editor.target_edit.setText("我的标题")
    p.editor.save_button.click()
    assert p.model.rowCount() == 1
    assert p.entries(DEFAULT_PAIR)["Tomb Raider"] == "我的标题"
    assert "我的标题" in owner.history.toPlainText()
    p.table.selectRow(0)
    p.toggle_button.click()
    assert "Tomb Raider" not in p.entries(DEFAULT_PAIR)
    p.table.selectRow(0)
    assert p.toggle_button.text() == "启用"
    p.toggle_button.click()
    p.table.selectRow(0)
    p.edit_button.click()
    d = p.editor
    d.target_edit.setText("我的译名")
    d.save_button.click()
    assert p.entries(DEFAULT_PAIR)["Tomb Raider"] == "我的译名"
    restored = g.GlossaryPage(owner, QWidget())
    assert restored.entries(DEFAULT_PAIR)["Tomb Raider"] == "我的译名"
    assert "Resident Evil" in restored.entries(DEFAULT_PAIR)
    restored.confirm = Mock(return_value=True)
    restored.table.selectRow(0)
    restored.delete_button.click()
    assert not restored.terms and restored.model.rowCount() == 0
    assert restored.entries(DEFAULT_PAIR)["Tomb Raider"] == "古墓丽影"
    assert "古墓丽影" in owner.history.toPlainText()
    assert not g.GlossaryPage(owner, QWidget()).terms


def test_empty_glossary_stays_empty_and_cancel_never_deletes(owner):
    p = owner.glossary_page
    item = g.Term(DEFAULT_PAIR, "My test", "测试")
    extension = g.Term(DEFAULT_PAIR, "Extension", "扩展", extended=True)
    assert p.commit({**g.BUILTINS, item.key: item, extension.key: extension})
    assert p.model.rowCount() == 1 and p.model.rows[0] == item
    p.table.selectAll()
    p.confirm.return_value = False
    p.delete()
    assert p.terms == {item.key: item}
    p.confirm.return_value = True
    p.delete()
    assert p.terms == {} and g.GlossaryPage(owner, QWidget()).terms == {}
    assert p.entries(DEFAULT_PAIR)["Tomb Raider"] == "古墓丽影"


def test_add_language_filter_rename_and_duplicate_check(owner):
    p = owner.glossary_page
    owner.language_pair = ("fr", "en")
    p.add_button.click()
    d = p.editor
    d.save_button.click()
    assert d.isVisible() and "填写" in d.note.text()
    d.source_edit.setText("bonsoir")
    d.target_edit.setText("good evening")
    d.save_button.click()
    p.pairs.setCurrentIndex(next(i for i in range(p.pairs.count()) if p.pairs.itemData(i) == ("fr", "en")))
    assert p.model.rowCount() == 1
    p.search.setText("EVENING")
    assert p.model.rowCount() == 1
    p.table.selectRow(0)
    p.edit_button.click()
    p.editor.source_edit.setText("bon jour")
    p.editor.save_button.click()
    assert p.entries(("fr", "en")) == {"bon jour": "good evening"}
    p.search.setText("no match")
    assert p.model.rowCount() == 0 and not p.delete_button.isEnabled()
    assert not p.clear_button.isHidden() and "匹配" in p.empty_title.text()
    p.clear_button.click()
    assert p.search.text() == "" and p.model.rowCount() == 1
    p.add_button.click()
    p.editor.source_edit.setText("bon   jour")
    p.editor.target_edit.setText("good morning")
    p.confirm.return_value = False
    p.editor.save_button.click()
    assert p.editor is not None and p.entries(("fr", "en"))["bon jour"] == "good evening"
    p.editor.reject()


@pytest.mark.parametrize("source,target", [
    ("", "bad"), ("  ", "bad"), ("a", "\n"), ("mixed\nlines", "bad"),
    ("abc", "a" * 4097), ("abc", None), (9, "bad"), ("abc", "\udfff")
])
def test_invalid_json_entry(source, target):
    data = {"version": 1, "terms": [{"from": "en", "to": "fr", "source": source, "target": target}]}
    with pytest.raises(ValueError):
        g.decode_terms(json.dumps(data))


def test_import_export_roundtrip_and_duplicate_abort(owner, tmp_path, monkeypatch):
    p = owner.glossary_page
    path = tmp_path / "我的 词库.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(path), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    warning = Mock()
    monkeypatch.setattr(QMessageBox, "warning", warning)
    item = g.Term(DEFAULT_PAIR, "Tomb Raider", "我的译法", enabled=False)
    p.set_extensions(DEFAULT_PAIR, {"Other": "其他"})
    assert p.commit({item.key: item})
    p.export_terms()
    assert g.decode_terms(path.read_text(encoding="utf8")) == {item.key: item}
    assert p.commit({})
    p.import_terms()
    assert p.terms == {item.key: item}
    warning.assert_not_called()
    doc = json.loads(path.read_text(encoding="utf8"))
    assert set(doc) == {"version", "terms"} and len(doc["terms"]) == 1
    doc["terms"].append(dict(doc["terms"][0], source="  TOMB   RAIDER "))
    path.write_text(json.dumps(doc), encoding="utf8")
    p.import_terms()
    warning.assert_called_once()
    assert p.terms == {item.key: item}


def test_unreadable_user_data_requires_explicit_overwrite(owner):
    owner.settings.setValue(g._KEY, "broken")
    p = g.GlossaryPage(owner, QWidget())
    assert p.read_error
    p.confirm = Mock(return_value=False)
    assert not p.commit({})
    assert owner.settings.value(g._KEY) == "broken"
