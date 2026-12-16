"""Offscreen scroll layout, stale label rejection and exact preview colors."""
import numpy as np
import pytest
from PySide6.QtGui import QColor, QImage, QPainter

from linguaglass import lettering, windows
from linguaglass.types import Box, TranslatedLine


@pytest.fixture
def overlay():
    widget = windows.Overlay()
    widget.resize(810, 580)
    widget.region = Box(37.25, 25.75, 704.25, 475)
    yield widget
    widget.close()


def rows(dy=0):
    return [TranslatedLine(str(i), "" if i == 2 else "正文", Box(80.25, 125 + i * 39 + dy, 210, 25))
            for i in range(7)]


@pytest.mark.parametrize("mode", ["replace", "beside"])
@pytest.mark.parametrize("matched", [True, False])
def test_scroll_moves_existing_outlines_without_rerunning_layout(overlay, monkeypatch, mode, matched):
    overlay.placement = mode
    overlay.match_font = matched
    assert overlay.set_lines(rows()) == 6
    base = overlay.labels
    monkeypatch.setattr(windows, "shape_labels", lambda *_a, **_k: pytest.fail("re-shaped every line"))
    for px in [1, 2, 27, -8, -9, 79, -55, 0] * 4:
        dy = px / 1.5
        assert overlay.set_lines(rows(dy)) == len(base)
        for old, current in zip(base, overlay.labels):
            assert current.font_pixels == old.font_pixels
            assert current.cover == old.cover == (mode == "replace")
            assert current.box.y == pytest.approx(old.box.y + dy)
            assert current.path.boundingRect().center().y() == pytest.approx(
                old.path.boundingRect().center().y() + dy)
            if not px:
                assert current.path == old.path
                assert current.box == old.box


def test_sticky_controls_survive_scroll_and_collision_forces_relayout(overlay, monkeypatch):
    fixed = [TranslatedLine("Menu", "菜单", Box(50, 35, 270, 28)),
             TranslatedLine("Sidebar", "侧栏", Box(570, 180, 120, 26))]
    overlay.set_lines(fixed + rows())
    anchors = overlay.labels[:2]
    calls = []

    def measure(*args, **kwargs):
        calls.append(True)
        return lettering.shape_labels(*args, **kwargs)

    monkeypatch.setattr(windows, "shape_labels", measure)
    overlay.set_lines(fixed + rows(-1.6))
    assert not calls
    assert overlay.labels[:2] == anchors
    assert overlay.labels[2].box.y == pytest.approx(123.4)
    overlay.set_lines(fixed + rows(-75))
    assert len(calls) == 1
    assert all(not lettering.overlaps(label.box, other.box)
               for i, label in enumerate(overlay.labels) for other in overlay.labels[:i])


def test_rebuild_after_clipping_translation_and_style_changes(overlay):
    overlay.set_lines(rows())
    overlay.set_lines(rows(-107))
    assert overlay.labels[0].box.y == overlay.region.y
    overlay.set_lines(rows())
    assert overlay.labels[0].box == rows()[0].box
    fresh = rows(-8)
    fresh[2] = TranslatedLine("2", "新译文", fresh[2].box)
    assert overlay.set_lines(fresh) == 7
    assert overlay.labels[2].line == fresh[2]
    overlay.match_font = False
    overlay.placement = "beside"
    overlay.relayout()
    assert all(not label.cover and label.font_pixels is None for label in overlay.labels)
    overlay.set_lines([])
    assert not overlay.labels and not overlay.placed and not overlay._font_cache


@pytest.mark.parametrize("ratio", [1.25, 1.5, 1.75, 2, 2.25])
def test_physical_coverage_never_grows_a_pixel_at_fractional_dpi(overlay, ratio):
    overlay.region = None
    target = QImage(500, 400, QImage.Format_ARGB32_Premultiplied)
    for y in (162, 62, 25, 136, 51, 202, 162):
        line = TranslatedLine("Page", "网页", Box(80/ratio, y/ratio, 250/ratio, 22/ratio))
        assert overlay.set_lines([line]) == 1
        assert overlay.placed[0][1].y == line.box.y
        target.fill(0)
        painter = QPainter(target)
        painter.scale(ratio, ratio)
        lettering.paint_labels(painter, overlay.labels, QImage(), Box(0, 0, 810, 580))
        painter.end()
        assert [target.pixelColor(100, row).alpha() for row in (y-1, y, y+21, y+22)] == [0, 255, 255, 0]
        assert [target.pixelColor(x, y+5).alpha() for x in (79, 80, 329, 330)] == [0, 255, 255, 0]


@pytest.mark.parametrize("scale", [.83, 1, 1.25])
def test_scroll_batch_medians_match_scalar_paint_at_fractional_dpi(scale):
    region = Box(39.4, 27.8, 660, 401)
    lines = [TranslatedLine(str(i), "译文", Box(40 + i/5, 28 + i*36, 40 + i*52, 26))
             for i in range(11)]
    labels = lettering.shape_labels(lines, 780, 480, region, "replace", 19)

    def paint(frame):
        image = QImage(960, 630, QImage.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        painter.scale(scale, scale)
        lettering.paint_labels(painter, labels, frame, region)
        painter.end()
        return image

    # The live BGR preview has row padding. RGB32 uses the original scalar
    # QColor path, providing a pixel-level reference for the batched path.
    frame = QImage(473, 289, QImage.Format_BGR888)
    for color in ("#828282", "#fcf7ed", None):
        if color:
            frame.fill(QColor(color))
        else:
            pixels = np.ndarray((289, 473, 3), np.uint8, frame.bits(),
                                strides=(frame.bytesPerLine(), 3, 1))
            pixels[:] = np.random.default_rng(24).integers(0, 256, size=pixels.shape, dtype=np.uint8)
        assert paint(frame) == paint(frame.convertToFormat(QImage.Format_RGB32))
