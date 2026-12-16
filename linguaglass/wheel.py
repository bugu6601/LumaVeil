"""Optional passive wheel hints on the Windows x64 capture thread.

Use a message-only STATIC window owned by this thread. Buffered reads avoid
dispatching every motion packet through Python or Qt. Never translate wheel
ticks to pixels: applications can zoom or change tools instead of scrolling.
"""
import ctypes as c
from ctypes import wintypes as w
import sys

import numpy as np


class _Device(c.Structure):
    _fields_ = [("page", w.USHORT), ("usage", w.USHORT),
                ("flags", w.DWORD), ("target", w.HWND)]


# Win64 RAWINPUTHEADER is 24 bytes. RAWMOUSE.usButtonFlags is at offset 4.
_HEADER = 24
_MOUSE = np.dtype({"names": ["kind", "size", "flags"],
                   "formats": ["<u4", "<u4", "<u2"], "offsets": [0, 4, 28],
                   "itemsize": 48})


def _wheel_in(packets):
    if not len(packets):
        return False
    # The window has registered only the mouse usage. Fail closed on an
    # unexpected layout rather than interpreting other input as a wheel.
    if packets["kind"].any() or not (packets["size"] == 48).all():
        return False
    return bool((packets["flags"] & 0x0C00).any())  # vertical / horizontal


def _api():
    api = c.WinDLL("user32", use_last_error=True)
    api.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                                    c.c_int, c.c_int, c.c_int, c.c_int,
                                    w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p]
    api.CreateWindowExW.restype = w.HWND
    api.DestroyWindow.argtypes = [w.HWND]
    api.RegisterRawInputDevices.argtypes = [c.POINTER(_Device), w.UINT, w.UINT]
    api.GetRegisteredRawInputDevices.argtypes = [c.POINTER(_Device), c.POINTER(w.UINT), w.UINT]
    api.GetRawInputBuffer.argtypes = [c.c_void_p, c.POINTER(w.UINT), w.UINT]
    return api


class WheelProbe:
    def __init__(self):
        self.handle = None
        self._registered = False
        if sys.platform != "win32" or c.sizeof(c.c_void_p) != 8:
            return
        try:
            self.api = _api()
            if self._mouse_target() is not None:
                return  # Do not replace a registration owned by Qt or a plugin.
            self._data = np.empty(1024, dtype=_MOUSE)
            self._size = w.UINT()
            self._ptr = self._data.ctypes.data
            self.handle = self.api.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0,
                                                    -3, None, None, None)  # HWND_MESSAGE
            if self.handle:
                mouse = _Device(1, 2, 0x100, self.handle)  # RIDEV_INPUTSINK
                self._registered = bool(self.api.RegisterRawInputDevices(c.byref(mouse), 1, c.sizeof(mouse)))
                if not self._registered:
                    self.close()
        except (OSError, AttributeError, ValueError, c.ArgumentError):
            self.close()

    def _mouse_target(self):
        devices = (_Device * 32)()
        count = w.UINT(len(devices))
        n = self.api.GetRegisteredRawInputDevices(devices, c.byref(count), c.sizeof(_Device))
        if n < 0 or n > len(devices):
            return 0
        for dev in devices[:n]:
            if (dev.page, dev.usage) == (1, 2):
                return dev.target or 0
        return None

    def poll(self):
        if not self.handle:
            return False
        self._size.value = self._data.nbytes
        try:
            n = self.api.GetRawInputBuffer(self._ptr, c.byref(self._size), _HEADER)
            if not n:
                return False
            if 0 < n <= len(self._data):
                block = self._data[:n]
                active = _wheel_in(block)
                block.view(np.uint8).fill(0)
                return active
        except (OSError, c.ArgumentError):
            pass
        self.close()
        return False

    def close(self):
        if self.handle:
            try:
                if self._registered and self._mouse_target() == self.handle:
                    mouse = _Device(1, 2, 1, None)  # RIDEV_REMOVE
                    self.api.RegisterRawInputDevices(c.byref(mouse), 1, c.sizeof(mouse))
            except (OSError, c.ArgumentError):
                pass
            finally:
                self.api.DestroyWindow(self.handle)
                self.handle = None
