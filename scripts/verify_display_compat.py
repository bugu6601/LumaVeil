"""Cross-check Windows, Qt and MSS display bounds without reading screen pixels.

Every process awareness setting and Qt scale factor is local to a fresh child.
No window, settings store, screenshot, or report file is created.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys


MODES = {"default": None, "unaware": -1, "system": -2}
SCALES = ("", "1.25", "1.3333")


def _awareness():
    user = ctypes.WinDLL("user32")
    user.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    user.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    return user.GetAwarenessFromDpiAwarenessContext(user.GetThreadDpiAwarenessContext())


def _capture_bounds():
    """Follow the order of operations of the dedicated capture thread."""
    from linguaglass import native
    native.enable_capture_dpi()
    import mss
    with mss.MSS() as source:
        # The first entry is a virtual bounding rectangle, never a panel.
        rects = [(m["left"], m["top"], m["width"], m["height"]) for m in source.monitors[1:]]
        return _awareness(), sorted(rects)


def _child(mode):
    context = MODES[mode]
    if context is not None:
        # Simulate an awareness setting already locked before Qt starts.
        user = ctypes.WinDLL("user32", use_last_error=True)
        if not user.SetProcessDpiAwarenessContext(ctypes.c_void_p(context)):
            raise ctypes.WinError(ctypes.get_last_error())
    initial = _awareness()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from PySide6.QtCore import QRectF
    from PySide6.QtWidgets import QApplication
    from linguaglass import health_worker, native
    from linguaglass.displays import DisplayMixin
    from linguaglass.types import CaptureRegion

    class Selected(DisplayMixin):
        def __init__(self, screen):
            self.screen = screen

        def current_screen(self):
            return self.screen

    native.enable_dpi_awareness()
    app = QApplication([])
    status, detail = health_worker._displays()
    with ThreadPoolExecutor(max_workers=1) as pool:
        capture_level, mss_bounds = pool.submit(_capture_bounds).result(timeout=12)
    ui_level = _awareness()
    screens = app.screens()
    displays = [Selected(screen)._read_display() for screen in screens]
    qt_bounds = sorted(d.physical for d in displays if d)
    covers = all(d and d.capture(QRectF(0, 0, *d.logical[2:])) == CaptureRegion(*d.physical)
                 for d in displays)
    passed = (status in ("ok", "warning") and capture_level == ui_level == 2
              and covers and bool(qt_bounds) and qt_bounds == mss_bounds)
    row = dict(mode=mode, scale=os.environ.get("QT_SCALE_FACTOR", "native"),
               levels=[initial, ui_level, capture_level], health=status,
               dpr=[s.devicePixelRatio() for s in screens],
               physical=qt_bounds, passed=passed)
    if not passed:
        row.update(capture=mss_bounds, detail=detail)
    print(json.dumps(row, ensure_ascii=False))
    return 0 if passed else 1


def main():
    if sys.platform != "win32":
        raise SystemExit("Use a local Windows desktop.")
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        return _child(sys.argv[2])
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("QT_")}
    env["QT_QPA_PLATFORM"] = "windows"
    failures = 0
    for mode in MODES:
        for scale in SCALES:
            child_env = env.copy()
            if scale:
                child_env["QT_SCALE_FACTOR"] = scale
            result = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()), "--child", mode],
                env=child_env, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace")
            print(result.stdout.strip(), flush=True)
            if result.returncode:
                print(mode, scale or "native", result.returncode, result.stderr, file=sys.stderr)
                failures += 1
    print(f"{len(MODES) * len(SCALES)} isolated display checks, {failures} failures.")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
