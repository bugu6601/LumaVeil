"""Exercise real Qt wheel dispatch on the virtual display with temporary settings."""
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QComboBox

from linguaglass.glass_controls import GlassCombo
from linguaglass.group_editor import GroupEditor
from linguaglass.types import CaptureRegion
from linguaglass.windows import RegionEditor
from test_glass import _open, _settle


def wheel(widget, angle=-120, pixels=0):
    window = widget.window()
    position = widget.mapTo(window, widget.rect().center())
    QTest.wheelEvent(window.windowHandle(), position, QPoint(0, angle), QPoint(0, pixels))
    _settle()


@pytest.fixture
def window(tmp_path):
    with _open(tmp_path / "wheel.ini") as w:
        w.hide()
        w.setAttribute(Qt.WA_DontShowOnScreen, False)
        w.resize(910, 590)
        w.show()
        w.activateWindow()
        _settle()
        yield w


@pytest.mark.parametrize("glass", [False, True])
def test_closed_options_scroll_the_page_even_after_focus(window, glass):
    w = window
    if glass:
        w.glass_shortcut.click()
    assert all(isinstance(c, GlassCombo) for c in w.findChildren(QComboBox))
    w.settings.written.clear()
    for combo in (w.source_combo, w.target_combo, w.theme_combo, w.placement_combo):
        original = combo.currentIndex()
        combo.setFocus()
        wheel(combo)
        wheel(combo, 120)
        assert combo.currentIndex() == original
    assert not w.settings.written
    w.navigation.button(2).click()
    _settle()
    page = w.pages.currentWidget()
    bar = page.verticalScrollBar()
    w.match_font_switch.setChecked(False)
    for field in (w.mode_combo, w.interval_combo, w.font_slider):
        field.setFocus()
        page.ensureWidgetVisible(field)
        _settle()
        w.settings.written.clear()
        before = bar.value()
        wheel(field, -120 if before < bar.maximum() else 120)
        assert not w.settings.written
        assert bar.value() != before


@pytest.mark.parametrize("glass", [False, True])
def test_open_wheel_moves_highlight_only_enter_commits_escape_resets(window, glass):
    w = window
    if glass:
        w.glass_shortcut.click()
    combo = w.theme_combo
    combo.setCurrentIndex(0)
    combo.model().item(1).setEnabled(False)
    try:
        w.settings.written.clear()
        QTest.mouseClick(combo, Qt.LeftButton)
        _settle()
        view = combo.view()
        assert view.isVisible()
        wheel(combo)
        assert view.currentIndex().row() == 2 and combo.currentIndex() == 0
        wheel(view.viewport())
        assert view.currentIndex().row() == 2
        QTest.keyClick(view, Qt.Key_Escape)
        _settle()
        assert combo.currentIndex() == 0 and not w.settings.written
        combo.showPopup()
        _settle()
        assert view.currentIndex().row() == 0
        for _ in range(9):
            wheel(view.viewport(), -12)
        assert view.currentIndex().row() == 0
        wheel(view.viewport(), -12)
        assert view.currentIndex().row() == 2
        wheel(view.viewport(), 120)
        assert view.currentIndex().row() == 0 and not w.settings.written
        wheel(view.viewport(), 0, -view.sizeHintForRow(0))
        assert view.currentIndex().row() == 2
        QTest.keyClick(view, Qt.Key_Return)
        _settle()
        assert combo.currentIndex() == 2 and not view.isVisible()
        wheel(combo, 120)
        assert combo.currentIndex() == 2
    finally:
        combo.hidePopup()


def test_long_open_popup_keeps_selection_visible_and_page_fixed(window):
    window.navigation.button(2).click()
    _settle()
    combo = window.interval_combo
    page = window.pages.currentWidget()
    page.ensureWidgetVisible(combo)
    combo.setStyleSheet("QComboBox {combobox-popup: 0;}")
    combo.setMaxVisibleItems(4)
    combo.showPopup()
    _settle()
    view = combo.view()
    original = combo.currentIndex()
    scroll = page.verticalScrollBar().value()
    try:
        assert view.verticalScrollBar().maximum() > 0
        for _ in range(10):
            wheel(view.viewport())
        assert view.currentIndex().row() == 10
        assert combo.currentIndex() == original
        assert page.verticalScrollBar().value() == scroll
        assert view.verticalScrollBar().value() > 0
        center = view.visualRect(view.currentIndex()).center()
        assert view.viewport().rect().contains(center)
        QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=center)
        _settle()
        assert combo.currentIndex() == 10 and not view.isVisible()
    finally:
        combo.hidePopup()


def test_numeric_dialog_fields_keep_keyboard_editing_without_wheel_changes(window):
    group = GroupEditor(window, "manual", (2, 4), capacity=8, suggested=6)
    region = RegionEditor(window, (0, 0, 1920, 1080), CaptureRegion(20, 30, 960, 540), True)
    for dialog, field in ((group, group.fields[0]), (region, region.width_px)):
        try:
            dialog.open()
            _settle()
            original = dialog.values()
            field.setFocus()
            wheel(field)
            assert dialog.values() == original
            QTest.keyClick(field, Qt.Key_Up)
            assert dialog.values() != original
        finally:
            dialog.reject()
            dialog.deleteLater()
            _settle()


def test_glossary_tabs_dont_switch_on_wheel(window):
    tabs = window.glossary_page
    window.pages.setCurrentWidget(tabs)
    _settle()
    assert tabs.isVisible()
    wheel(tabs.tabBar())
    assert tabs.currentIndex() == 0
    QTest.mouseClick(tabs.tabBar(), Qt.LeftButton, pos=tabs.tabBar().tabRect(1).center())
    assert tabs.currentIndex() == 1
