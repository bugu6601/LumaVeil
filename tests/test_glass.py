"""Material, theme and capture isolation on Qt's virtual display only."""
from contextlib import contextmanager
from unittest.mock import patch

import numpy as np
import pytest
from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QCheckBox

from linguaglass.app import MainWindow
from linguaglass.devices import Inventory
from linguaglass.displays import DisplayMixin
from linguaglass.types import Box, TranslatedLine


class _Profile(QSettings):
    """Track even redundant writes to a translation preference."""
    def __init__(self, path):
        super().__init__(str(path), QSettings.IniFormat)
        self.written = []

    def setValue(self, key, value):
        self.written.append(key)
        super().setValue(key, value)


def _settle():
    for _ in range(3):
        QApplication.processEvents()


@contextmanager
def _open(path):
    app = QApplication.instance()
    if app.platformName() != "offscreen":
        pytest.skip("This test renders exclusively on Qt's offscreen platform")
    palette, style = app.palette(), app.styleSheet()
    # Qt offscreen has no Windows device name. Give its virtual display a
    # physical rectangle to prevent the real monitor-loss recovery timer.
    with patch.object(DisplayMixin, "physical_rect", lambda self: (0, 0, 800, 800)):
        w = MainWindow(settings=_Profile(path), inventory=Inventory(),
                       auto_tune=False, register_hotkeys=False)
    try:
        w.setAttribute(Qt.WA_DontShowOnScreen)
        w.show()
        _settle()
        w.resize(1150, 780)
        _settle()
        yield w
    finally:
        w.close()
        w.settings.sync()
        app.setStyleSheet(style)
        app.setPalette(palette)


@pytest.fixture
def window(tmp_path):
    with _open(tmp_path / "material.ini") as w:
        yield w


def _render(widget):
    # QWidget.render never reads a monitor or an external window.
    image = QImage(widget.size(), QImage.Format_RGBA8888)
    image.fill(Qt.transparent)
    widget.render(image, QPoint())
    return np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4).copy()


@pytest.mark.parametrize("upgrade", [False, True], ids=["new-profile", "legacy-glass-on"])
def test_switch_defaults_off_and_both_choices_survive_restart(tmp_path, upgrade):
    profile = tmp_path / "restart.ini"
    if upgrade:
        old = _Profile(profile)
        old.setValue("ui/glass", True)
        old.setValue("ui/glass_motion", "on")
        old.sync()
    with _open(profile) as w:
        assert isinstance(w.glass_switch, QCheckBox)
        assert not w.glass_enabled and not w.glass_switch.isChecked()
        assert not w.glass_shortcut.isChecked() and w.workspace.widget().layers is None
        assert not w.settings.contains("ui/glass_opt_in")
        w.navigation.button(2).click()
        _settle()
        assert w.glass_switch.isVisible() and w.glass_switch.isEnabled()
        assert w.pages.widget(2).isAncestorOf(w.glass_switch)
        w.theme_combo.setCurrentIndex(w.theme_combo.findData("dark"))
        assert not w.glass_enabled and not w.settings.contains("ui/glass_opt_in")
        w.glass_shortcut.click()
        assert w.glass_enabled and w.settings.value("ui/glass_opt_in", type=bool)
        assert "ui/glass" not in w.settings.written
    with _open(profile) as w:
        assert w.glass_enabled and w.glass_switch.isChecked()
        assert w.glass_shortcut.isChecked() and w.workspace.widget().layers is not None
        assert w.dark_theme and w.theme_combo.currentData() == "dark"
        w.glass_switch.click()
        assert not w.glass_enabled and not w.settings.value("ui/glass_opt_in", type=bool)
        assert "ui/glass" not in w.settings.written
    with _open(profile) as w:
        assert not w.glass_enabled and not w.glass_switch.isChecked()
        assert w.dark_theme and w.theme_combo.currentData() == "dark"
        assert w.settings.contains("ui/glass_opt_in")
        assert w.settings.contains("ui/glass") == upgrade
        if upgrade:
            assert w.settings.value("ui/glass", type=bool)
            assert w.settings.value("ui/glass_motion") == "on"


def test_glass_requires_a_valid_explicit_choice(tmp_path):
    from linguaglass.appearance import saved_glass

    settings = _Profile(tmp_path / "invalid.ini")
    settings.setValue("ui/glass", True)
    assert not saved_glass(settings)
    for value in ("", "unknown", "false", "0", 2, False):
        settings.setValue("ui/glass_opt_in", value)
        assert not saved_glass(settings)
    for value in ("true", "1", True):
        settings.setValue("ui/glass_opt_in", value)
        assert saved_glass(settings)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_live_workspace_pixels_change_and_return_to_the_original_theme(window, theme):
    w = window
    w.theme_combo.setCurrentIndex(w.theme_combo.findData(theme))
    _settle()
    # The checkbox is on another page. Painting it alone cannot pass this check.
    assert w.pages.currentIndex() == 0 and not w.glass_switch.isVisible()
    plain = _render(w)
    assert w.glass_shortcut.isVisible()
    w.glass_shortcut.click()
    _settle()
    assert w.glass_switch.isChecked() and w.glass_shortcut.isChecked()
    glass = _render(w)
    assert w.glass_enabled and w.theme_combo.currentData() == theme
    assert w.dark_theme == (theme == "dark")
    changed = np.any(glass != plain, axis=2).mean()
    assert changed > .01
    w.glass_switch.click()
    _settle()
    assert not w.glass_shortcut.isChecked()
    restored = _render(w)
    # Allow incidental hover/focus differences from repolishing the controls.
    assert np.any(restored != plain, axis=2).mean() < .005


def test_glass_preserves_system_theme_tracking(window, monkeypatch):
    w = window
    assert [w.theme_combo.itemData(i) for i in range(w.theme_combo.count())] == ["light", "dark", "system"]
    assert w.theme_combo.currentData() == "system" and not w.glass_enabled
    w.theme_combo.setCurrentIndex(w.theme_combo.findData("light"))
    w.glass_switch.click()
    w.theme_combo.setCurrentIndex(w.theme_combo.findData("system"))
    hints = QApplication.instance().styleHints()
    # Emulate a system theme event without changing the user's OS preferences.
    for scheme in (Qt.ColorScheme.Dark, Qt.ColorScheme.Light):
        monkeypatch.setattr(hints, "colorScheme", lambda s=scheme: s)
        hints.colorSchemeChanged.emit(scheme)
        _settle()
        assert w.dark_theme == w.preview.dark_theme == (scheme == Qt.ColorScheme.Dark)
        assert w.glass_enabled and w.theme_combo.currentData() == "system"
        assert w.settings.value("theme") == "system"


def test_navigation_sidebar_search_and_small_workspace_with_glass(window):
    w = window
    w.navigation.button(2).click()
    w.glass_switch.click()
    w.history.append_entry("Morning", "早上好", ("en", "zh"))
    w.history.append_entry("Evening", "晚上好", ("en", "zh"))
    w.sidebar_toggle.click()
    assert w._narrow and w.sidebar.width() < 80
    for index in (3, 2, 1):
        w.navigation.button(index).click()
        _settle()
        assert w.pages.currentIndex() == index and w.navigation.button(index).isChecked()
        assert w.page_title.text() == w.navigation.button(index).accessibleName()
    w.history_search.setText("早上")
    assert w.history.textCursor().blockNumber() == 0
    w.sidebar_toggle.click()
    assert not w._narrow and w.sidebar.width() > 200
    w.navigation.button(0).click()
    for size in ((640, 550), (360, 320), (1150, 780)):
        w.resize(*size)
        _settle()
        assert w.workspace.horizontalScrollBar().maximum() == 0
        assert w.workspace.verticalScrollBar().maximum() == 0
        for control in (w.source_combo, w.target_combo, w.placement_combo, w.full_button,
                        w.screen_combo, w.theme_combo, w.select_button, w.custom_button, w.start_button):
            assert control.isVisible() and min(control.width(), control.height()) > 12
            assert w.rect().contains(control.mapTo(w, QPoint()))
            assert w.rect().contains(control.mapTo(w, control.rect().bottomRight()))
        assert w.glass_enabled and not w.running


@pytest.mark.parametrize("transparent", [True, False])
def test_switch_leaves_live_session_preferences_overlay_and_pip_untouched(window, transparent):
    w = window
    w.placement_combo.setCurrentIndex(w.placement_combo.findData("beside"))
    w.interval_combo.setCurrentIndex(w.interval_combo.findData(33))
    w.context_switch.setChecked(True)
    w.navigation.button(2).click()
    w.running = True  # Simulate an active session without starting capture.
    w.refresh_live()
    frame = QImage(560, 260, QImage.Format_RGB32)
    frame.fill(Qt.darkBlue)
    line = TranslatedLine("Tomb Raider", "古墓丽影", Box(20, 66, 180, 36))
    w.overlay.control = None  # Isolate overlay paint from foreground-panel clipping.
    w.overlay.resize(frame.size())
    w.overlay.region = Box(0, 0, frame.width(), frame.height())
    w.overlay.set_frame(frame)
    assert w.overlay.set_lines([line]) == 1
    w.pip.lines, w.pip.image = [line], frame
    w.pip.transparent, w.pip.locked = transparent, True
    w.history.append_entry(line.source, line.text, w.language_pair)
    _settle()
    overlay, pip = _render(w.overlay), _render(w.pip)
    assert 0 == overlay[:, :, 3].min() < overlay[:, :, 3].max()
    assert pip[:, :, 3].max() > 0
    if transparent:
        assert pip[:, :, 3].min() == 0
    original = (w.language_pair, w.region, w.overlay.placement, w.overlay.match_font,
                w.overlay.font_size, w.overlay_hidden, w.history.toPlainText())
    w.settings.written.clear()
    with (patch.object(w.pipeline, "start") as start, patch.object(w.pipeline, "stop") as stop,
          patch.object(w.pipeline, "set_glossary") as glossary):
        for enabled in (True, False):
            w.glass_switch.click()
            _settle()
            assert w.glass_enabled == enabled and w.running and w.quick_stop.isVisible()
            assert w.pages.currentIndex() == 2
            assert w.pip.transparent == transparent and w.pip.locked
            assert w.overlay.lines == w.pip.lines == [line]
            assert w.overlay.testAttribute(Qt.WA_TranslucentBackground)
            assert w.overlay.windowFlags() & Qt.WindowTransparentForInput
            assert np.array_equal(_render(w.overlay), overlay)
            assert np.array_equal(_render(w.pip), pip)
            assert original == (w.language_pair, w.region, w.overlay.placement, w.overlay.match_font,
                                w.overlay.font_size, w.overlay_hidden, w.history.toPlainText())
        start.assert_not_called()
        stop.assert_not_called()
        glossary.assert_not_called()
    assert set(w.settings.written) == {"ui/glass_opt_in"}

def test_glass_layers_reused_across_pages_and_released_on_disable(window):
    w = window
    w.theme_combo.setCurrentIndex(w.theme_combo.findData("light"))
    w.glass_shortcut.click()
    _settle()
    root = w.workspace.widget()
    layers = root.layers
    assert layers is not None and not root.reading
    assert w.glass_switch.accessibleName() == "晶透玻璃"
    # A full white fill in front of the backdrop would hide its color.
    # The composer's graphics effect is painted by its parent.
    pos = w.composer.mapTo(w, QPoint())
    x, y = pos.x(), pos.y()
    pixels = _render(w)[y+12:y+w.composer.height()-12, x+24:x+w.composer.width()-24, :3]
    assert (pixels.max(axis=2) - pixels.min(axis=2) > 20).mean() > .5
    for page in (1, 2, 3, 0):
        w.navigation.button(page).click()
        _settle()
        assert root.reading == (page != 0)
        assert root.layers is layers
    w.glass_switch.click()
    assert root.layers is None
