"""Session-only history. No actual clipboard, desktop or system dialog access."""
import json
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QContextMenuEvent, QTextCursor
from PySide6.QtWidgets import QApplication, QFileDialog, QLineEdit, QMessageBox, QWidget

from linguaglass import glossary as g
from linguaglass.languages import DEFAULT_PAIR


@pytest.fixture
def history(qt_application):
    if qt_application.platformName() != "offscreen":
        pytest.skip("This suite runs on Qt's virtual display only")
    owner = QWidget()
    owner.setAttribute(Qt.WA_DontShowOnScreen)
    owner.history_search = QLineEdit(owner)
    owner.history_search.hide()
    history = g.TranslationHistory(owner)
    owner.resize(440, 180)
    history.resize(owner.size())
    owner.show()
    qt_application.processEvents()
    yield history
    owner.close()
    owner.deleteLater()


def _entries(start, stop):
    return ((f"Chapter {i} 📖", f"第 {i} 章") for i in range(start, stop))


def test_batch_metadata_is_ready_at_one_notification_and_recording_is_session_only(history):
    assert history.recording
    doc = history.document()
    notices = []
    history.textChanged.connect(lambda: notices.append(doc.lastBlock().userData().term))
    history.append_entries(_entries(0, 520), DEFAULT_PAIR)
    assert doc.blockCount() == 512 and doc.firstBlock().userData().term.source == "Chapter 8 📖"
    assert notices == [g.Term(DEFAULT_PAIR, "Chapter 519 📖", "第 519 章")]
    last = ("Chapter 519 📖", "第 519 章")
    history.append_entries([last, last, ("A", "甲"), ("A", "甲")], DEFAULT_PAIR)
    assert doc.firstBlock().userData().term.source == "Chapter 9 📖"
    assert len(notices) == 2 and notices[-1].source == "A"
    history.set_recording(False)
    history.append_entry("hidden", "不记录", DEFAULT_PAIR)
    history.append_entries(_entries(540, 580), DEFAULT_PAIR)
    assert len(notices) == 2 and doc.lastBlock().userData().term.source == "A"
    other = g.TranslationHistory(history.owner)
    assert other.recording and other.document().isEmpty()
    history.set_recording(True)
    history.append_entry("A", "甲", ("ja", "zh"))
    assert len(notices) == 3 and notices[-1].pair == ("ja", "zh")


def test_reader_keeps_visible_record_when_wrapped_rows_rotate_out(history):
    history.document().setMaximumBlockCount(40)
    history.resize(195, 136)
    history.append_entries(((f"Part {i} " + "long paragraph " * 5, "段落")
                            for i in range(40)), DEFAULT_PAIR)
    QApplication.processEvents()
    bar = history.verticalScrollBar()
    assert bar.value() == bar.maximum() > 0
    bar.setValue(bar.maximum() // 2)
    QApplication.processEvents()
    first = history.firstVisibleBlock()
    before = first.text(), bar.value() - first.firstLineNumber()
    history.append_entries(_entries(40, 43), DEFAULT_PAIR)
    QApplication.processEvents()
    first = history.firstVisibleBlock()
    assert (first.text(), bar.value() - first.firstLineNumber()) == before
    assert bar.value() < bar.maximum()


def test_selection_at_end_and_search_do_not_follow_new_records(history):
    history.document().setMaximumBlockCount(40)
    history.append_entries(_entries(0, 40), DEFAULT_PAIR)
    cursor = history.textCursor()
    cursor.movePosition(QTextCursor.End)
    cursor.movePosition(QTextCursor.StartOfBlock, QTextCursor.KeepAnchor)
    history.setTextCursor(cursor)
    old = cursor.selectedText()
    history.append_entries(_entries(40, 48), DEFAULT_PAIR)
    assert history.textCursor().selectedText() == old and "39" in old
    history.scroll_latest()
    assert not history.textCursor().hasSelection()
    bar = history.verticalScrollBar()
    assert bar.value() == bar.maximum()
    history.owner.history_search.setText("Nothing matched")
    visible = history.firstVisibleBlock().text()
    history.append_entries(_entries(48, 50), DEFAULT_PAIR)
    assert history.firstVisibleBlock().text() == visible and bar.value() < bar.maximum()
    history.scroll_latest()
    assert not history.owner.history_search.text()
    history.append_entries(_entries(50, 53), DEFAULT_PAIR)
    assert bar.value() == bar.maximum() and history.textCursor().atEnd()


@pytest.mark.parametrize("label,expected", [
    ("复制原文", "Go → left"), ("复制译文", "向左\n走"), ("复制双语", "Go → left\n向左\n走")])
def test_copy_chosen_record_even_if_it_expires_with_menu_open(history, monkeypatch, label, expected):
    clipboard = Mock()
    monkeypatch.setattr(QApplication, "clipboard", lambda: clipboard)
    history.document().setMaximumBlockCount(2)
    history.append_entries([("Go → left", "向左\n走"), ("Next", "下一个")], DEFAULT_PAIR)
    cursor = QTextCursor(history.document().firstBlock())
    pos = history.cursorRect(cursor).center()

    menu = history.createStandardContextMenu()

    def choose(*_):
        assert menu.actions()[0].text() == "纠正翻译"
        history.append_entries(_entries(1, 5), DEFAULT_PAIR)
        return next(item for item in menu.actions() if item.text() == label)

    monkeypatch.setattr(menu, "exec", choose)
    monkeypatch.setattr(history, "createStandardContextMenu", lambda: menu)
    event = QContextMenuEvent(QContextMenuEvent.Mouse, pos, history.viewport().mapToGlobal(pos))
    history.contextMenuEvent(event)
    clipboard.setText.assert_called_once_with(expected)


def test_export_captures_corrected_mixed_languages_at_click_time(history, monkeypatch, tmp_path):
    history.append_entries(_entries(0, 515), DEFAULT_PAIR)
    history.append_entry("お疲れ様です", "辛苦了", ("ja", "zh"))
    term = g.Term(DEFAULT_PAIR, "Chapter 4 📖", "第四章")
    history.apply_terms({term.key: term})
    assert not list(tmp_path.iterdir())

    def choose(*_):
        history.append_entry("Later", "后来", DEFAULT_PAIR)
        return str(tmp_path / "记录"), "JSON 记录 (*.json)"

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    assert history.export_records()
    doc = json.loads((tmp_path / "记录.json").read_text(encoding="utf8"))
    assert doc["version"] == 1 and len(doc["records"]) == 512
    assert doc["records"][0] == {"from": "en", "to": "zh", "source": "Chapter 4 📖", "target": "第四章"}
    assert doc["records"][-1] == {"from": "ja", "to": "zh", "source": "お疲れ様です", "target": "辛苦了"}


def test_text_export_cancel_and_short_write_leave_original_intact(history, monkeypatch, tmp_path):
    path = tmp_path / "记录.txt"
    history.append_entries([("A → B", "甲→乙"), ("Hello", "你好")], DEFAULT_PAIR)
    history.set_recording(False)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: ("", ""))
    assert not history.export_records() and not path.exists()
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(path), ""))
    assert history.export_records()
    original = "A → B\n甲→乙\n\nHello\n你好\n".encode("utf8")
    assert path.read_bytes() == original

    class ShortWrite(g.QSaveFile):
        def write(self, data):
            return super().write(data[:4])

    error = Mock()
    monkeypatch.setattr(g, "QSaveFile", ShortWrite)
    monkeypatch.setattr(QMessageBox, "warning", error)
    assert not history.export_records()
    error.assert_called_once()
    assert path.read_bytes() == original and list(tmp_path.iterdir()) == [path]
