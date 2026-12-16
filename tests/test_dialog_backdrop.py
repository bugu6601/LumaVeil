"""Top-level dialog repaint and lifetime on a virtual display, with synthetic art."""
import numpy as np
import pytest
from PySide6.QtCore import QCoreApplication, QEvent, SIGNAL, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QLineEdit, QSpinBox, QVBoxLayout

from linguaglass.glass_controls import GlassCombo, GlassDialog
from linguaglass.glossary import Term, TermEditor
from linguaglass.group_editor import GroupEditor
from test_glass import _open, _render, _settle


class _Dialog(GlassDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.setAttribute(Qt.WA_DontShowOnScreen)
        self.setObjectName("termEditor")
        self.paints = 0
        self.field = QLineEdit("Text stays sharp")
        self.choice = GlassCombo()
        self.choice.addItems(["English", "French"])
        self.spin = QSpinBox()
        self.spin.setValue(12)
        box = QVBoxLayout(self)
        for control in self.field, self.choice, self.spin:
            box.addWidget(control)
        self.resize(310, 220)

    def paintEvent(self, event):
        self.paints += 1
        super().paintEvent(event)


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_dialog_refreshes_while_visible_and_unsubscribes_on_hide_and_destruction(tmp_path, theme):
    with _open(tmp_path / "prefs.ini") as w:
        w.theme_combo.setCurrentIndex(w.theme_combo.findData(theme))
        w.glass_switch.click()
        root = w.workspace.widget()
        signal = SIGNAL("backgroundChanged()")
        original = root.receivers(signal)
        d = _Dialog(w)
        d.show()
        _settle()
        assert root.receivers(signal) == original + 1
        before = _render(d)
        cache = d.field._bevel
        assert cache and d.choice._bevel and d.spin._bevel
        art = QImage(128, 96, QImage.Format_ARGB32_Premultiplied)
        art.fill(QColor("magenta"))
        old = d.paints
        root.set_live_frame(art)
        _settle()
        # Rendering by hand cannot satisfy this assertion.
        assert d.paints > old
        assert np.any(_render(d) != before, axis=2).mean() > .35
        assert d.field._bevel is cache
        assert (d.field.text(), d.choice.currentText(), d.spin.value()) == (
            "Text stays sharp", "English", 12)
        d.hide()
        _settle()
        assert root.receivers(signal) == original
        old = d.paints
        root.set_live_frame(None)
        _settle()
        assert d.paints == old
        d.show()
        _settle()
        assert root.receivers(signal) == original + 1
        d.close()
        _settle()
        assert root.receivers(signal) == original
        d.show()
        _settle()
        d.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert root.receivers(signal) == original
        root.refresh_background()
        _settle()


def test_dialog_does_not_redraw_on_plain_background_signal(tmp_path):
    with _open(tmp_path / "plain.ini") as w:
        d = _Dialog(w)
        d.show()
        _settle()
        before = _render(d)
        old = d.paints
        w.workspace.widget().refresh_background()
        _settle()
        assert d.paints == old
        assert np.array_equal(before, _render(d))
        assert d._bevel is None and d.choice._bevel is None
        d.close()


@pytest.mark.parametrize("editor", [GroupEditor, TermEditor])
def test_live_plate_reaches_both_rims_when_dialog_exceeds_workspace(tmp_path, editor):
    with _open(tmp_path / "small.ini") as w:
        w.theme_combo.setCurrentIndex(w.theme_combo.findData("dark"))
        w.glass_switch.click()
        w.resize(360, 320)
        _settle()
        root = w.workspace.widget()
        if editor is GroupEditor:
            d = GroupEditor(w, "manual", (2, 4), capacity=8, suggested=6)
        else:
            term = Term(("en", "zh"), "Tomb Raider", "古墓丽影")
            d = TermEditor(w.glossary_page, term, correction=True, existing=None)
        d.setAttribute(Qt.WA_DontShowOnScreen)
        d.open()
        _settle()
        try:
            assert d.width() > root.width()
            def shot(color):
                art = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
                art.fill(QColor(color))
                root.set_live_frame(art)
                _settle()
                return _render(d).astype(np.int16)

            delta = np.abs(shot("red") - shot("cyan")).max(axis=2)
            # Check inside the glass AND on the refractive strips.
            for left, right in ((20, 30), (3, 8)):
                assert (delta[:, left:right] > 8).mean() > .45
                assert (delta[:, -right:-left] > 8).mean() > .45
        finally:
            d.close()
            d.deleteLater()
