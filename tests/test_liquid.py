"""Optical and input checks with a virtual display, no screen capture."""
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from linguaglass.glass_optics import render
from linguaglass.windows import RegionEditor
from linguaglass.types import CaptureRegion
from test_glass import _open, _render, _settle


@pytest.fixture
def window(tmp_path):
    with _open(tmp_path / "refract.ini") as w:
        w.glass_switch.click()
        w.motion_combo.setCurrentIndex(w.motion_combo.findData("on"))
        _settle()
        yield w


def drag(button, x, y=0):
    pos = QPointF(button.rect().center() + QPoint(x, y))
    QApplication.sendEvent(button, QMouseEvent(QEvent.MouseMove, pos, button.mapToGlobal(pos),
                                               Qt.NoButton, Qt.LeftButton, Qt.NoModifier))


def tick(row, dt):
    with patch("linguaglass.glass_rows.monotonic", return_value=row.started+dt):
        row.advance()


def pixels(image):
    return np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4).copy()


def plate():
    texture = QImage(220, 124, QImage.Format_RGB32)
    texture.fill(QColor("#151f2a"))
    p = QPainter(texture)
    p.fillRect(34, 0, 3, 124, QColor("#ffffff"))
    p.fillRect(45, 0, 3, 124, QColor("#ffffff"))
    p.fillRect(0, 41, 220, 2, QColor("#ffffff"))
    p.end()
    return SimpleNamespace(layers=(texture, texture), dark=True, reading=False,
                           width=texture.width, height=texture.height)


def test_refracted_line_bends_only_at_the_bevel_and_tracks_position():
    surface = plate()
    def frame(x, light=None):
        return pixels(render(surface, QPoint(x, 0), QRect(0, 0, 120, 90),
                             [(20, 12, 80, 60, 24)], light=light))
    view = frame(0)
    assert view[31, 46, 2] > view[31, 51, 2]+100
    assert view[42, 65, 2] > view[38, 65, 2]+100
    # The vertical line at x=34 bends outwards around the top left corner.
    assert view[16, 31, 2] > view[31, 31, 2]+90
    assert view[24, 34, 2] > view[16, 36, 2]+90
    assert view[31, 46, 2] > frame(8)[31, 46, 2]+100
    left, right = frame(0, (26, 21, 1)), frame(0, (94, 21, 1))
    assert np.array_equal(left[25:57, 39:78], right[25:57, 39:78])
    assert np.count_nonzero(left != right) > 90


@pytest.mark.parametrize("dark", [False, True])
def test_drag_merges_and_springs_back_without_firing_action_or_translating(window, dark):
    w = window
    w.theme_combo.setCurrentIndex(int(dark))
    _settle()
    a, b, row = w.full_button, w.select_button, w.action_glass
    clicked = []
    a.clicked.connect(lambda: clicked.append(1))
    b.clicked.connect(lambda: clicked.append(2))
    w.settings.written.clear()
    w.running = True
    w.refresh_live()
    _settle()
    original = a.geometry(), b.geometry()
    def layer():
        image = QImage(row.size(), QImage.Format_RGBA8888)
        image.fill(Qt.transparent)
        row.render(image, QPoint(), renderFlags=QWidget.DrawChildren)
        return pixels(image)
    still = layer()
    x = (a.geometry().right()+b.x())//2-row.x()
    y = a.geometry().center().y()-row.y()
    assert still[y, x, 3] < 110
    with (patch.object(w.pipeline, "start") as start, patch.object(w.pipeline, "stop") as stop,
          patch.object(w.overlay, "set_lines") as overlay, patch.object(w.pip, "update") as pip):
        QTest.mousePress(a, Qt.LeftButton, pos=a.rect().center())
        tick(row, .17)
        assert row.press == 1 and not row.timer.isActive()
        assert next(row._shapes(True))[3] < next(row._shapes(False))[3]
        drag(a, 30, 2)
        assert row.dragged and row.dx > 10
        joined = layer()
        assert joined[y, x, 3] > 240 and not np.array_equal(joined, still)
        QTest.mouseRelease(a, Qt.LeftButton, pos=a.rect().center()+QPoint(30, 2))
        assert row.timer.isActive() and not a.isDown()
        tick(row, .14)
        assert row.press < 0 and row.dx < 0
        tick(row, .45)
        assert not row.timer.isActive() and row.active is None
        assert np.array_equal(still, layer())
        assert not clicked and not w.settings.written
        assert not any(f.called for f in (start, stop, overlay, pip))
        assert original == (a.geometry(), b.geometry())
    w.running = False


def test_plain_click_and_motion_off(window):
    w = window
    a, row = w.full_button, w.action_glass
    hits = []
    a.clicked.connect(lambda: hits.append(True))
    QTest.mouseClick(a, Qt.LeftButton)
    assert hits == [True] and row.active is a
    w.motion_combo.setCurrentIndex(w.motion_combo.findData("off"))
    assert not row.timer.isActive() and row.active is None
    QTest.mouseClick(a, Qt.LeftButton)
    assert len(hits) == 2 and not row.timer.isActive()
    w.glass_switch.click()
    assert not row.isVisible() and row._still is None


def test_moving_dialog_resamples_plate_but_preserves_fields(window):
    w = window
    d = RegionEditor(w, (0, 0, 1920, 1080), CaptureRegion(20, 30, 960, 540), True)
    try:
        d.setAttribute(Qt.WA_DontShowOnScreen)
        d.open()
        _settle()
        d.move(w.workspace.widget().mapToGlobal(QPoint(12, 12)))
        _settle()
        first = _render(d)
        d.move(d.pos()+QPoint(110, 35))
        _settle()
        second = _render(d)
        assert not np.array_equal(first[12:-12, :9], second[12:-12, :9])
        assert d.values() == (20, 30, 960, 540)
    finally:
        d.reject()
        d.deleteLater()
        _settle()
