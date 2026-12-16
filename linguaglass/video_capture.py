"""Lazy video capture backends. Frames use MSS's physical, top-down BGRA contract."""
from __future__ import annotations

from time import monotonic

from mss.exception import ScreenShotError
import numpy as np


_NAMES = {"wgc": "Windows 图形捕获", "dxgi": "DXGI", "mss": "兼容采集"}
_BLACK_NOTICE = ("选区持续黑屏。请检查范围、播放状态及是否有受保护内容。"
                 "受保护的画面无法识别，可改用已有字幕文件。")


def _create(backend, region):
    if backend == "mss":
        import mss
        return mss.mss()
    from .video_capture_native import NativeCapture
    return NativeCapture(backend, region)


class VideoCapture:
    """One capture thread owns each instance from the first grab through close.

    Only technical failures advance the fallback chain. An ordinary dark scene
    or a protected surface is *not* a reason to try other APIs. Never inspect
    additional displays or expand the selected area to diagnose a black frame.
    """
    def __init__(self, mode="auto", *, prefer_video=True, cancelled=None):
        if mode not in ("auto", *_NAMES):
            raise ValueError("不支持的采集方式")
        self.mode = mode
        self.backend = ""
        self.notice = ""
        self._order = (("wgc", "dxgi", "mss") if prefer_video else
                       ("mss", "wgc", "dxgi"))
        if mode != "auto":
            # Honor the explicit preference first. Compatibility fallback keeps
            # translation available without modifying the saved preference.
            self._order = (mode,) if mode == "mss" else (mode, "mss")
        self._region = None
        self._capture = None
        self._dark_since = None
        self._cancelled = cancelled
        self._next_dark_probe = 0.

    def close(self):
        cap, self._capture = self._capture, None
        self._region = self._dark_since = None
        self.backend = self.notice = ""
        self._next_dark_probe = 0.
        if cap is not None:
            try:
                cap.close()
            except (OSError, ScreenShotError, RuntimeError):
                pass

    def _report(self, frame):
        primary = self._order[0]
        if getattr(self._capture, "protected", False):
            self._dark_since = None
            self.notice = "显示器上有受保护的画面，部分内容无法采集。可改用已有字幕文件。"
            return
        now = monotonic()
        if now >= self._next_dark_probe or self._dark_since is not None:
            self._next_dark_probe = now + .25
            image = np.asarray(frame)
            if (image.ndim != 3 or image.shape[:2] !=
                    (self._region["height"], self._region["width"]) or image.shape[2] < 3):
                raise OSError("采集的画面尺寸无效")
            height, width = image.shape[:2]
            # Ignore the alpha channel, avoid a full frame scan per capture.
            sample = image[::max(1, height//60), ::max(1, width//96), :3]
            if sample.max() <= 6:
                if self._dark_since is None:
                    self._dark_since = now
                elif now - self._dark_since >= 2.5:
                    self.notice = _BLACK_NOTICE
                    return
            else:
                self._dark_since = None
        self.notice = ("" if self.backend == primary else
                       f"{_NAMES[primary]}不可用，已切换到{_NAMES[self.backend]}。")

    def grab(self, region):
        if region != self._region:
            self.close()
        start = self._order.index(self.backend) if self.backend else 0
        for backend in self._order[start:]:
            try:
                if self._cancelled and self._cancelled():
                    raise InterruptedError("采集已停止")
                if self._capture is None:
                    self._capture = _create(backend, region)
                    if self._cancelled and backend != "mss":
                        self._capture.cancelled = self._cancelled
                    self.backend = backend
                    self._region = dict(region)
                frame = self._capture.grab(region)
                if frame is None:
                    raise OSError("采集未返回画面")
                self._report(frame)
                return frame
            except (PermissionError, InterruptedError):
                # Do not try alternate capture providers when the OS explicitly
                # denies access, even if a lower-priority backend is available.
                self.close()
                raise
            except (OSError, RuntimeError, ImportError, AttributeError, ScreenShotError):
                self.close()
                if backend == self._order[-1]:
                    raise OSError("无法采集所选画面，请检查显示器和采集范围。") from None
