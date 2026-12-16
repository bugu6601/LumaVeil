"""Exercise live refraction through real controls on Qt's virtual display."""
from unittest.mock import patch

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QColor

from linguaglass.glossary import Term
from linguaglass.languages import DEFAULT_PAIR
from test_glass import _open, _render, _settle


class _Stripe:
    """A horizontal streak moving between the two edges of a control."""

    def __init__(self, target, root):
        self.top = target.mapTo(root, QPoint()).y() / root.height()
        self.bottom = self.top + target.height() / root.height()
        self.scale = 1 / root.height()

    def draw(self, painter, now, width, height, intensity):
        y = self.top + 4 * self.scale if now < 3 else self.bottom - 16 * self.scale
        painter.setOpacity(intensity)
        painter.fillRect(QRectF(0, y * height, width, 12 * self.scale * height),
                         QColor("#ff2964"))


def _show(w, name):
    if name.startswith("quick_"):
        w.pages.setCurrentIndex(4)
        return getattr(w.quick_text, name[6:])
    if name in ("full_button", "composer", "start_button", "sidebar_toggle"):
        return getattr(w, name)
    if name in ("group_button", "interval_combo", "motion_combo"):
        w.pages.setCurrentIndex(2)
        _settle()
        target = getattr(w, name)
        w.pages.currentWidget().ensureWidgetVisible(target)
        return target
    w.pages.setCurrentIndex(3)
    if name == "lex_ja":
        w.glossary_page.setCurrentIndex(1)
        _settle()
        target = w.pack_page.actions[name]
        # Source checkouts disable package management. Never click this action.
        target.setEnabled(True)
        w.pack_page.ensureWidgetVisible(target)
        return target
    # The search field and language filter only appear for personal terms.
    term = Term(DEFAULT_PAIR, "Test phrase", "测试短语")
    w.glossary_page.terms = {term.key: term}
    w.glossary_page.refresh()
    return getattr(w.glossary_page, name)


@pytest.mark.parametrize("name", ["full_button", "composer", "group_button", "interval_combo",
                                  "add_button", "search", "pairs", "lex_ja",
                                  "start_button", "sidebar_toggle", "motion_combo",
                                  "quick_source_combo", "quick_paste_button"])
def test_streak_passes_through_glass_and_bends_at_its_edge(tmp_path, name):
    with _open(tmp_path / "glass.ini") as w:
        w.theme_combo.setCurrentIndex(w.theme_combo.findData("dark"))
        w.glass_switch.click()
        _settle()
        target = _show(w, name)
        _settle()
        assert target.isEnabled() and not target.visibleRegion().isEmpty()
        root = w.workspace.widget()
        sky = root.sky
        w.settings.written.clear()
        origin = target.mapTo(w, QPoint())
        x, y = origin.x(), origin.y()
        margin = target.width() // 4

        def crop():
            frame = _render(w)
            return frame[y:y+target.height(), x+margin:x+target.width()-margin, :3].astype(int)

        before = crop()
        sky.begin(seed=13)
        sky.timer.stop()
        sky.plate.fill(Qt.transparent)
        sky.stars, sky.streaks = (), [_Stripe(target, root)]
        # Drive the real frame invalidation (including cached Qt effects).
        with patch("linguaglass.night_sky.monotonic", side_effect=[sky.started+2, sky.started+3]):
            sky.advance()
            top = crop()
            sky.advance()
            bottom = crop()
        sky.stop()
        restored = crop()

        # The stripe starts four pixels inside the widget. A transparent
        # stylesheet alone can expose the body, but cannot bend it to row 1.
        delta = np.abs(top - bottom).max(axis=2)
        assert (delta[9:14] > 5).mean() > .25
        assert (delta[1:3] > 5).mean() > .15
        assert (delta[-3:-1] > 5).mean() > .15
        assert (np.abs(restored - before) > 2).mean() < .005
        assert not w.settings.written


@pytest.mark.parametrize("ratio", [1., 1.5])
def test_scrolling_reuses_rays_without_drift_or_stale_frames(ratio):
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QImage, QPainter
    from linguaglass.glass_optics import prepare
    from test_liquid import plate, pixels

    root = plate()
    texture = QImage(root.layers[0].size(), QImage.Format_ARGB32_Premultiplied)
    texture.fill(Qt.transparent)
    root.live_frame = lambda: texture
    rect = QRect(0, 0, 130, 75)
    boxes = [(8, 3, 108, 65, 14)]
    origin = QPoint(4, 3)
    lens = prepare(root, origin, rect, boxes, ratio=ratio, sliding=True)

    def draw(tile):
        image = QImage(rect.size(), QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        with QPainter(image) as painter:
            tile.paint(painter, rect, root)
        return pixels(image).astype(int)

    old = draw(lens)
    normal = draw(prepare(root, origin, rect, boxes, ratio=ratio))
    assert np.abs(normal - old).max() <= 3
    pos = QPoint(4, 21)
    lens.move_to(root, pos)
    moved = draw(lens)
    assert np.abs(moved - old).max() > 80
    maps = lens.maps
    with QPainter(texture) as painter:
        painter.fillRect(0, 29, 220, 6, QColor("red"))
    dynamic = draw(lens)
    assert lens.maps is maps
    assert np.abs(dynamic - moved).max() > 60
    # Lateral position of a projected line must be independent of history.
    expected = draw(prepare(root, pos, rect, boxes, ratio=ratio))
    assert np.abs(dynamic[8:56, 25:95] - expected[8:56, 25:95]).max() <= 3
    texture.fill(Qt.transparent)
    for _ in range(5):
        for dy in (4, 17, -60, 34, 0):
            lens.move_to(root, origin+QPoint(0, dy))
    assert np.array_equal(old, draw(lens))
