"""Native rendering verification against this program's own test windows.

No input is sent to other applications. Images contain only the owned test
surface or transparent widget renders. Run from the project root on Windows.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import sys
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import mss
import numpy as np
from PySide6.QtCore import QEventLoop, QTimer, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from linguaglass import native
from linguaglass.types import Box, TranslatedLine
from linguaglass.windows import Overlay, PictureInPicture


class TestSurface(QWidget):
    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setWindowTitle("LinguaGlass native verification surface")

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#17332e"))
        painter.setFont(QFont("Segoe UI", 18))
        painter.setPen(QColor("#ffffff"))
        painter.drawText(32, 96, "Find the key.")
        painter.setFont(QFont("Segoe UI", 11))
        painter.setPen(QColor("#92b0a5"))
        painter.drawText(32, 35, "LinguaGlass owned native test surface")


def settle(milliseconds=350):
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


def save_frame(frame, path):
    h, w = frame.shape[:2]
    image = QImage(frame.data, w, h, frame.strides[0], QImage.Format_ARGB32).copy()
    # MSS provides BGRX; force opaque alpha for the saved comparison images.
    image = image.convertToFormat(QImage.Format_RGB32)
    if not image.save(str(path)):
        raise RuntimeError(f"Could not save {path}")


def alpha_metrics(widget, path):
    image = widget.grab().toImage().convertToFormat(QImage.Format_RGBA8888)
    if not image.save(str(path)):
        raise RuntimeError(f"Could not save {path}")
    values = np.frombuffer(image.bits(), dtype=np.uint8).reshape(image.height(), image.bytesPerLine())
    rgba = values[:, :image.width()*4].reshape(image.height(), image.width(), 4)
    alpha = rgba[:, :, 3]
    bright_ink = (rgba[:, :, 0] > 150) & (rgba[:, :, 1] > 200) & (rgba[:, :, 2] > 150) & (alpha > 200)
    return {"width": image.width(), "height": image.height(),
            "transparent_pixels": int(np.count_nonzero(alpha == 0)),
            "painted_pixels": int(np.count_nonzero(alpha > 0)),
            "bright_ink_pixels": int(np.count_nonzero(bright_ink)),
            "corner_alpha": int(alpha[0, 0]), "transparent_fraction": float(np.mean(alpha == 0))}


def main():
    output = ROOT / "artifacts"
    output.mkdir(exist_ok=True)
    results = {"checks": {}, "environment": {}, "images": []}
    windows = []
    native.enable_dpi_awareness()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    try:
        screen = app.primaryScreen()
        physical = native.monitor_rect(screen.name())
        geometry = screen.geometry()
        dpr = screen.devicePixelRatio()
        results["environment"] = {"windows_build": sys.getwindowsversion().build,
            "screen_name": screen.name(), "device_pixel_ratio": dpr,
            "logical_geometry": [geometry.x(), geometry.y(), geometry.width(), geometry.height()],
            "physical_geometry": physical}
        results["checks"]["physical_monitor_lookup"] = bool(physical)
        results["checks"]["physical_monitor_scale"] = bool(physical and
            abs(physical[2] - geometry.width()*dpr) <= 2 and
            abs(physical[3] - geometry.height()*dpr) <= 2)
        if not physical:
            raise RuntimeError("Physical monitor lookup failed")

        surface = TestSurface()
        windows.append(surface)
        surface.setGeometry(geometry.x()+40, geometry.y()+60,
                            min(900, geometry.width()-80), min(430, geometry.height()-120))
        surface.show()
        surface.raise_()
        settle()
        region = {"left": physical[0]+round(40*dpr), "top": physical[1]+round(60*dpr),
                  "width": round(surface.width()*dpr), "height": round(surface.height()*dpr)}
        capture = mss.MSS()
        before = np.asarray(capture.grab(region)).copy()
        save_frame(before, output/"capture-before-overlay.png")

        overlay = Overlay()
        windows.append(overlay)
        source = Box(40+32, 60+68, 170, 32)
        overlay.set_lines([TranslatedLine("Find the key.", "找到钥匙，继续旅程。", source)])
        excluded = overlay.activate(screen)
        overlay.raise_()
        settle()
        alpha = alpha_metrics(overlay, output/"overlay-transparent.png")
        results["overlay_alpha"] = alpha
        results["checks"]["overlay_background_alpha_zero"] = alpha["corner_alpha"] == 0
        results["checks"]["overlay_text_present"] = alpha["painted_pixels"] > 100
        results["checks"]["overlay_readable_bright_fill"] = alpha["bright_ink_pixels"] > 100
        results["checks"]["overlay_mostly_transparent"] = alpha["transparent_fraction"] > 0.98
        results["checks"]["capture_exclusion_api"] = excluded

        api = native._user32()
        getter = getattr(api, "GetWindowLongPtrW", api.GetWindowLongW)
        getter.argtypes = [wintypes.HWND, ctypes.c_int]
        getter.restype = ctypes.c_ssize_t
        style = int(getter(int(overlay.winId()), native.GWL_EXSTYLE))
        results["overlay_extended_style"] = hex(style)
        results["checks"]["overlay_native_mouse_passthrough"] = bool(style & native.WS_EX_TRANSPARENT)
        results["checks"]["overlay_native_noactivate"] = bool(style & native.WS_EX_NOACTIVATE)
        excluded_frame = np.asarray(capture.grab(region)).copy()
        save_frame(excluded_frame, output/"capture-excluded-overlay.png")

        api.SetWindowDisplayAffinity(int(overlay.winId()), 0)
        settle()
        visible_frame = np.asarray(capture.grab(region)).copy()
        save_frame(visible_frame, output/"capture-visible-overlay.png")
        visible_difference = np.max(np.abs(visible_frame[:, :, :3].astype(np.int16)
                                           - before[:, :, :3].astype(np.int16)), axis=2)
        excluded_difference = np.max(np.abs(excluded_frame[:, :, :3].astype(np.int16)
                                            - before[:, :, :3].astype(np.int16)), axis=2)
        results["capture_comparison"] = {
            "visible_changed_pixels": int(np.count_nonzero(visible_difference > 2)),
            "excluded_changed_pixels": int(np.count_nonzero(excluded_difference > 2)),
            "excluded_max_channel_delta": int(excluded_difference.max())}
        results["checks"]["capture_control_detects_visible_text"] = bool(np.count_nonzero(visible_difference > 2) > 100)
        results["checks"]["capture_exclusion_preserves_underlying_pixels"] = bool(np.count_nonzero(excluded_difference > 2) == 0)
        native.exclude_from_capture(overlay)
        overlay.hide()
        overlay.show()
        settle(80)
        results["checks"]["overlay_reshow_capture_excluded"] = native.exclude_from_capture(overlay)
        reshow_style = int(getter(int(overlay.winId()), native.GWL_EXSTYLE))
        results["checks"]["overlay_reshow_mouse_passthrough"] = bool(reshow_style & native.WS_EX_TRANSPARENT)
        overlay.hide()

        pip = PictureInPicture()
        windows.append(pip)
        pip.move(surface.x()+80, surface.y()+120)
        pip.lines = [TranslatedLine("Find the key.", "找到钥匙，继续旅程。", Box(0, 0, 170, 32))]
        pip.set_locked(True)
        pip.show()
        settle()
        pip_alpha = alpha_metrics(pip, output/"pip-transparent.png")
        results["pip_alpha"] = pip_alpha
        results["checks"]["pip_background_alpha_zero"] = pip_alpha["corner_alpha"] == 0
        results["checks"]["pip_text_present"] = pip_alpha["painted_pixels"] > 100
        results["checks"]["pip_readable_bright_fill"] = pip_alpha["bright_ink_pixels"] > 100
        results["checks"]["pip_capture_excluded"] = native.exclude_from_capture(pip)
        pip_style = int(getter(int(pip.winId()), native.GWL_EXSTYLE))
        results["checks"]["pip_locked_mouse_passthrough"] = bool(pip_style & native.WS_EX_TRANSPARENT)
        results["checks"]["pip_locked_noactivate"] = bool(pip_style & native.WS_EX_NOACTIVATE)
        pip.set_locked(False)
        pip_unlocked_style = int(getter(int(pip.winId()), native.GWL_EXSTYLE))
        results["checks"]["pip_unlock_accepts_mouse"] = not bool(pip_unlocked_style & native.WS_EX_TRANSPARENT)
        results["images"] = ["capture-before-overlay.png", "capture-excluded-overlay.png",
                             "capture-visible-overlay.png", "overlay-transparent.png", "pip-transparent.png"]
        capture.close()
    except Exception:
        results["error"] = traceback.format_exc()
    finally:
        for window in reversed(windows):
            window.close()
        app.processEvents()
        results["passed"] = bool(results["checks"]) and all(results["checks"].values()) and "error" not in results
        (output/"windows-verification.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if results["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
