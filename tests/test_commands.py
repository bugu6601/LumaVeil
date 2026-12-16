"""Window-local actions and integration with the live translation workspace."""
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from linguaglass.commands import commands_for
from linguaglass.types import Box, TranslatedLine
from test_glass import _open, _settle


def test_window_keyboard_search_and_scene_preview(tmp_path):
    with _open(tmp_path / "commands.ini") as w:
        # Window shortcuts need an active window on the virtual screen.
        w.hide()
        w.setAttribute(Qt.WA_DontShowOnScreen, False)
        w.show()
        w.activateWindow()
        _settle()
        QTest.keyClick(w, Qt.Key_K, Qt.ControlModifier)
        _settle()
        d = w.command_palette
        assert d and d.isVisible()
        w.open_commands()
        assert w.command_palette is d
        d.query.setText("ThisIsNotAnAction")
        QTest.keyClick(d.query, Qt.Key_Return)
        assert not d.results.count() and d.isVisible()
        d.query.setText("词库")
        assert d.results.count() == 2
        QTest.keyClick(d.query, Qt.Key_Up)
        assert d.results.currentRow() == 1
        QTest.keyClick(d.query, Qt.Key_Down)
        assert d.results.currentRow() == 0
        original = w.region, w.language_pair, w.running
        d.query.setText("字幕")
        QTest.keyClick(d.query, Qt.Key_Return)
        _settle()
        assert w.command_palette is None and w.scene_dialog.isVisible()
        w.scene_dialog.scene_combo.setCurrentIndex(1)
        w.scene_dialog.reject()
        _settle()
        assert w.scene_dialog is None and original == (w.region, w.language_pair, w.running)


def test_quick_text_is_local_and_escape_keeps_input(tmp_path):
    with _open(tmp_path / "quick.ini") as w:
        w.commands_button.click()
        d = w.command_palette
        d.query.setText("quick TEXT")
        assert d.results.count() == 1
        QTest.keyClick(d.query, Qt.Key_Return)
        _settle()
        assert w.pages.currentWidget() is w.quick_text
        assert w.quick_text.isVisible() and not w.quick_text.is_busy()
        w.quick_text.input_edit.setPlainText("Example")
        w.open_commands()
        d = w.command_palette
        d.query.setText("开始")
        QTest.keyClick(d.query, Qt.Key_Escape)
        _settle()
        assert w.command_palette is None and not w.running
        assert w.quick_text.input_edit.toPlainText() == "Example"


def test_reopening_and_refiltering_reuses_items_and_command_ids(tmp_path):
    with _open(tmp_path / "filter.ini") as w:
        for _ in range(3):
            w.open_commands()
            d = w.command_palette
            original = [d.results.item(i) for i in range(d.results.count())]
            for query in ("quick TEXT", "找不到的操作", "翻译", "", "开始", "") * 3:
                d.query.setText(query)
                _settle()
                expected = [i for i, cmd in enumerate(d.commands) if cmd.matches(query.casefold().split())]
                assert d.results.count() == len(expected)
                for row, i in enumerate(expected):
                    assert d.results.item(row) is original[i]
                    assert d.results.item(row).data(Qt.UserRole) == i
            d.reject()
            _settle()
            assert w.command_palette is None


def test_pause_history_leaves_capture_overlay_and_pip_running(tmp_path):
    with _open(tmp_path / "record.ini") as w:
        w.running = True
        w.refresh_live()
        w.overlay.region = Box(0, 0, 800, 800)
        w.overlay.resize(800, 800)
        line = TranslatedLine("Test", "测试", Box(80, 160, 200, 32))
        with patch.object(w.pipeline, "stop") as stop:
            w.history_record.click()
            _settle()
            assert not w.history.recording
            w.on_lines([line])
            assert w.pip.lines == [line] and w.overlay.lines[0].text == "测试"
            assert w.history.document().isEmpty()
            by_label = {item.label: item.invoke for item in commands_for(w)}
            assert "导出翻译记录" not in by_label and "框选区域" not in by_label
            by_label["恢复记录"]()
            assert w.history.recording and w.history.document().isEmpty()
            w.on_lines([line])
            assert w.history.toPlainText().count("测试") == 1
            assert "导出翻译记录" in {item.label for item in commands_for(w)}
            assert w.running and not stop.called


def test_navigation_search_and_narrow_controls(tmp_path):
    with _open(tmp_path / "small.ini") as w:
        w.resize(360, 320)
        _settle()
        for item in (w.commands_button, w.scenes_button, w.navigation.button(4)):
            assert item.isVisible() and w.rect().contains(item.mapTo(w, item.rect().center()))
        items = {item.label: item.invoke for item in commands_for(w)}
        items["语言资源"]()
        assert w.pages.currentIndex() == 3 and w.glossary_page.currentIndex() == 1
        items["个人词条"]()
        assert w.glossary_page.currentIndex() == 0
        items["查找翻译记录"]()
        _settle()
        assert w.pages.currentIndex() == 1
        for item in (w.history_record, w.history_export, w.history_search):
            assert item.isVisible() and w.rect().contains(item.mapTo(w, item.rect().center()))
        assert w.history_record.text() == ""
        w.toggle_recording()
        w.resize(1180, 740)
        _settle()
        assert w.history_record.text() == "已暂停"

