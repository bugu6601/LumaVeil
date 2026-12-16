"""Icon-only feedback. All events target Qt's virtual display and a temporary profile."""
from unittest.mock import patch

import numpy as np
import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QHoverEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from linguaglass.scenes import SceneDialog
from test_glass import _open, _render, _settle


def choose(w, key):
    w.motion_combo.setCurrentIndex(w.motion_combo.findData(key))


def move(widget, pt=None):
    pt = QPointF(widget.icon_rect().center() if pt is None else pt)
    event = QHoverEvent(QEvent.HoverMove, pt, widget.mapToGlobal(pt), QPointF(-1, -1))
    QApplication.sendEvent(widget, event)


def step(motion, elapsed):
    with patch("linguaglass.glass_motion.monotonic", return_value=motion._started + elapsed):
        motion._step()


@pytest.fixture
def window(tmp_path):
    with _open(tmp_path / "icon-motion.ini") as w:
        w.glass_switch.click()
        choose(w, "on")
        _settle()
        w.workspace.widget().motion.reset()
        yield w


@pytest.mark.parametrize("dark", [False, True])
def test_moving_reflection_changes_only_one_glyph_and_stops(window, dark):
    w = window
    w.theme_combo.setCurrentIndex(int(dark))
    _settle()
    root = w.workspace.widget()
    m = root.motion
    for btn in (w.navigation.button(1), w.commands_button, w.swap_button, w.start_button,
                w.full_button, w.theme_combo, w.brand_mark, w.source_icon):
        before = _render(w)
        box = btn.icon_rect().translated(btn.mapTo(w, QPoint()))
        move(btn)
        assert m.active is btn and m.timer.isActive()
        step(m, .18)
        moving = _render(w)
        step(m, .5)
        held = _render(w)
        assert not m.timer.isActive() and m.active is btn
        assert not np.array_equal(moving, held)
        for image in (moving, held):
            ys, xs = np.where(np.any(image != before, axis=2))
            assert len(xs) > 8
            assert min(xs) >= box.left() and max(xs) <= box.right()
            assert min(ys) >= box.top() and max(ys) <= box.bottom()
        move(btn)
        assert not m.timer.isActive()  # no replay while resting over the same icon
        QApplication.sendEvent(btn, QEvent(QEvent.Leave))
        step(m, .06)
        assert 0 < m.level < 1
        step(m, .2)
        assert m.active is None and not m.timer.isActive()
        assert np.array_equal(before, _render(w))


def test_blank_surfaces_text_and_dialog_background_are_static(window):
    w = window
    root = w.workspace.widget()
    m = root.motion
    before = _render(w)
    for surface in (root, w.composer, w.sidebar, w.hero_title, w.navigation.button(1),
                    w.start_button, w.theme_combo):
        move(surface, surface.rect().center())
        assert not m.timer.isActive() and m.active is None
    assert np.array_equal(before, _render(w))
    d = SceneDialog(w)
    d.setAttribute(Qt.WA_DontShowOnScreen)
    d.show()
    _settle()
    before = _render(d)
    move(d, QPoint(20, 30))
    assert not m.timer.isActive() and np.array_equal(before, _render(d))
    d.reject()


def test_real_hover_hits_symbol_not_caption_and_can_switch_quickly(window):
    w = window
    w.hide()
    w.setAttribute(Qt.WA_DontShowOnScreen, False)
    w.show()
    w.activateWindow()
    _settle()
    m = w.workspace.widget().motion
    nav = w.navigation.button(1)
    QTest.mouseMove(nav, nav.rect().center())
    assert m.active is None
    QTest.mouseMove(nav, nav.icon_rect().center())
    assert m.active is nav
    step(m, .1)
    QTest.mouseMove(nav, nav.rect().center())
    assert m._leaving
    QTest.mouseMove(w.commands_button, w.commands_button.icon_rect().center())
    assert m.active is w.commands_button and not m._leaving
    step(m, .06)
    w.pages.setCurrentIndex(4)
    _settle()
    assert not m.timer.isActive()
    btn = w.quick_text.swap_button
    QTest.mouseMove(btn, btn.icon_rect().center())
    assert m.active is btn
    QTest.mouseMove(w.quick_text.input_edit.viewport())
    step(m, .2)
    assert m.active is None and not m.timer.isActive()


def test_disabled_system_policy_override_and_persistence(tmp_path):
    path = tmp_path / "policy.ini"
    with patch("linguaglass.glass_motion.animations_allowed", return_value=False):
        with _open(path) as w:
            root = w.workspace.widget()
            assert not w.motion_combo.isEnabled() and w.motion_combo.currentData() == "auto"
            w.glass_switch.click()
            assert not root.motion.enabled and w.motion_combo.isEnabled()
            move(w.full_button)
            assert not root.motion.timer.isActive()
            choose(w, "on")
            move(w.full_button)
            assert root.motion.enabled and root.motion.timer.isActive()
            w.glass_switch.click()
            assert root.motion.active is None and not root.motion.timer.isActive()
            w.glass_switch.click()
            assert root.motion.enabled
        with _open(path) as w:
            assert w.workspace.widget().motion.enabled and w.motion_combo.currentData() == "on"
            choose(w, "off")
    with patch("linguaglass.glass_motion.animations_allowed", return_value=True), _open(path) as w:
        root = w.workspace.widget()
        assert w.glass_enabled and w.motion_combo.currentData() == "off" and not root.motion.enabled
        choose(w, "auto")
        assert root.motion.enabled


def test_live_translation_and_settings_unchanged_during_motion(window):
    w = window
    m = w.workspace.widget().motion
    w.running = True
    w.refresh_live()
    w.settings.written.clear()
    with (patch.object(w.pipeline, "start") as start, patch.object(w.pipeline, "stop") as stop,
          patch.object(w.overlay, "set_lines") as lines, patch.object(w.pip, "update") as pip):
        for btn in (w.navigation.button(0), w.swap_button, w.start_button):
            move(btn)
            for i in range(30):
                step(m, i*.016)
        assert not w.settings.written
        choose(w, "off")
        assert not m.timer.isActive() and m.active is None and w.running
        assert w.settings.written == ["ui/glass_motion"]
        assert not any(fn.called for fn in (start, stop, lines, pip))


@pytest.mark.parametrize("width", [360, 1150])
def test_original_button_hit_area_shortcuts_and_cleanup(window, width):
    w = window
    w.resize(width, 620)
    _settle()
    root = w.workspace.widget()
    m = root.motion
    btn = w.navigation.button(1)
    move(btn)
    assert m.active is btn
    QApplication.sendEvent(root, QEvent(QEvent.WindowDeactivate))
    assert not m.timer.isActive() and m.active is None
    QApplication.sendEvent(root, QEvent(QEvent.WindowActivate))
    move(btn)
    step(m, .18)
    QTest.mouseClick(btn, Qt.LeftButton, pos=btn.rect().center())
    assert w.pages.currentIndex() == 1 and m.active is None
    move(w.history_record)
    step(m, .05)
    w.history_record.click()
    assert not w.history.recording and w.history_record.property("iconName") == "pause"
    w.history_record.setDisabled(True)
    move(w.history_record)
    assert not m.timer.isActive() and m.active is None
    move(w.commands_button)
    w.hide()
    assert m.active is None and not m.timer.isActive()
