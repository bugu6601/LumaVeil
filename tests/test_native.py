import ctypes
from ctypes import wintypes
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QCoreApplication

from linguaglass import native


class NativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def test_capture_exclusion_checks_actual_affinity(self):
        api = Mock()
        api.SetWindowDisplayAffinity.return_value = True
        def read_affinity(hwnd, ptr):
            ctypes.cast(ptr, ctypes.POINTER(wintypes.DWORD)).contents.value = 0x11
            return True
        api.GetWindowDisplayAffinity.side_effect = read_affinity
        with patch.object(native, "_user32", return_value=api), patch.object(native.sys, "getwindowsversion", return_value=SimpleNamespace(build=22631)):
            self.assertTrue(native.exclude_from_capture(SimpleNamespace(winId=lambda: 42)))
            api.SetWindowDisplayAffinity.return_value = False
            self.assertFalse(native.exclude_from_capture(SimpleNamespace(winId=lambda: 42)))
            api.SetWindowDisplayAffinity.return_value = True
            def fallback_affinity(hwnd, ptr):
                ctypes.cast(ptr, ctypes.POINTER(wintypes.DWORD)).contents.value = 1
                return True
            api.GetWindowDisplayAffinity.side_effect = fallback_affinity
            self.assertFalse(native.exclude_from_capture(SimpleNamespace(winId=lambda: 42)))

    def test_old_windows_cannot_claim_exclusion(self):
        api = Mock()
        with patch.object(native, "_user32", return_value=api), patch.object(native.sys, "getwindowsversion", return_value=SimpleNamespace(build=18363)):
            self.assertFalse(native.exclude_from_capture(SimpleNamespace(winId=lambda: 42)))
        api.SetWindowDisplayAffinity.assert_not_called()

    def test_monitor_lookup_returns_physical_negative_origin(self):
        api = Mock()
        def info(handle, pointer):
            value = ctypes.cast(pointer, ctypes.POINTER(native._MonitorInfo)).contents
            value.szDevice = r"\\.\DISPLAY2"
            value.rcMonitor = wintypes.RECT(-2560, 0, 0, 1440)
            return True
        api.GetMonitorInfoW.side_effect = info
        api.EnumDisplayMonitors.side_effect = lambda hdc, rect, callback, data: callback(42, None, None, 0)
        with patch.object(native, "_user32", return_value=api):
            self.assertEqual(native.monitor_rect(r"\\.\DISPLAY2"), (-2560, 0, 2560, 1440))
            self.assertIsNone(native.monitor_rect(r"\\.\DISPLAY1"))

    def test_hotkeys_report_conflicts_and_cleanup_only_successes(self):
        api = Mock()
        api.RegisterHotKey.side_effect = [True, False, True]
        with patch.object(native, "_user32", return_value=api):
            hotkeys = native.GlobalHotkeys()
            calls = []
            hotkeys.toggled.connect(lambda: calls.append("toggle"))
            self.assertEqual(hotkeys.start(), ["Ctrl+Alt+H"])
            self.assertTrue(hotkeys._dispatch(0xB701))
            self.assertFalse(hotkeys._dispatch(0xB702))
            self.assertEqual(calls, ["toggle"])
            hotkeys.stop()
            self.assertEqual(api.UnregisterHotKey.call_count, 2)
            self.assertFalse(hotkeys._dispatch(0xB701))
            hotkeys.stop()
            self.assertEqual(api.UnregisterHotKey.call_count, 2)

    def test_toggle_clickthrough_preserves_unrelated_style(self):
        api = Mock()
        api.GetWindowLongPtrW.return_value = 0x80000
        widget = SimpleNamespace(winId=lambda: 42)
        with patch.object(native, "_user32", return_value=api):
            native.make_clickthrough(widget)
            flags = api.SetWindowLongPtrW.call_args.args[2]
            self.assertTrue(flags & native.WS_EX_TRANSPARENT)
            self.assertTrue(flags & native.WS_EX_NOACTIVATE)
            self.assertTrue(flags & 0x80000)
            api.GetWindowLongPtrW.return_value = flags
            native.make_clickthrough(widget, False)
            unlocked = api.SetWindowLongPtrW.call_args.args[2]
            self.assertFalse(unlocked & native.WS_EX_TRANSPARENT)
            self.assertFalse(unlocked & native.WS_EX_NOACTIVATE)
            self.assertTrue(unlocked & 0x80000)


if __name__ == "__main__":
    unittest.main()
