"""Rendering regressions use Qt's offscreen plugin, not the user's desktop."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from linguaglass.windows import Overlay, Preview, PictureInPicture, wrapped, outlined
from linguaglass.types import Box, TranslatedLine


def test_wrapped_long_text_has_explicit_ellipsis():
    app = QApplication.instance() or QApplication([])
    font = QFont("Microsoft YaHei UI", 19)
    rows = wrapped("很长的游戏剧情介绍"*100, font, 100)
    assert len(rows) <= 8
    assert rows[-1].endswith("…")


def test_chinese_glyph_fill_remains_bright():
    app = QApplication.instance() or QApplication([])
    image = QImage(400, 100, QImage.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    outlined(painter, "北门已经锁上", Box(5, 5, 390, 90), QFont("Microsoft YaHei UI", 19))
    painter.end()
    bright = sum(image.pixelColor(x,y).green()>180 and image.pixelColor(x,y).alpha()>180
                 for x in range(image.width()) for y in range(image.height()))
    assert bright > 50
    assert image.pixelColor(399, 99).alpha() == 0


def test_preview_and_pip_share_the_screen_anchor_with_a_scaled_and_offset_crop():
    app = QApplication.instance() or QApplication([])
    overlay = Overlay()
    overlay.resize(960, 640)
    overlay.region = Box(150, 200, 320, 160)
    # The preview buffer may have a different resolution from the source.
    image = QImage(640, 320, QImage.Format_RGB32)
    image.fill(QColor("#eeeeee"))
    overlay.set_frame(image)
    src = Box(180, 230, 120, 36)
    assert overlay.set_lines([TranslatedLine("Hello", "你好", src)]) == 1
    preview = Preview()
    pip = PictureInPicture()
    pip.transparent = False
    pip.locked = True
    for widget in (pip, preview):
        widget.overlay = overlay
        widget.image = image
        widget.resize(480, 300)
        # 1.5x fit with 30px letterboxing. A light background needs dark ink.
        result = widget.grab().toImage()
        assert result.pixelColor(20, 60).lightness() > 210
        ink = [(x, y) for y in range(30, 270) for x in range(480)
               if result.pixelColor(x, y).lightness() < 100]
        assert len(ink) > 30
        assert all(45 <= x < 225 and 75 <= y < 129 for x, y in ink)
        widget.close()
    overlay.close()


def test_small_or_empty_source_is_never_masked_without_readable_text():
    app = QApplication.instance() or QApplication([])
    overlay = Overlay()
    for line in [TranslatedLine("Go", "继续前进", Box(10, 20, 9, 20)),
                 TranslatedLine("Waiting", "", Box(10, 20, 160, 24))]:
        assert overlay.set_lines([line]) == 0
        assert not overlay.labels
    overlay.close()
