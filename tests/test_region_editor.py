"""Numerical selection and per-screen restoration without touching the desktop."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QPoint, QRect, QRectF, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from test_displays import Screen
from linguaglass import app, displays
from linguaglass.devices import Inventory
from linguaglass.types import CaptureRegion


@pytest.fixture
def desktop(monkeypatch, tmp_path, qt_application):
    screens = [Screen("big", (0, 0, 1536, 960), (0, 0, 3072, 1920), 2),
               Screen("tall", (-1080, 0, 720, 1280), (-1080, 0, 1080, 1920), 1.5)]
    fake = SimpleNamespace(instance=lambda: qt_application, screens=lambda: screens,
                           platformName=lambda: "windows")
    monkeypatch.setattr(displays, "QApplication", fake)
    monkeypatch.setattr(displays, "monitor_rect", lambda key: next(
        screen.physical for screen in screens if screen.name() == key))
    monkeypatch.setattr(displays, "monitor_rotation", lambda key: next(
        screen.rotation for screen in screens if screen.name() == key))
    monkeypatch.setattr(app.MainWindow, "scan_devices", lambda *_: None)
    windows = []

    def create():
        prefs = QSettings(str(tmp_path / "regions.ini"), QSettings.IniFormat)
        window = app.MainWindow(inventory=Inventory(), settings=prefs, register_hotkeys=False)
        windows.append(window)
        return window

    yield create, screens
    for w in windows:
        w.close()


def edit(w, x, y, width, height, adaptive=True):
    w.custom_button.click()
    dialog = w.region_editor
    assert dialog.isVisible() and not w.check_display_before_start()
    dialog.width_px.setValue(width)
    dialog.height_px.setValue(height)
    dialog.x_px.setValue(x)
    dialog.y_px.setValue(y)
    dialog.adaptive.setChecked(adaptive)
    dialog.save_button.click()
    assert w.region_editor is None


def test_two_monitors_restore_separate_custom_regions_and_reset_one(desktop):
    create, screens = desktop
    w = create()
    assert w.region == CaptureRegion(*screens[0].physical)
    edit(w, 636, 1320, 1800, 600)
    first = CaptureRegion(636, 1320, 1800, 600)
    assert w.region == first
    w.screen_combo.setCurrentIndex(1)
    assert w.region == CaptureRegion(*screens[1].physical)
    edit(w, 40, 1780, 1000, 140, False)
    second = CaptureRegion(-1040, 1780, 1000, 140)
    assert w.region == second and "固定像素" in w.region_label.toolTip()
    w.settings.sync()
    w.close()
    other = create()
    assert other.region == first and "按比例" in other.region_label.toolTip()
    other.screen_combo.setCurrentIndex(1)
    assert other.region == second
    other.full_button.click()
    other.screen_combo.setCurrentIndex(0)
    assert other.region == first
    other.screen_combo.setCurrentIndex(1)
    assert other.region == CaptureRegion(*screens[1].physical)


def test_capped_position_pixel_entry_and_dragged_preview(desktop, qt_application):
    create, _ = desktop
    w = create()
    w.custom_button.click()
    d = w.region_editor
    qt_application.processEvents()
    d.width_px.selectAll()
    QTest.keyClicks(d.width_px, "1536")
    QTest.keyClick(d.width_px, Qt.Key_Tab)
    d.height_px.setValue(330)
    d.move_region(4000, 4000)
    assert d.values() == (1536, 1590, 1536, 330)
    d.width_px.setValue(2000)
    assert d.values() == (1072, 1590, 2000, 330)
    center = d.map.area()[0].center().toPoint()
    QTest.mouseClick(d.map, Qt.LeftButton, Qt.NoModifier, center)
    assert abs(d.x_px.value() - 536) < 12 and abs(d.y_px.value() - 795) < 12
    QTest.mousePress(d.map, Qt.LeftButton, Qt.NoModifier, center)
    QTest.mouseMove(d.map, QPoint(1, 1))
    QTest.mouseRelease(d.map, Qt.LeftButton, Qt.NoModifier, QPoint(1, 1))
    assert d.values()[:2] == (0, 0)
    next(b for b in d.findChildren(QPushButton) if b.text() == "贴底").click()
    assert d.values() == (0, 1590, 2000, 330)
    next(b for b in d.findChildren(QPushButton) if b.text() == "整屏").click()
    assert d.values() == (0, 0, 3072, 1920)
    d.reject()
    assert w.region == CaptureRegion(0, 0, 3072, 1920)


def test_adaptive_bottom_follows_fractional_resolution_without_rounding_drift(desktop):
    create, screens = desktop
    w = create()
    edit(w, 101, 1641, 2971, 279)
    selected = screens[0]
    for _ in range(3):
        selected.scale = 1.25
        selected.logical = QRect(-1920, 30, 1536, 864)
        selected.physical = (-1920, 30, 1920, 1080)
        selected.geometryChanged.emit()
        assert w.region == CaptureRegion(-1857, 953, 1857, 157)
        assert w.logical_region().bottom == pytest.approx(864)
        assert w.logical_region().right == pytest.approx(1536)
        selected.scale = 2
        selected.logical = QRect(0, 0, 1536, 960)
        selected.physical = (0, 0, 3072, 1920)
        selected.geometryChanged.emit()
        assert w.region == CaptureRegion(101, 1641, 2971, 279)


def test_resize_restarts_valid_auto_only_and_skips_rotated_monitor(desktop, monkeypatch):
    create, screens = desktop
    w = create()
    edit(w, 0, 960, 3072, 960)
    restart = Mock()
    monkeypatch.setattr(w, "toggle", restart)
    w.running = True
    screens[0].logical = QRect(0, 0, 960, 540)
    screens[0].physical = (0, 0, 1920, 1080)
    screens[0].geometryChanged.emit()
    assert w.region == CaptureRegion(0, 540, 1920, 540)
    restart.assert_called_once()
    screens[0].rotation = 2
    w.on_display_change()
    assert w.region is None and restart.call_count == 1


def test_delayed_windows_update_keeps_original_bottom_range(desktop):
    create, screens = desktop
    w = create()
    edit(w, 0, 960, 3072, 960)
    screens[0].physical = (0, 0, 1920, 1080)
    screens[0].geometryChanged.emit()
    assert w.region is None and not w.check_display_before_start()
    screens[0].logical = QRect(0, 0, 960, 540)
    screens[0].geometryChanged.emit()
    assert w.region == CaptureRegion(0, 540, 1920, 540)
    assert not w.running


def test_fixed_crop_and_invalid_settings_never_broaden_silently(desktop):
    create, screens = desktop
    w = create()
    edit(w, 0, 960, 3072, 960, False)
    screens[0].logical = QRect(0, 0, 960, 540)
    screens[0].physical = (0, 0, 1920, 1080)
    screens[0].geometryChanged.emit()
    assert w.region is None and not w.check_display_before_start()
    w.restore_screen_region()
    assert w.region is None and not w.check_display_before_start()
    for malformed in ("[]", "bad", '{"width":true}', '{"adaptive":true}'):
        w.settings.setValue(w._display.region_key, malformed)
        w.restore_screen_region()
        assert w.region is None and not w.check_display_before_start()
    w.full_button.click()
    assert w.region == CaptureRegion(*screens[0].physical)


def test_custom_editor_seeds_from_drag_and_invalidates_stale_dialog(desktop):
    create, screens = desktop
    w = create()
    w.accept_region(QRectF(10, 300, 400, 220))
    w.custom_button.click()
    assert w.region_editor.values() == (20, 600, 800, 440)
    w.region_editor.reject()
    assert w.region == CaptureRegion(20, 600, 800, 440)
    w.custom_button.click()
    screens[0].rotation = 2
    w.on_display_change()
    assert w.region_editor is None and w.region is None
    assert not w.settings.contains(w._display.region_key)


def test_dragging_across_entire_screen_is_still_an_explicit_crop(desktop):
    create, screens = desktop
    w = create()
    w.accept_region(QRectF(0, 0, 1536, 960))
    assert w.region == CaptureRegion(*screens[0].physical)
    screens[0].logical = QRect(0, 0, 960, 540)
    screens[0].physical = (0, 0, 1920, 1080)
    screens[0].geometryChanged.emit()
    assert w.region is None
    w.full_button.click()
    screens[0].logical = QRect(0, 0, 1536, 960)
    screens[0].physical = (0, 0, 3072, 1920)
    screens[0].geometryChanged.emit()
    assert w.region == CaptureRegion(*screens[0].physical)
