"""Small, defensive Windows helpers; no hooks or injection into games."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from contextlib import contextmanager
import sys

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, Signal

from .windows_version import MIN_BUILD, windows_build

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x11
WM_HOTKEY = 0x0312
WM_DISPLAYCHANGE = 0x007E


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32)]


class _DisplayDevice(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("DeviceName", wintypes.WCHAR * 32),
                ("DeviceString", wintypes.WCHAR * 128), ("StateFlags", wintypes.DWORD),
                ("DeviceID", wintypes.WCHAR * 128), ("DeviceKey", wintypes.WCHAR * 128)]


class _DisplayMode(ctypes.Structure):
    """Display view of DEVMODEW, including the unused driver-independent tail."""
    _fields_ = [
        ("dmDeviceName", wintypes.WCHAR * 32),
        ("dmSpecVersion", wintypes.WORD), ("dmDriverVersion", wintypes.WORD),
        ("dmSize", wintypes.WORD), ("dmDriverExtra", wintypes.WORD),
        ("dmFields", wintypes.DWORD), ("dmPosition", wintypes.POINT),
        ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
        ("printOptions", ctypes.c_short * 5), ("dmFormName", wintypes.WCHAR * 32),
        ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD),
        ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD),
        ("displayOptions", wintypes.DWORD * 10),
    ]


def _user32():
    if sys.platform != "win32":
        return None
    dll = ctypes.WinDLL("user32", use_last_error=True)
    dll.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    dll.SetWindowDisplayAffinity.restype = wintypes.BOOL
    dll.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    dll.GetWindowDisplayAffinity.restype = wintypes.BOOL
    dll.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    dll.RegisterHotKey.restype = wintypes.BOOL
    dll.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    dll.UnregisterHotKey.restype = wintypes.BOOL
    return dll


def _use_physical_pixels(api):
    """Return the previous thread context if an override was required."""
    try:
        current = api.GetThreadDpiAwarenessContext
        current.restype = ctypes.c_void_p
        level = api.GetAwarenessFromDpiAwarenessContext
        level.argtypes = [ctypes.c_void_p]
        level.restype = ctypes.c_int
        if level(current()) == 2:  # DPI_AWARENESS_PER_MONITOR_AWARE
            return None
    except (OSError, AttributeError):
        pass
    try:
        change = api.SetThreadDpiAwarenessContext
        change.argtypes = [ctypes.c_void_p]
        change.restype = ctypes.c_void_p
        return change(ctypes.c_void_p(-4)) or change(ctypes.c_void_p(-3))
    except (OSError, AttributeError):
        return None


@contextmanager
def _physical_query(api):
    """Never leak a temporary coordinate context into a Qt event handler."""
    previous = _use_physical_pixels(api)
    try:
        yield
    finally:
        if previous:
            api.SetThreadDpiAwarenessContext(previous)


def enable_capture_dpi() -> None:
    """Call once on the dedicated capture thread, before acquiring any GDI DC."""
    api = _user32()
    if api is not None:
        _use_physical_pixels(api)


def activity_clock():
    """Return a cheap session activity timestamp reader, or None.

    The capture worker can cut a long idle wait short. The timestamp contains
    no key, pointer, position or wheel data and is never used for displacement.
    """
    if sys.platform != "win32":
        return None
    try:
        class LastInputInfo(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        query = ctypes.WinDLL("user32").GetLastInputInfo
        query.argtypes = [ctypes.POINTER(LastInputInfo)]
        query.restype = wintypes.BOOL
        info = LastInputInfo(ctypes.sizeof(LastInputInfo), 0)

        def read():
            return info.dwTime if query(ctypes.byref(info)) else None

        return read
    except (OSError, AttributeError):
        return None


def enable_dpi_awareness() -> None:
    """Initialize before QApplication, even when process awareness is locked."""
    api = _user32()
    if api is None or QCoreApplication.instance() is not None:
        return
    try:
        fn = api.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = wintypes.BOOL
        fn(ctypes.c_void_p(-4))
    except (OSError, AttributeError):
        try:
            shcore = ctypes.WinDLL("shcore", use_last_error=True)
            shcore.SetProcessDpiAwareness(2)
        except (OSError, AttributeError):
            api.SetProcessDPIAware()
    # A compatibility override can leave the process system-aware. The UI
    # thread must use the same units as the dedicated capture thread.
    _use_physical_pixels(api)


def set_titlebar_dark(widget, dark: bool) -> bool:
    """Apply this window's DWM title-bar theme without changing system settings.

    Attribute 20 is accepted by recent Windows 10/11 versions. Older builds,
    non-Windows platforms and unavailable native windows return False.
    """
    if sys.platform != "win32" or windows_build(sys.getwindowsversion()) < MIN_BUILD:
        return False
    try:
        handle = int(widget.winId())
        if not handle:
            return False
        dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
        setter = dwm.DwmSetWindowAttribute
        setter.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p,
                           wintypes.DWORD]
        setter.restype = ctypes.c_long  # HRESULT is a signed 32-bit value.
        enabled = wintypes.BOOL(bool(dark))
        result = setter(handle, 20, ctypes.byref(enabled), ctypes.sizeof(enabled))
        return result >= 0
    except (OSError, AttributeError, TypeError, ValueError, RuntimeError):
        return False


def _monitors(api):
    """Use callback bounds if MONITORINFOEX is unavailable for a display."""
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                                      ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    api.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                       callback_type, wintypes.LPARAM]
    api.EnumDisplayMonitors.restype = wintypes.BOOL
    result = []

    def visit(handle, hdc, rect, data):
        name = ""
        bounds = rect.contents if rect else None
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(info)
        try:
            query = api.GetMonitorInfoW
            query.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MonitorInfo)]
            query.restype = wintypes.BOOL
            if query(handle, ctypes.byref(info)):
                name = info.szDevice
                area = info.rcMonitor
                if area.right > area.left and area.bottom > area.top:
                    bounds = area
        except (OSError, AttributeError):
            pass
        if bounds and bounds.right > bounds.left and bounds.bottom > bounds.top:
            result.append((name, (bounds.left, bounds.top, bounds.right - bounds.left,
                                  bounds.bottom - bounds.top)))
        return True

    callback = callback_type(visit)
    if not api.EnumDisplayMonitors(None, None, callback, 0):
        return []
    return result


def _current_mode(api, name):
    mode = _DisplayMode()
    mode.dmSize = ctypes.sizeof(mode)
    query = api.EnumDisplaySettingsW
    query.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(_DisplayMode)]
    query.restype = wintypes.BOOL
    if query(name, 0xFFFFFFFF, ctypes.byref(mode)):
        return mode
    return None


def _active_modes(api):
    """EnumDisplaySettingsW reports the current pixel mode without DPI virtualization."""
    query = api.EnumDisplayDevicesW
    query.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(_DisplayDevice), wintypes.DWORD]
    query.restype = wintypes.BOOL
    result = []
    for index in range(256):
        device = _DisplayDevice()
        device.cb = ctypes.sizeof(device)
        if not query(None, index, ctypes.byref(device), 0):
            break
        # ATTACHED_TO_DESKTOP, excluding invisible MIRRORING_DRIVER pseudo-screens.
        if not device.DeviceName or not device.StateFlags & 1 or device.StateFlags & 8:
            continue
        mode = _current_mode(api, device.DeviceName)
        if mode and mode.dmPelsWidth and mode.dmPelsHeight:
            pos = mode.dmPosition
            result.append((device.DeviceName, (pos.x, pos.y, mode.dmPelsWidth, mode.dmPelsHeight)))
    return result


def _monitor_count(api):
    try:
        return api.GetSystemMetrics(80)  # SM_CMONITORS
    except (AttributeError, OSError):
        return 0


def monitor_list() -> list[tuple[str, tuple[int, int, int, int]]]:
    """Current physical desktop rectangles. Missing device names are empty."""
    api = _user32()
    if api is None:
        return []
    with _physical_query(api):
        try:
            rows = _monitors(api)
        except (OSError, AttributeError):
            rows = []
        count = _monitor_count(api)
        if not rows or any(not name for name, _ in rows) or (isinstance(count, int) and count > len(rows)):
            try:
                modes = _active_modes(api)
            except (OSError, AttributeError):
                modes = []
            # Avoid combining two different desktop layouts across a hotplug.
            if modes and {rect for _, rect in rows}.issubset({rect for _, rect in modes}):
                return modes
        return rows


def primary_rect() -> tuple[int, int, int, int] | None:
    """Last resort when Windows itself confirms there is only one screen."""
    api = _user32()
    if api is None:
        return None
    with _physical_query(api):
        if _monitor_count(api) != 1:
            return None
        try:
            w, h = api.GetSystemMetrics(0), api.GetSystemMetrics(1)
            if w > 0 and h > 0:
                return 0, 0, w, h
        except (OSError, AttributeError):
            pass
    return None


def _device_name(name):
    value = name.strip()
    if value[:7].upper() == "DISPLAY" and value[7:].isdecimal():
        return "\\\\.\\" + value.upper()
    return value


def monitor_rect(device_name: str) -> tuple[int, int, int, int] | None:
    """Physical rectangle for a unique Windows device, including DISPLAYn shorthand."""
    if not device_name or not device_name.strip():
        return None
    key = _device_name(device_name).casefold()
    matches = [rect for name, rect in monitor_list() if _device_name(name).casefold() == key]
    return matches[0] if len(matches) == 1 else None


def monitor_rotation(device_name: str) -> int | None:
    """Read current quarter turns, including 180° at unchanged dimensions."""
    if not device_name:
        return None
    api = _user32()
    if api is not None:
        try:
            mode = _current_mode(api, _device_name(device_name))
            if mode and mode.dmFields & 0x80:
                return int(mode.dmDisplayOrientation)
        except (OSError, AttributeError):
            pass
    return None


class DisplayChangeFilter(QAbstractNativeEventFilter):
    """Also recheck when Windows changes modes without changing Qt geometry."""
    def __init__(self, refresh_timer):
        super().__init__()
        self.timer = refresh_timer

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) == b"windows_generic_MSG":
            msg = ctypes.cast(int(message), ctypes.POINTER(wintypes.MSG)).contents
            if msg.message == WM_DISPLAYCHANGE and not self.timer.isActive():
                # Wait for Qt to apply the new geometry, coalescing per-HWND copies.
                self.timer.start()
        return False, 0


def exclude_from_capture(widget) -> bool:
    """True only when Windows actually accepts full capture exclusion."""
    api = _user32()
    if api is None or windows_build(sys.getwindowsversion()) < MIN_BUILD:
        return False
    handle = int(widget.winId())
    if not api.SetWindowDisplayAffinity(handle, WDA_EXCLUDEFROMCAPTURE):
        return False
    affinity = wintypes.DWORD()
    return bool(api.GetWindowDisplayAffinity(handle, ctypes.byref(affinity))
                and affinity.value == WDA_EXCLUDEFROMCAPTURE)


def make_clickthrough(widget, enabled: bool = True) -> None:
    """Set pointer transparency and prevent focus stealing on a top-level widget."""
    api = _user32()
    if api is None:
        return
    handle = int(widget.winId())
    getter = getattr(api, "GetWindowLongPtrW", api.GetWindowLongW)
    setter = getattr(api, "SetWindowLongPtrW", api.SetWindowLongW)
    getter.argtypes = [wintypes.HWND, ctypes.c_int]
    getter.restype = ctypes.c_ssize_t
    setter.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    setter.restype = ctypes.c_ssize_t
    flags = getter(handle, GWL_EXSTYLE) | WS_EX_TOOLWINDOW
    mask = WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
    flags = (flags | mask) if enabled else (flags & ~mask)
    setter(handle, GWL_EXSTYLE, flags)
    api.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, ctypes.c_int, wintypes.UINT]
    api.SetWindowPos.restype = wintypes.BOOL
    # SWP_NOSIZE | NOMOVE | NOZORDER | NOACTIVATE | FRAMECHANGED
    api.SetWindowPos(handle, None, 0, 0, 0, 0, 0x0037)


class _HotkeyFilter(QAbstractNativeEventFilter):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            return False, 0
        msg = ctypes.cast(int(message), ctypes.POINTER(wintypes.MSG)).contents
        if msg.message == WM_HOTKEY and self.owner._dispatch(int(msg.wParam)):
            return True, 0
        return False, 0


class GlobalHotkeys(QObject):
    toggled = Signal()
    hide_requested = Signal()
    pip_requested = Signal()
    _bindings = ((0xB701, "T", "toggled"), (0xB702, "H", "hide_requested"),
                 (0xB703, "P", "pip_requested"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self._registered: set[int] = set()
        self._filter = _HotkeyFilter(self)
        self._installed = False

    def start(self) -> list[str]:
        """Register Ctrl+Alt+T/H/P. Return unavailable shortcut names."""
        api = _user32()
        app = QCoreApplication.instance()
        if api is None or app is None:
            return [f"Ctrl+Alt+{key}" for _, key, _ in self._bindings]
        if not self._installed:
            app.installNativeEventFilter(self._filter)
            self._installed = True
        failed = []
        for identifier, key, _ in self._bindings:
            if identifier in self._registered:
                continue
            # ALT | CONTROL | NOREPEAT
            if api.RegisterHotKey(None, identifier, 0x4003, ord(key)):
                self._registered.add(identifier)
            else:
                failed.append(f"Ctrl+Alt+{key}")
        return failed

    def _dispatch(self, identifier: int) -> bool:
        if identifier not in self._registered:
            return False
        for bound_id, _, signal in self._bindings:
            if bound_id == identifier:
                getattr(self, signal).emit()
                return True
        return False

    def stop(self) -> None:
        api = _user32()
        if api is not None:
            for identifier in self._registered:
                api.UnregisterHotKey(None, identifier)
        self._registered.clear()
        app = QCoreApplication.instance()
        if self._installed and app is not None:
            app.removeNativeEventFilter(self._filter)
        self._installed = False
