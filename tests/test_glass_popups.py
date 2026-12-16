"""Exercise real Qt dialogs and popup windows on the virtual display only."""
import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from linguaglass.glossary import Term, TermEditor
from linguaglass.group_editor import GroupEditor
from linguaglass.types import CaptureRegion
from linguaglass.windows import RegionEditor
from test_glass import _open, _render, _settle


@pytest.fixture(params=["light", "dark"])
def window(tmp_path, request):
    with _open(tmp_path / "popups.ini") as w:
        w.theme_combo.setCurrentIndex(w.theme_combo.findData(request.param))
        _settle()
        assert w.dark_theme == (request.param == "dark") and not w.glass_enabled
        yield w


def _check_finish(plain, glass, restored, *, dark):
    # The original theme uses near-neutral surfaces. Require a visible tint
    # over a substantial area, not just a changed button or focus outline.
    def tint(image):
        return (np.ptp(image[..., :3], axis=2) >= 8).mean()

    assert tint(glass) > tint(plain) + .25
    assert abs(tint(restored) - tint(plain)) < .03
    for image in (plain, glass, restored):
        assert (np.median(image[..., :3]) < 128) == dark
    assert abs(restored[..., :3].mean() - plain[..., :3].mean()) < 3


def _editor_image(w, editor):
    if editor is RegionEditor:
        dialog = RegionEditor(w, (0, 0, 1920, 1080), CaptureRegion(20, 30, 960, 540), True)
    elif editor is GroupEditor:
        dialog = GroupEditor(w, "manual", (2, 4), capacity=8, suggested=6)
    else:
        term = Term(("en", "zh"), "Tomb Raider", "古墓丽影")
        dialog = TermEditor(w.glossary_page, term, correction=True, existing=None)
    try:
        dialog.setAttribute(Qt.WA_DontShowOnScreen)
        dialog.open()
        _settle()
        assert dialog.isVisible() and dialog.save_button.isEnabled()
        if editor is RegionEditor:
            assert dialog.values() == (20, 30, 960, 540) and dialog.adaptive.isChecked()
        elif editor is GroupEditor:
            assert dialog.values() == ("manual", (2, 4))
        else:
            assert dialog.source_edit.isReadOnly()
            assert (dialog.source_edit.text(), dialog.target_edit.text()) == (term.source, term.target)
            assert (dialog.lang_from.currentData(), dialog.lang_to.currentData()) == term.pair
        image = _render(dialog)
        # Sample the dialog background, away from text fields and the map.
        return np.concatenate((image[16:-16, 4:12], image[16:-16, -12:-4]), axis=1)
    finally:
        dialog.reject()
        dialog.deleteLater()
        _settle()


@pytest.mark.parametrize("editor", [RegionEditor, GroupEditor, TermEditor])
def test_new_editor_uses_current_glass_and_theme(window, editor):
    w = window
    plain = _editor_image(w, editor)
    w.glass_shortcut.click()
    _settle()
    glass = _editor_image(w, editor)
    w.glass_shortcut.click()
    _settle()
    restored = _editor_image(w, editor)
    _check_finish(plain, glass, restored, dark=w.dark_theme)


def test_hardware_popup_reuses_current_theme_and_keeps_keyboard_navigation(window):
    w = window
    w.navigation.button(2).click()
    _settle()
    combo = w.mode_combo
    assert combo.isVisible() and combo.currentText() == "自动择优"

    def choices():
        return [(combo.itemData(i), combo.itemText(i), combo.model().index(i, 0).flags())
                for i in range(combo.count())]

    original = choices()
    assert [key for key, _, _ in original] == ["auto", "custom", "cpu", "gpu"]
    images = []
    try:
        for enabled in (False, True, False):
            if enabled != w.glass_enabled:
                w.glass_shortcut.click()
                _settle()
            assert w.glass_enabled == enabled
            combo.showPopup()
            _settle()
            view = combo.view()
            assert view.isVisible() and view.window() is not w
            assert choices() == original and combo.currentData() == "auto"
            # A reopened popup can retain the last highlighted row after Esc.
            QTest.keyClick(view, Qt.Key_Home)
            images.append(_render(view.window()))
            if enabled:
                # The native menu delegate can paint a black selected row
                # even when the other rows have the correct glass colors.
                area = view.visualRect(view.currentIndex())
                highlight = _render(view.viewport())[area.center().y(), area.center().x(), :3]
                assert np.ptp(highlight) > 12 and max(highlight) > 70
            QTest.keyClick(view, Qt.Key_Down)
            assert view.currentIndex().row() == combo.findData("custom")
            QTest.keyClick(view, Qt.Key_Escape)
            _settle()
            assert not view.isVisible() and combo.currentData() == "auto"
        _check_finish(*images, dark=w.dark_theme)

        w.glass_shortcut.click()
        _settle()
        combo.showPopup()
        _settle()
        QTest.keyClick(combo.view(), Qt.Key_Home)
        QTest.keyClick(combo.view(), Qt.Key_Down)
        QTest.keyClick(combo.view(), Qt.Key_Return)
        _settle()
        assert not combo.view().isVisible()
        assert combo.currentData() == "custom" and choices() == original
    finally:
        combo.hidePopup()
