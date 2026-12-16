"""Synthetic displays, isolated preferences and no desktop capture."""
from dataclasses import asdict, replace
import json
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QRectF, QSettings, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest

from linguaglass.app import MainWindow
from linguaglass.devices import Device, Inventory
from linguaglass.displays import RegionPreset
from linguaglass.scenes import SceneDialog
from linguaglass.types import CaptureRegion


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setattr(MainWindow, "physical_rect", lambda self: (-1920, -150, 1920, 1080))
    settings = QSettings(str(tmp_path / "ui.ini"), QSettings.IniFormat)
    w = MainWindow(inventory=Inventory(), auto_tune=False, settings=settings, register_hotkeys=False)
    monkeypatch.setattr(w.pipeline, "start", Mock())
    yield w
    w.close()


def _save(d, name):
    d.name_edit.setText(name)
    d.save_button.click()


def _custom(window):
    w = window
    w._set_languages("ja", "zh")
    w._full_screen = False
    w.region = CaptureRegion(-1440, 390, 960, 540)
    w.placement_combo.setCurrentIndex(w.placement_combo.findData("beside"))
    w.match_font_switch.setChecked(False)
    w.font_slider.setValue(24)
    w.interval_combo.setCurrentIndex(w.interval_combo.findData(25))
    d = SceneDialog(w)
    _save(d, "游戏字幕")
    assert d.scene.name == "游戏字幕"
    d.reject()
    w._set_languages("en", "zh")
    w.choose_full_screen()
    w.placement_combo.setCurrentIndex(w.placement_combo.findData("replace"))
    w.match_font_switch.setChecked(True)
    w.font_slider.setValue(16)
    w.interval_combo.setCurrentIndex(w.interval_combo.findData(0))


def test_preview_and_cancel_do_not_change_running_session(window, qt_application):
    w = window
    w._set_languages("fr", "de")
    original = w.region
    w.running = True
    w.open_scenes()
    d = w.scene_dialog
    d.scene_combo.setCurrentIndex(1)
    assert d.map.testAttribute(Qt.WA_TransparentForMouseEvents)
    assert d.map.selection == QRectF(0, 756, 1920, 324)
    assert "1920 × 324" in d.range_label.text()
    assert "法语 → 德语" in d.summary.text()
    assert d.region.top + d.region.height == 930
    QTest.keyClick(d, Qt.Key_Escape)
    assert w.scene_dialog is None
    assert w.running and w.region == original and w.language_pair == ("fr", "de")
    assert not w.settings.contains(w._display.region_key)
    w.pipeline.start.assert_not_called()


def test_bottom_and_full_keep_paused_and_persist_only_this_display(window):
    w = window
    w.settings.setValue("regions/elsewhere", "unchanged")
    d = SceneDialog(w)
    d.scene_combo.setCurrentIndex(1)
    d.apply_button.click()
    assert not w.running and not w._full_screen
    assert w.region == CaptureRegion(-1920, 606, 1920, 324)
    assert w._preset == RegionPreset(**json.loads(w.settings.value(w._display.region_key)))
    w.restore_screen_region()
    assert w.region == CaptureRegion(-1920, 606, 1920, 324)
    d = SceneDialog(w)
    d.apply_button.click()
    assert w._full_screen and w._preset is None
    assert w.region == CaptureRegion(*w._display.physical)
    assert not w.settings.contains(w._display.region_key)
    assert w.settings.value("regions/elsewhere") == "unchanged"
    w.pipeline.start.assert_not_called()


def test_saved_selection_reprojects_and_switches_language_once(window, monkeypatch):
    w = window
    _custom(w)
    monkeypatch.setattr(w, "physical_rect", lambda: (100, -1921, 1080, 1921))
    w.restore_screen_region()
    w.running = w.overlay_hidden = True
    d = SceneDialog(w)
    d.scene_combo.setCurrentText("游戏字幕")
    assert d.region == CaptureRegion(370, -961, 540, 961)
    assert d.region.top + d.region.height == 0
    w.overlay.frame = w.preview.image = w.pip.image = QImage(2, 2, QImage.Format_RGB32)
    w.pip.lines = ["旧译文"]
    w.last_texts = ("old",)
    d.apply_button.click()
    assert w.running and w.overlay_hidden and w.region == d.region
    assert w.language_pair == ("ja", "zh")
    assert w.source_combo.currentData() == "ja" and w.target_combo.currentData() == "zh"
    assert w.overlay.placement == "beside" and w.settings.value("placement") == "beside"
    assert w.font_slider.isEnabled() and not w.overlay.match_font
    assert w.overlay.font_size == w.pip.font_size == 24
    assert w.interval_combo.currentData() == w.settings.value("interval_ms", type=int) == 25
    assert w.overlay.region == w.logical_region()
    assert not w.pip.lines and not w.overlay.lines and not w.last_texts
    assert w.overlay.frame.isNull() and w.preview.image.isNull() and w.pip.image.isNull()
    w.pipeline.start.assert_called_once()
    call = w.pipeline.start.call_args
    assert call.args == (d.region,)
    assert (call.kwargs["source"], call.kwargs["target"], call.kwargs["interval_ms"]) == ("ja", "zh", 25)


@pytest.mark.parametrize("reason", ["removed", "moved", "disconnected", "gpu"])
def test_recheck_before_apply_rejects_stale_preview_without_any_change(window, monkeypatch, reason):
    w = window
    _custom(w)
    w.running = True
    initial = w.region
    d = SceneDialog(w)
    d.scene_combo.setCurrentText("游戏字幕")
    assert d.apply_button.isEnabled()
    if reason == "removed":
        w.missing_resources = frozenset({"multi"})
    elif reason == "moved":
        monkeypatch.setattr(w, "_read_display", lambda: replace(w._display, physical=(0, 0, 1920, 1080)))
    elif reason == "disconnected":
        monkeypatch.setattr(w, "_read_display", lambda: None)
    else:
        monkeypatch.setattr(w, "_mode", lambda: "gpu")
        w.inventory = Inventory((Device("dml"),), (Device("dml"),))
    d.apply_button.click()
    assert not d.apply_button.isEnabled() and d.message.text()
    assert w.region == initial and w._full_screen and w.running
    assert w.language_pair == ("en", "zh") and w.interval_combo.currentData() == 0
    assert not w.settings.contains(w._display.region_key)
    w.pipeline.start.assert_not_called()


def test_short_window_keyboard_save_duplicate_and_delete_confirmation(window, qt_application):
    w = window
    d = SceneDialog(w)
    d.resize(315, 270)
    d.open()
    qt_application.processEvents()
    assert d.scroll.verticalScrollBar().maximum() > 0
    assert d.scroll.horizontalScrollBar().maximum() == 0
    assert d.apply_button.isVisible() and not d.delete_button.isEnabled()
    d.name_edit.setFocus()
    d.name_edit.setText("RPG")
    QTest.keyClick(d.name_edit, Qt.Key_Return)
    assert d.scene.name == "RPG" and d.isVisible()
    raw = w.settings.value("ui/scenes")
    for name in (" rPg ", "ＲＰＧ", "底部字幕", " "):
        _save(d, name)
        assert w.settings.value("ui/scenes") == raw
    d.delete_button.click()
    assert d.confirm_row.isVisible() and not d.apply_button.isEnabled()
    QTest.keyClick(d, Qt.Key_Escape)
    assert d.confirm_row.isHidden() and len(d.personal) == 1
    d.delete_button.click()
    d.confirm_button.click()
    assert not d.personal and not json.loads(w.settings.value("ui/scenes"))["scenes"]
    assert not d.delete_button.isEnabled()
    d.reject()
    w.pipeline.start.assert_not_called()


def test_corrupt_selection_cannot_be_applied_or_silently_overwritten(window):
    w = window
    d = SceneDialog(w)
    row = asdict(replace(d.scene, name="损坏"))
    del row["preset"]
    bad = json.dumps({"version": 1, "scenes": [row]})
    w.settings.setValue("ui/scenes", bad)
    _save(d, "不能覆盖另一个窗口的改动")
    assert w.settings.value("ui/scenes") == bad
    d.reject()
    fresh = SceneDialog(w)
    assert not fresh.personal and not fresh.save_button.isEnabled()
    assert "读取失败" in fresh.message.text()
    assert w.settings.value("ui/scenes") == bad
    assert fresh.apply_button.isEnabled()
