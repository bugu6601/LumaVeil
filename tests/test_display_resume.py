"""Simulated screen updates and focus switches. No desktop capture or real hotkeys."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, QRectF, QSettings
from PySide6.QtTest import QTest

from linguaglass import app, displays, native
from linguaglass.devices import Inventory
from linguaglass.types import CaptureRegion
from test_displays import Screen


FULL = (0, 0, 3072, 1920)


@pytest.fixture
def setup_window(monkeypatch, qt_application, tmp_path):
    opened = []
    panel = Screen("a", (0, 0, 1536, 960), FULL, 2)
    panels = [panel]
    fake = SimpleNamespace(instance=lambda: qt_application, screens=lambda: panels,
                           platformName=lambda: "windows")
    monkeypatch.setattr(displays, "QApplication", fake)
    monkeypatch.setattr(native, "monitor_list", lambda: [
        (s.name(), s.physical) for s in panels if s.physical])
    monkeypatch.setattr(native, "primary_rect", lambda: None)
    monkeypatch.setattr(displays, "monitor_rotation", lambda name: panel.rotation)
    monkeypatch.setattr(app, "exclude_from_capture", lambda *_: True)
    monkeypatch.setattr(app, "set_titlebar_dark", lambda *_: True)

    def create():
        w = app.MainWindow(checked_inventory=Inventory(), auto_tune=False, register_hotkeys=False,
                           settings=QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat))
        opened.append(w)
        w.overlay.activate = Mock(return_value=True)
        w.pipeline.start = Mock()
        w.scan_devices = Mock()
        return w

    yield create, panel, panels
    for w in opened:
        w.close()


@pytest.mark.parametrize("ready_at_click", [True, False])
def test_first_click_after_delayed_screen_does_not_need_full_button(setup_window, ready_at_click):
    create, panel, _ = setup_window
    panel.physical = None
    w = create()
    if ready_at_click:
        panel.physical = FULL
    w.start_button.click()
    if not ready_at_click:
        assert w._resume_after_display and not w.running
        panel.physical = FULL  # no second display event
        QTest.qWait(350)
    assert w.running and w.region == CaptureRegion(*FULL)
    w.pipeline.start.assert_called_once()


@pytest.mark.parametrize("crop", [False, True])
def test_page_explorer_desktop_switch_recovers_original_bounds(setup_window, qt_application, crop):
    create, panel, _ = setup_window
    w = create()
    if crop:
        w.accept_region(QRectF(15, 20, 700, 130))
    requested = w.region
    w.start_button.click()
    assert w.running
    for _ in range(3):
        qt_application.sendEvent(w, QEvent(QEvent.WindowDeactivate))
        panel.availableGeometryChanged.emit()
        qt_application.sendEvent(w, QEvent(QEvent.WindowActivate))
    w.pipeline.start.assert_called_once()
    w.toggle_overlay()
    panel.physical = None
    panel.geometryChanged.emit()
    assert not w.running and w.region is None and w._resume_after_display
    panel.geometryChanged.emit()
    panel.physical = FULL
    QTest.qWait(350)
    assert w.running and w.region == requested and w.overlay_hidden
    assert [call.args[0] for call in w.pipeline.start.call_args_list] == [requested] * 2
    assert not w._retry_timer.isActive()


@pytest.mark.parametrize("pause", ["button", "hotkey", "quick", "stop", "timeout", "unplug", "rotate"])
def test_no_automatic_resume_after_cancel_or_replacement(setup_window, pause):
    create, panel, panels = setup_window
    w = create()
    w.start_button.click()
    panel.physical = None
    panel.geometryChanged.emit()
    assert w._resume_after_display
    if pause == "button":
        w.start_button.click()
    elif pause == "hotkey":
        w.hotkeys.toggled.emit()
    elif pause == "quick":
        w.quick_stop.click()
    elif pause == "stop":
        w.stop()
    elif pause == "timeout":
        w._retry_deadline = displays.monotonic() - 1
        w.on_display_change()
    elif pause == "unplug":
        # Even an identical display name and geometry cannot authorize a new screen.
        panels[0] = Screen("a", (0, 0, 1536, 960), FULL, 2)
        w._screen_removed(panel)
    elif pause == "rotate":
        panel.rotation = 2
    panel.physical = FULL
    w.on_display_change()
    QTest.qWait(180)
    assert not w._resume_after_display and not w.running
    assert w.start_button.text() == "开始翻译"
    w.pipeline.start.assert_called_once()


def test_unknown_rotation_is_retried_without_discarding_selection(setup_window):
    create, panel, _ = setup_window
    w = create()
    w.start_button.click()
    panel.rotation = None
    panel.geometryChanged.emit()
    assert not w.running and w._resume_after_display
    panel.rotation = 0
    panel.geometryChanged.emit()
    assert w.running and w.region == CaptureRegion(*FULL)


def test_screen_restored_while_paused_stays_paused(setup_window):
    create, panel, _ = setup_window
    w = create()
    panel.physical = None
    panel.geometryChanged.emit()
    panel.physical = FULL
    panel.geometryChanged.emit()
    assert w.region == CaptureRegion(*FULL)
    assert not w.running and not w._resume_after_display
    w.pipeline.start.assert_not_called()


def test_manual_crop_no_restart_when_display_changed_during_gap(setup_window):
    create, panel, _ = setup_window
    w = create()
    w.accept_region(QRectF(100, 100, 320, 180))
    w.start_button.click()
    panel.physical = None
    panel.geometryChanged.emit()
    panel.physical = (0, 0, 1920, 1200)
    panel.scale = 1.25
    panel.geometryChanged.emit()
    assert not w.running and w.region is None and not w._resume_after_display
    w.pipeline.start.assert_called_once()
