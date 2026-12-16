"""Per-row visual font sizing, entirely offscreen with disposable preferences."""
import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QImage, QPainter, QPainterPath

from linguaglass import lettering, windows
from linguaglass.app import MainWindow
from linguaglass.devices import Inventory
from linguaglass.layout import overlaps
from linguaglass.types import Box, TranslatedLine


def fixture(scale=1, dark=False):
    # Intentionally identical OCR dimensions and translations. Only source
    # stroke height differs. The first crop's odd width also exercises stride.
    region = Box(50, 30, 420, 144)
    image = QImage(420 * scale, 144 * scale, QImage.Format_BGR888)
    image.fill(Qt.black if dark else Qt.white)
    p = QPainter(image)
    p.scale(scale, scale)
    lines = []
    for y, h in ((6, 32), (50, 18), (94, 12)):
        for x in range(26, 123, 6):
            p.fillRect(x, y + (40 - h) // 2, 3, h, Qt.white if dark else Qt.black)
        lines.append(TranslatedLine("Same", "同一句", Box(region.x + 20, region.y + y, 135, 40)))
    p.end()
    return lines, region, image


@pytest.mark.parametrize("scale", [1, 2])
@pytest.mark.parametrize("dark", [True, False])
@pytest.mark.parametrize("mode", ["replace", "beside"])
def test_stroke_heights_not_ocr_padding_determine_font(scale, dark, mode):
    lines, region, image = fixture(scale, dark)
    labels = lettering.shape_labels(lines, 540, 270, region, mode, 12, frame=image)
    assert len(labels) == len(lines)
    for i, (label, expected) in enumerate(zip(labels, (32, 18, 12))):
        assert label.cover == (mode == "replace")
        assert label.path.boundingRect().height() == pytest.approx(expected, abs=1)
        assert all(not overlaps(label.box, prev.box) for prev in labels[:i])
        assert all(not overlaps(label.box, other.box) for other in lines if other != label.line)
        assert label.path.boundingRect().top() >= label.box.y
        assert label.path.boundingRect().bottom() <= label.box.bottom


def test_late_frame_scroll_reuse_and_clear(monkeypatch):
    lines, region, frame = fixture()
    overlay = windows.Overlay()
    try:
        overlay.resize(540, 270)
        overlay.region = region
        overlay.set_lines(lines)
        assert overlay.labels[-1].path.boundingRect().height() > 25
        overlay.set_frame(frame)
        assert overlay.labels[-1].path.boundingRect().height() == pytest.approx(12)
        monkeypatch.setattr(lettering._SourceInk, "height", lambda *_: pytest.fail("re-measured existing row"))
        moved = [TranslatedLine(l.source, l.text, Box(l.box.x, l.box.y - 1, l.box.w, l.box.h)) for l in lines]
        overlay.set_lines(moved)
        assert overlay.labels[-1].path.boundingRect().height() == pytest.approx(12)
        overlay.set_lines([])
        assert not overlay._font_cache
    finally:
        overlay.close()


def test_retry_if_new_text_is_delivered_before_its_preview():
    lines, region, frame = fixture()
    overlay = windows.Overlay()
    try:
        overlay.resize(540, 270)
        overlay.region = region
        blank = frame.copy()
        blank.fill(Qt.white)
        overlay.set_frame(blank)
        overlay.set_lines(lines)
        assert overlay._retry_font
        overlay.set_frame(frame)
        assert overlay.labels[-1].path.boundingRect().height() == pytest.approx(12)
        assert not overlay._retry_font
        overlay.set_frame(blank)
        assert overlay.labels[-1].path.boundingRect().height() == pytest.approx(12)
    finally:
        overlay.close()


@pytest.mark.parametrize("ratio", [1, 1.25, 1.5, 2, 2.5])
def test_twelve_physical_pixel_row_is_not_rejected_at_high_dpi(ratio):
    line = TranslatedLine("Example", "小字", Box(40, 35, 140 / ratio, 12 / ratio))
    label, = lettering.shape_labels([line], 210, 140, None, "replace", 19, device_scale=ratio)
    assert label.path.boundingRect().height() * ratio == pytest.approx(9.6)


def test_long_translation_keeps_complete_geometry_and_respects_clipped_neighbours():
    line = TranslatedLine("Keep me", "这里完整保留较长的译文和末尾数字123", Box(10, 10, 160, 36))
    other = TranslatedLine("Pending", "", Box(10, 43, 155, 32))
    label, = lettering.shape_labels([line, other], 180, 100, None, "replace", 19)
    actual = label.path.boundingRect()
    assert actual.width() <= line.box.w
    assert actual.bottom() < other.box.y
    reference = QPainterPath()
    reference.addText(0, 0, lettering._font(lettering._Matched.em), line.text)
    assert label.path.elementCount() == reference.elementCount()


def test_transparent_pip_uses_logical_source_sizes(monkeypatch):
    lines, region, frame = fixture(2)
    overlay = windows.Overlay()
    pip = windows.PictureInPicture()
    try:
        pip.locked = True
        pip.overlay = overlay
        overlay.resize(540, 270)
        overlay.region = region
        overlay.set_frame(frame)
        overlay.set_lines(lines)
        pip.lines = [TranslatedLine(l.source, l.text, Box(0, 0, 270, 80)) for l in lines]
        observed = []
        monkeypatch.setattr(windows, "outlined", lambda p, text, box, font: observed.append(font.pixelSize()))
        pip.grab()
        assert observed == [l.font_pixels for l in overlay.labels]
        assert observed[0] > observed[1] > observed[2]
    finally:
        pip.close()
        overlay.close()


def test_long_title_does_not_leave_small_transparent_pip_blank(monkeypatch):
    overlay = windows.Overlay()
    pip = windows.PictureInPicture()
    try:
        pip.resize(280, 160)
        pip.locked = True
        pip.overlay = overlay
        title = "原文是大字号的标题，画中画很小时也应显示完整译文。"
        overlay.set_lines([TranslatedLine("Heading", title, Box(5, 5, 420, 112))])
        seen = []
        monkeypatch.setattr(windows, "outlined", lambda p, text, box, font: seen.append(text))
        pip.grab()
        assert seen == [title]
    finally:
        pip.close()
        overlay.close()


def test_live_switch_preserves_manual_size_and_reloads(tmp_path, monkeypatch):
    path = str(tmp_path / "lettering.ini")
    prefs = QSettings(path, QSettings.IniFormat)
    prefs.setValue("font_size", 16)
    window = MainWindow(inventory=Inventory(), settings=prefs, register_hotkeys=False)
    try:
        assert window.match_font_switch.isChecked() and not window.font_slider.isEnabled()
        assert "可能增加排版耗时" in window.match_font_switch.text()
        lines, region, frame = fixture()
        window.overlay.resize(540, 270)
        window.overlay.region = region
        window.overlay.set_frame(frame)
        window.overlay.set_lines(lines)
        monkeypatch.setattr(lettering._SourceInk, "height", lambda *_: pytest.fail("measured in manual mode"))
        window.match_font_switch.click()
        assert window.font_slider.isEnabled() and window.font_slider.value() == 16
        assert not window.overlay.match_font
        expected = lettering.shape_labels(lines, 540, 270, region, "replace", 16, match_font=False)
        assert [l.path for l in window.overlay.labels] == [l.path for l in expected]
        window.font_slider.setValue(21)
        assert window.overlay.font_size == window.pip.font_size == 21
        prefs.sync()
    finally:
        window.close()
    restored = MainWindow(inventory=Inventory(), settings=QSettings(path, QSettings.IniFormat), register_hotkeys=False)
    try:
        assert not restored.overlay.match_font and restored.font_slider.isEnabled()
        assert restored.font_slider.value() == 21
        restored.match_font_switch.click()
        assert restored.overlay.match_font and not restored.font_slider.isEnabled()
    finally:
        restored.close()
