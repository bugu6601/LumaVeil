"""Private-profile Qt tests. No system keyboard registration or live screen input."""
from unittest.mock import patch

import numpy as np
import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from linguaglass.commands import commands_for
from test_glass import _open, _render, _settle


def chord(w, first=Qt.Key_D, second=Qt.Key_Y):
    QTest.keyPress(w, first, Qt.ControlModifier)
    QTest.keyPress(w, second, Qt.ControlModifier)


def up(w):
    for key in (Qt.Key_D, Qt.Key_Y):
        QTest.keyRelease(w, key, Qt.ControlModifier)


def test_fresh_window_follows_system_and_remembers_explicit_choice(tmp_path, monkeypatch):
    path = tmp_path / "theme.ini"
    hints = QApplication.styleHints()
    monkeypatch.setattr(hints, "colorScheme", lambda: Qt.ColorScheme.Dark)
    with _open(path) as w:
        assert w.theme_combo.currentData() == "system" and w.dark_theme
        assert not w.glass_enabled and not w.glass_switch.isChecked()
        assert w.mode_combo.currentData() == "auto"
        assert all(c.currentData() == "auto" for c in w.device_combos.values())
        assert w.thread_combo.currentData() == 0 and w.group_plan.mode == "auto"
        assert not w.workspace.widget().sky.armed
        w.theme_combo.setCurrentIndex(w.theme_combo.findData("light"))
        w.glass_switch.click()
    with _open(path) as w:
        assert w.glass_enabled and not w.dark_theme and w.theme_combo.currentData() == "light"
        assert not w.workspace.widget().sky.armed


@pytest.mark.parametrize("follow", [True, False])
def test_local_chord_visibility_lifecycle_and_spring_cleanup(tmp_path, monkeypatch, follow):
    hints = QApplication.styleHints()
    monkeypatch.setattr(hints, "colorScheme", lambda: Qt.ColorScheme.Dark)
    with _open(tmp_path / "local.ini") as w:
        if not follow:
            w.theme_combo.setCurrentIndex(w.theme_combo.findData("dark"))
        sky = w.workspace.widget().sky
        chord(w)
        assert not sky.isVisible()
        up(w)
        w.glass_switch.click()
        _settle()
        assert sky.armed and sky.plate is None
        plain = _render(w)
        w.settings.written.clear()
        target = w.full_button
        QTest.keyClick(target, Qt.Key_D, Qt.ControlModifier)
        QTest.keyClick(target, Qt.Key_Y, Qt.ControlModifier)
        assert not sky.isVisible()
        chord(target, Qt.Key_Y, Qt.Key_D)
        assert sky.isVisible() and sky.timer.isActive()
        assert sky.testAttribute(Qt.WA_TransparentForMouseEvents)
        assert sky.parentWidget() is w.workspace.widget() and not sky.isWindow()
        started = sky.started
        QApplication.sendEvent(target, QKeyEvent(QEvent.KeyPress, Qt.Key_Y,
                              Qt.ControlModifier, "", True))
        assert sky.started == started
        up(target)
        with patch("linguaglass.night_sky.monotonic", return_value=started+3.35):
            sky.advance()
            mid = _render(w)
            assert np.any(mid != plain, axis=2).mean() > .17
        with patch("linguaglass.night_sky.monotonic", return_value=started+4.1):
            sky.advance()
            assert np.count_nonzero(mid != _render(w)) > 900
        with patch("linguaglass.night_sky.monotonic", return_value=started+sky.duration+.1):
            sky.advance()
        assert not sky.timer.isActive() and sky.plate is None and not sky.isVisible()
        assert not w.settings.written
        assert not any("流星" in c.label or "流星" in c.tags for c in commands_for(w))
        chord(w)
        up(w)
        assert sky.isVisible()
        monkeypatch.setattr(hints, "colorScheme", lambda: Qt.ColorScheme.Light)
        hints.colorSchemeChanged.emit(Qt.ColorScheme.Light)
        assert sky.isVisible() != follow
        if not follow:
            w.glass_switch.click()
        assert not sky.armed and not sky.timer.isActive()
        chord(w)
        assert not sky.isVisible()
        up(w)


def test_other_window_and_lost_focus_do_not_complete_a_chord(tmp_path):
    with _open(tmp_path / "focus.ini") as w:
        w.theme_combo.setCurrentIndex(w.theme_combo.findData("dark"))
        w.glass_switch.click()
        sky = w.workspace.widget().sky
        other = QDialog(w)
        chord(other)
        up(other)
        assert not sky.keys and not sky.timer.isActive()
        QTest.keyPress(w, Qt.Key_D, Qt.ControlModifier)
        QApplication.sendEvent(w, QEvent(QEvent.WindowDeactivate))
        QTest.keyPress(w, Qt.Key_Y, Qt.ControlModifier)
        assert not sky.timer.isActive()
        up(w)
        chord(w)
        up(w)
        assert sky.timer.isActive()
        QTest.keyClick(w, Qt.Key_Escape)
        assert not sky.timer.isActive()
        chord(w)
        up(w)
        w.hide()
        assert not sky.timer.isActive() and not sky.keys
        other.deleteLater()
