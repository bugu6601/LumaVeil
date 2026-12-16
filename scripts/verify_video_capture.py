"""Windows x64 smoke test. Only read pixels inside an owned synthetic window.

Run once per backend, e.g. scripts/verify_video_capture.py wgc. No files
are written and no input is sent to the desktop or to other applications.
"""
from pathlib import Path
import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from linguaglass import native
from linguaglass.video_capture import VideoCapture


_PALETTE = [(25, 71, 212), (144, 219, 30), (198, 35, 130), (222, 187, 12)]


class Surface(QWidget):
    offset = 0

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            for i in range(4):
                x, y = i % 2, i // 2
                color = QColor(*_PALETTE[(i+self.offset) % 4])
                painter.fillRect(x*self.width()//2, y*self.height()//2,
                                 self.width()//2, self.height()//2, color)
        finally:
            painter.end()


def capture(backend, region, marker):
    native.enable_capture_dpi()
    cap = VideoCapture(backend)
    try:
        for idx in range(4):
            marker.append(idx)
            until = time.monotonic()+2.0
            while True:
                shot = cap.grab(region)
                if cap.backend != backend:
                    raise RuntimeError(cap.notice)
                pixels = np.asarray(shot)
                h, w = pixels.shape[:2]
                assert (h, w) == (region["height"], region["width"])
                if all(np.abs(pixels[(i//2*2+1)*h//4, (i%2*2+1)*w//4, 2::-1]
                              - np.array(_PALETTE[(i+idx) % 4])).max() <= 10 for i in range(4)):
                    break
                if time.monotonic() > until:
                    raise RuntimeError("未收到预期测试图案，请检查测试窗口是否被遮挡")
                time.sleep(.01)
        print(backend, "4 changes verified at", w, "x", h, flush=True)
    finally:
        cap.close()


def main():
    args = argparse.ArgumentParser()
    args.add_argument("backend", choices=("dxgi", "mss", "wgc"))
    args.add_argument("--repeat", default=1, type=int)
    args.add_argument("--overlay", action="store_true",
                      help="Cover the test area with an excluded overlay and verify the original colors")
    opts = args.parse_args()
    native.enable_dpi_awareness()
    app = QApplication([])
    screen = app.primaryScreen().availableGeometry()
    surface = Surface(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
    surface.setAttribute(Qt.WA_ShowWithoutActivating)
    surface.setAttribute(Qt.WA_TransparentForMouseEvents)
    surface.setGeometry(screen.left()+60, screen.top()+60, 320, 180)
    surface.show()
    overlay = None
    try:
        if opts.overlay:
            overlay = QWidget(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
            overlay.setAttribute(Qt.WA_ShowWithoutActivating)
            overlay.setAttribute(Qt.WA_TransparentForMouseEvents)
            overlay.setGeometry(surface.geometry().adjusted(4, 4, -4, -4))
            overlay.setStyleSheet("background-color: #ffffff")
            if not native.exclude_from_capture(overlay):
                raise RuntimeError("Windows 未接受浮层排除采集设置")
            overlay.show()
        import ctypes as ct
        from ctypes.wintypes import RECT, HWND
        query = ct.WinDLL("user32").GetWindowRect
        query.argtypes = [HWND, ct.POINTER(RECT)]
        rect = RECT()
        app.processEvents()
        if not query(int(surface.winId()), ct.byref(rect)):
            raise OSError("无法取得测试窗口位置")
        region = dict(left=rect.left+16, top=rect.top+16,
                      width=rect.right-rect.left-32, height=rect.bottom-rect.top-32)
        with ThreadPoolExecutor(max_workers=1) as worker:
            for _ in range(opts.repeat):
                marker = []
                run = worker.submit(capture, opts.backend, region, marker)
                while not run.done():
                    if marker and marker[-1] != surface.offset:
                        surface.offset = marker[-1]
                        surface.update()
                    app.processEvents()
                    time.sleep(.003)
                run.result()
    finally:
        if overlay:
            overlay.close()
        surface.close()
        app.processEvents()


if __name__ == "__main__":
    main()
