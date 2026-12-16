"""Synthetic Win32 responses. Never change the test runner's DPI or displays."""
import ctypes
from ctypes import wintypes
from unittest.mock import Mock, call

import pytest

from linguaglass import native


@pytest.fixture
def api(monkeypatch):
    api = Mock()
    api.EnumDisplayMonitors.return_value = 0
    api.EnumDisplayDevicesW.return_value = 0
    api.GetMonitorInfoW.return_value = 0
    api.GetSystemMetrics.return_value = 1
    api.GetAwarenessFromDpiAwarenessContext.return_value = 2
    monkeypatch.setattr(native, "_user32", lambda: api)
    return api


def set_callback(api, *coords):
    def enumerate_monitors(dc, clip, callback, param):
        for index, bounds in enumerate(coords):
            assert callback(index + 1, None, ctypes.byref(wintypes.RECT(*bounds)), 0)
        return True

    api.EnumDisplayMonitors.side_effect = enumerate_monitors


def set_modes(api, *records):
    def devices(name, index, ptr, flags):
        if index >= len(records):
            return False
        dev = ctypes.cast(ptr, ctypes.POINTER(native._DisplayDevice)).contents
        assert dev.cb == 840
        dev.DeviceName, dev.StateFlags = records[index][:2]
        return True

    def mode(name, index, ptr):
        assert index == 0xFFFFFFFF
        current = ctypes.cast(ptr, ctypes.POINTER(native._DisplayMode)).contents
        assert current.dmSize == 220
        bounds = next(record[2] for record in records if record[0] == name)
        if not bounds:
            return False
        x, y, current.dmPelsWidth, current.dmPelsHeight = bounds
        current.dmPosition = wintypes.POINT(x, y)
        return True

    api.EnumDisplayDevicesW.side_effect = devices
    api.EnumDisplaySettingsW.side_effect = mode


def test_unnamed_callbacks_survive_broken_monitorinfo(api):
    set_callback(api, (-1080, -300, 0, 1620), (0, 0, 1920, 1080), (60, 0, 10, 30))
    api.GetMonitorInfoW.side_effect = OSError()
    assert native.monitor_list() == [("", (-1080, -300, 1080, 1920)), ("", (0, 0, 1920, 1080))]
    assert native.monitor_rect("") is None
    assert native.monitor_rect("DISPLAY1") is None


def test_current_mode_fallback_only_includes_active_desktop_devices(api):
    set_modes(api, ("disconnected", 0, (0, 0, 800, 600)), ("mirror", 9, (0, 0, 1920, 1080)),
              ("no_mode", 1, None), ("empty", 1, (100, -300, 0, 0)),
              (r"\\.\DISPLAY2", 5, (-1440, -40, 1440, 2560)))
    assert native.monitor_list() == [(r"\\.\DISPLAY2", (-1440, -40, 1440, 2560))]
    assert [c.args[0] for c in api.EnumDisplaySettingsW.call_args_list] == [
        "no_mode", "empty", r"\\.\DISPLAY2"]
    assert native.monitor_rect(" display2 ") == (-1440, -40, 1440, 2560)
    assert native.monitor_rect(r"\\.\Display2") == (-1440, -40, 1440, 2560)
    assert native.monitor_rect(r"\\.\DISPLAY1") is None


def test_modes_can_restore_missing_names_if_layout_matches(api):
    set_callback(api, (0, 0, 2560, 1600))
    set_modes(api, ("A", 1, (0, 0, 2560, 1600)), ("B", 1, (2560, -100, 1920, 1080)))
    assert native.monitor_list() == [("A", (0, 0, 2560, 1600)), ("B", (2560, -100, 1920, 1080))]


def test_disagreeing_desktop_modes_are_not_spliced_during_hotplug(api):
    set_callback(api, (0, 0, 2560, 1600))
    set_modes(api, ("A", 1, (0, 0, 1600, 2560)), ("B", 1, (1600, 0, 1920, 1080)))
    assert native.monitor_list() == [("", (0, 0, 2560, 1600))]


def test_ambiguous_name_does_not_identify_a_screen(monkeypatch):
    monkeypatch.setattr(native, "monitor_list", lambda: [
        ("DISPLAY1", (0, 0, 1920, 1080)), (r"\\.\Display1", (-1920, 0, 1920, 1080))])
    assert native.monitor_rect("display1") is None


def test_shorthand_rotation_queries_the_same_canonical_device(api):
    def query(name, mode_id, ptr):
        assert name == r"\\.\DISPLAY2"
        mode = ctypes.cast(ptr, ctypes.POINTER(native._DisplayMode)).contents
        mode.dmFields = 0x80
        mode.dmDisplayOrientation = 2
        return True

    api.EnumDisplaySettingsW.side_effect = query
    assert native.monitor_rotation(" display2 ") == 2


@pytest.mark.parametrize("count,w,h,expected", [
    (0, 1920, 1080, None), (2, 1920, 1080, None), (1, 0, 1080, None),
    (1, 1920, 0, None), (1, 3200, 1800, (0, 0, 3200, 1800)),
])
def test_system_metrics_usable_only_on_confirmed_single_screen(api, count, w, h, expected):
    api.GetSystemMetrics.side_effect = {80: count, 0: w, 1: h}.__getitem__
    assert native.primary_rect() == expected


def test_display_query_restores_original_thread_dpi_on_failure(api):
    api.GetAwarenessFromDpiAwarenessContext.return_value = 0
    api.SetThreadDpiAwarenessContext.return_value = 0x1111222233334444
    api.EnumDisplayMonitors.side_effect = OSError()
    api.EnumDisplayDevicesW.side_effect = OSError()
    assert native.monitor_list() == []
    first, last = api.SetThreadDpiAwarenessContext.call_args_list
    assert first.args[0].value == ctypes.c_void_p(-4).value
    assert last == call(0x1111222233334444)


def test_system_locked_process_can_override_before_qt(api, monkeypatch):
    monkeypatch.setattr(native, "QCoreApplication", Mock())
    native.QCoreApplication.instance.return_value = None
    api.GetAwarenessFromDpiAwarenessContext.return_value = 1
    api.SetProcessDpiAwarenessContext.return_value = False
    native.enable_dpi_awareness()
    api.SetThreadDpiAwarenessContext.assert_called_once()


def test_existing_qt_app_leaves_ui_alone_but_capture_thread_can_use_physical_pixels(api):
    api.GetAwarenessFromDpiAwarenessContext.return_value = 0
    native.enable_dpi_awareness()
    api.SetProcessDpiAwarenessContext.assert_not_called()
    api.SetThreadDpiAwarenessContext.assert_not_called()
    api.SetThreadDpiAwarenessContext.side_effect = [None, 1]
    native.enable_capture_dpi()
    assert [c.args[0].value for c in api.SetThreadDpiAwarenessContext.call_args_list] == [
        ctypes.c_void_p(i).value for i in (-4, -3)]


def test_no_override_for_existing_per_monitor_context(api):
    native.primary_rect()
    native.monitor_list()
    native.enable_capture_dpi()
    api.SetThreadDpiAwarenessContext.assert_not_called()
