"""Exercise grouping controls with synthetic CPU capacities and temporary settings."""
import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest

from linguaglass.appearance import stylesheet
from linguaglass.group_editor import GroupEditor


@pytest.fixture
def editor():
    dialogs = []

    def create(mode="auto", groups=(), capacity=8, suggested=5):
        dialog = GroupEditor(None, mode, groups, capacity, suggested)
        dialogs.append(dialog)
        dialog.open()
        return dialog

    yield create
    for dialog in dialogs:
        dialog.close()
        dialog.deleteLater()


def select(combo, value):
    index = combo.findData(value)
    assert index >= 0 and combo.model().item(index).isEnabled()
    combo.setCurrentIndex(index)


def test_modes_preserve_uncommitted_manual_input(editor):
    d = editor()
    assert d.values() == ("auto", ()) and not d.manual.isVisible()
    select(d.mode_combo, "manual")
    assert "自动翻译设备使用 CPU" in d.device_note.text()
    assert d.values() == ("manual", (3, 2))
    select(d.count_combo, 3)
    assert d.values() == ("manual", (2, 2, 1))
    d.fields[1].selectAll()
    QTest.keyClicks(d.fields[1], "4")
    QTest.keyClick(d.fields[1], Qt.Key_Tab)
    assert d.values() == ("manual", (2, 4, 1))
    select(d.mode_combo, "single")
    assert d.values() == ("single", ()) and not d.count_combo.isVisible()
    assert "自动翻译设备使用 CPU" not in d.device_note.text()
    select(d.mode_combo, "manual")
    assert d.values() == ("manual", (2, 4, 1))
    d.balance_button.click()
    assert d.values() == ("manual", (3, 2, 2))
    select(d.count_combo, 4)
    assert d.values() == ("manual", (2, 2, 2, 1))
    d.save_button.click()
    assert d.result() == d.DialogCode.Accepted


def test_invalid_sum_blocks_save_and_balance_caps_to_available_threads(editor):
    d = editor("manual", (3, 1, 1), 6)
    assert d.values() == ("manual", (3, 1, 1))
    d.fields[0].setValue(6)
    d.fields[2].setValue(0)
    assert d.fields[2].value() == 1 and "8 / 6" in d.total.text()
    assert not d.save_button.isEnabled()
    d.accept()
    assert d.isVisible()
    select(d.mode_combo, "auto")
    assert d.save_button.isEnabled() and d.values() == ("auto", ())
    select(d.mode_combo, "manual")
    d.balance_button.click()
    assert d.values() == ("manual", (2, 2, 2)) and d.save_button.isEnabled()


@pytest.mark.parametrize("capacity,expected", [(1, ()), (2, (1, 1)), (3, (2, 1)), (96, (32, 32))])
def test_reduced_capacity_and_maximum_group_count(editor, capacity, expected):
    d = editor("manual", (31, 2, 40, 6), capacity, 90)
    assert d.count_combo.count() == min(capacity, 4) - 1
    assert d.values()[1] == expected
    if capacity == 1:
        assert not d.mode_combo.model().item(d.mode_combo.findData("manual")).isEnabled()
        assert d.values()[0] == "auto" and not d.manual.isVisible()


@pytest.mark.parametrize("dark", [False, True])
def test_narrow_dialog_keeps_fields_and_buttons_apart(editor, dark, qt_application):
    d = editor("manual", (2, 2, 2, 2))
    d.setStyleSheet(stylesheet(dark))
    d.resize(360, 300)
    qt_application.processEvents()
    assert d.width() <= 400 and d.height() < 480
    for field in d.fields:
        assert field.isVisible() and d.manual.rect().contains(field.geometry())
        assert field.geometry().bottom() < d.balance_button.geometry().top()
    assert d.rect().contains(d.save_button.geometry())


def test_settings_button_applies_only_after_save(monkeypatch, tmp_path):
    from linguaglass import app, cpu_runtime, ui
    from linguaglass.devices import Inventory

    for module in (ui, cpu_runtime):
        monkeypatch.setattr(module, "available_threads", lambda: 8)
    settings = QSettings(str(tmp_path / "groups.ini"), QSettings.IniFormat)
    window = app.MainWindow(inventory=Inventory(), settings=settings, register_hotkeys=False)
    try:
        window.pages.setCurrentIndex(2)
        window.group_button.click()
        d = window.group_editor
        assert d.values() == ("auto", ())
        select(d.mode_combo, "manual")
        d.reject()
        assert window.group_plan.mode == "auto" and window.group_editor is None
        window.group_button.click()
        d = window.group_editor
        select(d.mode_combo, "manual")
        select(d.count_combo, 3)
        for field, n in zip(d.fields, (3, 2, 1)):
            field.setValue(n)
        d.save_button.click()
        assert window.group_plan.groups == (3, 2, 1)
        assert window.thread_combo.currentData() == 6 and not window.thread_combo.isEnabled()
        window.group_button.click()
        d = window.group_editor
        assert d.values() == ("manual", (3, 2, 1))
        select(d.mode_combo, "single")
        d.save_button.click()
        assert window.group_plan.mode == "single" and window.thread_combo.isEnabled()
    finally:
        window.close()
