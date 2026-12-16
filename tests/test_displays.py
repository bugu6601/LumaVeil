"""Synthetic monitor events and offscreen windows only. Never change a display mode."""
import ctypes
from ctypes import wintypes
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSettings, Qt, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from linguaglass import app, displays, native
from linguaglass.devices import Inventory
from linguaglass.displays import Display, fit_window
from linguaglass.types import Box, CaptureRegion


@pytest.mark.parametrize("logical,physical,dpr", [
    ((0, 0, 1920, 1080), (0, 0, 1920, 1080), 1),
    ((-2560, 30, 2048, 1152), (-2560, 30, 2560, 1440), 1.25),
    ((100, -1920, 720, 1280), (100, -1920, 1080, 1920), 1.5),
    ((1920, -64, 1463, 823), (1920, -64, 2560, 1440), 1.75),
    ((-3840, 0, 1920, 1080), (-3840, 0, 3840, 2160), 2),
    ((0, -2160, 1280, 720), (0, -2160, 3840, 2160), 3),
])
def test_fractional_dpi_crops_cannot_cross_monitors(logical, physical, dpr):
    display = Display(None, "test", logical, physical, dpr, Qt.LandscapeOrientation, 0)
    width, height = logical[2:]
    whole = display.capture(QRectF(-37, -52, 2 * width, 2 * height))
    assert whole == CaptureRegion(*physical)
    sx, sy = display.scale
    crop = display.capture(QRectF(100.3, 150.2, 250.4, 95.3))
    assert display.contains(crop)
    assert crop.left == physical[0] + round(100.3 * sx)
    assert crop.top == physical[1] + round(150.2 * sy)
    box = display.logical_box(crop)
    assert (box.x, box.right) == pytest.approx((100.3, 350.7), abs=0.5001 / sx)
    assert (box.y, box.bottom) == pytest.approx((150.2, 245.5), abs=0.5001 / sy)
    adjacent = display.capture(QRectF(350.7, 150.2, width, height))
    assert adjacent.left == crop.left + crop.width
    assert adjacent.left + adjacent.width == physical[0] + physical[2]
    assert adjacent.top + adjacent.height == physical[1] + physical[3]
    with pytest.raises(ValueError):
        display.capture(QRectF(-1000, -500, 300, 250))


class Screen(QObject):
    geometryChanged = Signal()
    orientationChanged = Signal()
    primaryOrientationChanged = Signal()
    logicalDotsPerInchChanged = Signal()
    physicalDotsPerInchChanged = Signal()
    availableGeometryChanged = Signal()
    refreshRateChanged = Signal(float)

    def __init__(self, name, geometry, physical, scale):
        super().__init__()
        self.device = name
        self.logical = QRect(*geometry)
        self.physical = physical
        self.scale = scale
        self.rotation = 0
        self.hz = 60

    def name(self):
        return self.device

    def geometry(self):
        return self.logical

    def availableGeometry(self):
        return self.logical.adjusted(0, 0, 0, -40)

    def devicePixelRatio(self):
        return self.scale

    def orientation(self):
        return Qt.PortraitOrientation if self.logical.width() < self.logical.height() else Qt.LandscapeOrientation

    def refreshRate(self):
        return self.hz


@pytest.fixture
def window_factory(monkeypatch, tmp_path, qt_application):
    monkeypatch.setattr(app, "QSettings", lambda *_: QSettings(
        str(tmp_path / "window.ini"), QSettings.IniFormat))
    monkeypatch.setattr(app.GlobalHotkeys, "start", lambda *_: [])
    monkeypatch.setattr(app, "set_titlebar_dark", lambda *_: True)
    monkeypatch.setattr(app.MainWindow, "scan_devices", lambda *_: None)
    windows = []

    def create():
        window = app.MainWindow(inventory=Inventory())
        windows.append(window)
        return window

    yield create
    for window in windows:
        window.close()


@pytest.fixture
def desktop(window_factory, monkeypatch, qt_application):
    primary = Screen("a", (0, 0, 1600, 900), (0, 0, 1920, 1080), 1.2)
    portrait = Screen("b", (-1080, -150, 720, 1280), (-1080, -150, 1080, 1920), 1.5)
    screens = [primary, portrait]
    fake_app = SimpleNamespace(instance=lambda: qt_application, screens=lambda: screens,
                               platformName=lambda: "windows")
    monkeypatch.setattr(displays, "QApplication", fake_app)
    monkeypatch.setattr(displays, "monitor_rect", lambda key: next(
        s.physical for s in screens if s.device == key))
    monkeypatch.setattr(displays, "monitor_rotation", lambda key: next(
        s.rotation for s in screens if s.device == key))
    window = window_factory()
    window.screen_combo.setCurrentIndex(1)
    window.accept_region(QRectF(40, 120, 400, 260))
    return window, screens


def test_unrelated_screen_changes_retain_selected_qscreen_and_crop(desktop):
    window, screens = desktop
    primary, selected = screens
    assert window.region == CaptureRegion(-1020, 30, 600, 390)
    assert window.logical_region() == Box(40, 120, 400, 260)
    assert window.display_scale() == (1.5, 1.5)
    tip = window.screen_combo.toolTip()
    assert "1080 × 1920" in tip and "150%" in tip and "竖屏" in tip
    window.running = True
    screens.reverse()
    primary.geometryChanged.emit()
    assert window.current_screen() is selected
    assert window.screen_combo.currentIndex() == 0
    assert window.running
    assert window.region == CaptureRegion(-1020, 30, 600, 390)


def test_refresh_only_changes_update_running_cadence_without_losing_crop(desktop, monkeypatch):
    window, screens = desktop
    window.running = True
    update = Mock()
    monkeypatch.setattr(window.pipeline, "set_refresh_hz", update)
    for screen in screens:
        screen.hz = 144.05
        screen.refreshRateChanged.emit(screen.hz)
    window.on_display_change()
    update.assert_called_once_with(144.05)
    assert "144 Hz" in window.screen_combo.toolTip()
    assert window.running and window.region == CaptureRegion(-1020, 30, 600, 390)


@pytest.mark.parametrize("change", ["dpi", "rotate", "flip", "resolution", "move", "missing"])
def test_selected_screen_changes_pause_and_require_explicit_new_crop(desktop, change):
    window, screens = desktop
    selected = screens[1]
    window.running = True
    if change == "dpi":
        selected.logical = QRect(-1080, -150, 540, 960)
        selected.scale = 2
        selected.logicalDotsPerInchChanged.emit()
    elif change == "flip":
        selected.rotation = 2  # No Qt width/height change
        window.on_display_change()
    elif change == "rotate":
        selected.logical = QRect(-1920, -150, 1280, 720)
        selected.physical = (-1920, -150, 1920, 1080)
        selected.orientationChanged.emit()
    else:
        if change == "move":
            selected.physical = (0, -1920, 1080, 1920)
            selected.logical.moveTo(0, -1920)
        elif change == "resolution":
            selected.physical = (-900, 0, 900, 1600)
            selected.logical = QRect(-900, 0, 600, 1067)
        else:
            selected.physical = None
        selected.geometryChanged.emit()
    assert not window.running
    assert window.region is None
    assert not window.check_display_before_start()
    window.full_button.click()
    if change == "missing":
        assert window.region is None
        selected.physical = (-1080, -150, 1080, 1920)
        selected.geometryChanged.emit()
        assert window.current_screen() is selected
        assert window.region is None
    else:
        assert window.region == CaptureRegion(*selected.physical)
        assert window.check_display_before_start()


def test_hotplug_reusing_same_windows_device_name_is_a_new_screen(desktop):
    window, screens = desktop
    old = screens.pop()
    screens.insert(0, Screen(old.name(), old.logical.getRect(), old.physical, old.scale))
    window.running = True
    window._topology_changed()
    assert not window.running and window.current_screen() is screens[0]
    assert window.region is None
    window.choose_full_screen()
    assert window.check_display_before_start()
    screens[0].rotation = 2
    old.geometryChanged.emit()
    assert window.region is not None  # Disconnected old signals
    screens[0].geometryChanged.emit()
    assert window.region is None
    screens.clear()
    window._topology_changed()
    assert window.current_screen() is None
    assert not window.check_display_before_start()


def test_start_revalidates_before_capture_when_qt_signals_lag(desktop, monkeypatch):
    window, screens = desktop
    screens[1].physical = (-1440, 0, 1440, 2560)
    activate = Mock()
    monkeypatch.setattr(window.overlay, "activate", activate)
    window.toggle()
    assert not window.running and window.region is None
    activate.assert_not_called()
    window.choose_full_screen()
    assert window.region is None  # Mismatched Qt and Windows dimensions


def test_selector_cancellation_and_geometry_change_restore_controls(window_factory, monkeypatch):
    bounds = [0, 0, 1920, 1080]
    monkeypatch.setattr(app.MainWindow, "physical_rect", lambda _: tuple(bounds))
    window = window_factory()
    initial = window.region
    window.select_region()
    assert not window.isVisible()
    assert not window.check_display_before_start()
    window.selector.close()
    assert window.selector is None and window.isVisible()
    assert window.region == initial
    window.select_region()
    bounds[0] = -1920
    window.on_display_change()
    assert window.selector is None and window.isVisible()
    assert window.region is None


def test_destroyed_selector_keeps_screen_valid_for_start(window_factory, monkeypatch, qt_application):
    monkeypatch.setattr(app.MainWindow, "physical_rect", lambda _: (-1200, 40, 1200, 1200))
    window = window_factory()
    screen = window.current_screen()
    window.select_region()
    selector = window.selector
    QTest.mousePress(selector, Qt.LeftButton, Qt.NoModifier, QPoint(250, 200))
    QTest.mouseRelease(selector, Qt.LeftButton, Qt.NoModifier, QPoint(60, 40))
    qt_application.sendPostedEvents(None, QEvent.DeferredDelete)
    assert window.selector is None and window.isVisible()
    assert window.current_screen() is screen
    assert window.check_display_before_start()
    chosen = window.region
    window.select_region()
    QTest.keyClick(window.selector, Qt.Key_Escape)
    qt_application.sendPostedEvents(None, QEvent.DeferredDelete)
    assert window.check_display_before_start() and window.region == chosen


def test_stranded_window_returns_to_small_portrait_work_area():
    screen = Screen("b", (-1080, -150, 720, 1280), (-1080, -150, 1080, 1920), 1.5)
    window = QWidget()
    try:
        window.resize(1150, 1390)
        window.move(2700, 1400)
        window.show()
        fit_window(window, [screen])
        assert screen.availableGeometry().contains(window.frameGeometry())
    finally:
        window.close()


def test_native_rotation_and_unchanged_dimension_mode_notification(monkeypatch):
    api = Mock()

    def query(name, mode_id, pointer):
        mode = ctypes.cast(pointer, ctypes.POINTER(native._DisplayMode)).contents
        assert name == "test" and mode_id == 0xFFFFFFFF
        assert mode.dmSize == 220
        mode.dmFields = 0x80
        mode.dmDisplayOrientation = 2
        return True

    api.EnumDisplaySettingsW.side_effect = query
    monkeypatch.setattr(native, "_user32", lambda: api)
    assert native.monitor_rotation("test") == 2
    timer = Mock()
    timer.isActive.return_value = False
    listener = native.DisplayChangeFilter(timer)
    message = wintypes.MSG(message=native.WM_DISPLAYCHANGE)
    assert listener.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(message)) == (False, 0)
    timer.start.assert_called_once()
