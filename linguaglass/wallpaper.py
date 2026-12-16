"""An optional local GIF for the workspace's decorative glass texture."""
from __future__ import annotations

import os
from pathlib import Path
from struct import unpack_from

from PySide6.QtCore import QEvent, QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QImageReader, QMovie, QPainter


_MAX_BYTES = 64 * 1024 * 1024
_MAX_EDGE = 1600
_MIN_DELAY = 34


def _local_path(path):
    raw = os.fsdecode(path).replace("\\", "/")
    if raw.startswith("//") or ":" in os.path.splitdrive(raw)[1] or Path(raw).suffix.lower() != ".gif":
        raise ValueError("请选择本机的 .gif 文件。")
    file = Path(raw).absolute()
    if os.name == "nt":
        from ctypes import windll
        if file.drive.startswith("\\\\") or windll.kernel32.GetDriveTypeW(file.anchor) == 4:
            raise ValueError("请先把网络文件复制到本机。")
    if not file.is_file():
        raise ValueError("找不到本地 GIF，请重新选择文件。")
    if os.name == "nt":
        from stat import FILE_ATTRIBUTE_OFFLINE
        if file.stat().st_file_attributes & FILE_ATTRIBUTE_OFFLINE:
            raise ValueError("请先将 GIF 下载到本机，再选择本地文件。")
    return str(file)


def _check_size(width, height):
    if min(width, height) < 1 or max(width, height) > 4096 or width * height > 4096 * 2160:
        raise ValueError("GIF 尺寸无效或过大，请将长边缩至 4096 以内，总像素不超过 4096 × 2160。")


def _open_movie(path):
    with open(path, "rb") as device:
        if os.fstat(device.fileno()).st_size > _MAX_BYTES:
            raise ValueError("请选择不超过 64 MiB 的 GIF 文件。")
        header = device.read(13)
        if len(header) != 13 or header[:6] not in (b"GIF87a", b"GIF89a"):
            raise ValueError("文件不是有效的 GIF 图片。")
        _check_size(*unpack_from("<HH", header, 6))
        device.seek(-1, os.SEEK_END)
        if device.read(1) != b";":
            raise ValueError("GIF 文件不完整，请重新选择。")
    # Pass a filename, not an external QFile. CacheNone reopens it on rewind.
    movie = QMovie(path, b"gif")
    movie.setCacheMode(QMovie.CacheNone)
    if not movie.jumpToNextFrame() or movie.currentImage().isNull() or movie.currentFrameNumber() < 0:
        raise ValueError("无法读取 GIF，请检查图片是否损坏。")
    _check_size(movie.currentImage().width(), movie.currentImage().height())
    return movie


def _cover(image, size):
    """Crop in source space so a portrait GIF never needs a huge intermediate."""
    w, h = size.width(), size.height()
    scale = min(image.width() / w, image.height() / h)
    sw, sh = scale * w, scale * h
    source = QRectF((image.width() - sw) / 2, (image.height() - sh) / 2, sw, sh)
    ratio = min(1., scale, _MAX_EDGE / max(w, h))
    frame = QImage(max(1, round(w * ratio)), max(1, round(h * ratio)),
                   QImage.Format_ARGB32_Premultiplied)
    painter = QPainter(frame)
    try:
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawImage(QRectF(frame.rect()), image, source)
    finally:
        painter.end()
    return frame


class Wallpaper(QObject):
    """One streaming decoder per workspace. No snapshots or global image cache."""

    failed = Signal(str)

    def __init__(self, root):
        super().__init__(root)
        self.path = ""
        self._root = root
        self._window = root
        self._movie = None
        self._still = False
        self._size = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._advance)
        root.installEventFilter(self)
        self._watch_window()

    @property
    def active(self):
        return self._timer.isActive()

    def load(self, path):
        try:
            path = _local_path(path)
            movie = _open_movie(path)
        except (OSError, TypeError) as exc:
            raise ValueError("无法读取本地 GIF，请重新选择文件。") from exc
        self._release()
        movie.setParent(self)
        self._movie = movie
        self.path = path
        self.sync()

    def _release(self):
        self._timer.stop()
        if self._movie is not None:
            if self._movie.device() is not None:
                self._movie.device().close()
            self._movie.deleteLater()
            self._movie = None
        self._still = False
        self._size = None
        self.path = ""

    def clear(self):
        self._release()
        self._root.set_live_frame(None)

    def _watch_window(self):
        window = self._root.window()
        if window is not self._window:
            if self._window is not self._root:
                self._window.removeEventFilter(self)
            self._window = window
            if window is not self._root:
                window.installEventFilter(self)

    def eventFilter(self, obj, event):
        kind = event.type()
        if obj is self._root and kind in (QEvent.ParentChange, QEvent.Show):
            self._watch_window()
        if self._movie is not None:
            if kind == QEvent.Hide:
                self._pause()
            elif kind in (QEvent.Show, QEvent.WindowStateChange) or (
                    obj is self._root and kind == QEvent.Resize):
                self.sync()
        return False

    def _visible(self):
        return (self._root.layers and self._root.isVisible()
                and not self._root.size().isEmpty() and not self._window.isMinimized())

    def _pause(self):
        self._timer.stop()
        if self._size is not None:
            self._size = None
            self._root.set_live_frame(None)

    def sync(self):
        """Call after changing glass settings. Show, hide and resize are automatic."""
        if self._movie is None:
            return
        if not self._visible():
            self._pause()
            return
        size = self._root.size()
        if size != self._size:
            self._size = size
            self._root.set_live_frame(_cover(self._movie.currentImage(), size))
        if not self._still and not self.active:
            # Drive QMovie ourselves to bound decoding as well as repainting.
            self._timer.start(max(_MIN_DELAY, self._movie.nextFrameDelay()))

    def _advance(self):
        movie = self._movie
        if movie is None or not self._visible():
            self._pause()
            return
        try:
            previous = movie.currentFrameNumber()
            advanced = movie.jumpToNextFrame()
            if movie.lastError() != QImageReader.UnknownError or movie.currentFrameNumber() < 0:
                raise ValueError("GIF 解码失败，已恢复默认背景。")
            if previous == movie.currentFrameNumber() == 0:
                # A single-frame GIF can also be marked for infinite looping.
                self._still = True
                return
            # Repeat even when the author omitted the loop extension.
            if not advanced and not movie.jumpToFrame(0):
                raise ValueError("无法重播 GIF，已恢复默认背景。")
            image = movie.currentImage()
            if image.isNull():
                raise ValueError("GIF 画面损坏，已恢复默认背景。")
            _check_size(image.width(), image.height())
        except ValueError as exc:
            self.clear()
            self.failed.emit(str(exc))
            return
        self._size = None
        self.sync()
