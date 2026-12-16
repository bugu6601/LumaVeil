"""Exercise the real Qt dialogs and worker threads using only synthetic tasks."""
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QProgressBar, QProgressDialog, QPushButton, QWidget

from linguaglass import maintenance
from linguaglass.devices import Inventory
from linguaglass.health_ui import HealthDialog


@pytest.fixture
def drive_modal(qt_application, monkeypatch):
    """Stop a broken modal flow instead of hanging the entire test suite."""
    previous = qt_application.quitOnLastWindowClosed()
    qt_application.setQuitOnLastWindowClosed(False)
    monkeypatch.setattr(maintenance, "_ready", lambda: None)
    timer = QTimer()
    guard = QTimer()
    guard.setSingleShot(True)
    expired = []

    def timeout():
        expired.append(True)
        dialog = qt_application.activeModalWidget()
        if dialog is not None:
            dialog.reject()

    def drive(callback):
        timer.timeout.connect(lambda: callback(qt_application.activeModalWidget()))
        timer.start(10)

    guard.timeout.connect(timeout)
    guard.start(5000)
    try:
        yield drive
    finally:
        timer.stop()
        guard.stop()
        qt_application.setQuitOnLastWindowClosed(previous)
    assert not expired, "The modal dialog did not finish in time"


def fake_checks(monkeypatch, *results):
    calls = []
    inventory = Inventory()

    def inspect(progress, cancelled, *, fast):
        progress("正在检测 CPU…", 47)
        status = results[len(calls)]
        calls.append(fast)
        check = {"name": "CPU", "status": status, "message": "合成样本"}
        return {"passed": status != "error", "checks": [check]}, inventory

    monkeypatch.setattr(maintenance, "inspect_machine", inspect)
    return calls, inventory


def test_clean_startup_automatically_accepts(monkeypatch, drive_modal):
    calls, inventory = fake_checks(monkeypatch, "ok")
    report, devices = maintenance.show_health()
    assert report["passed"] and devices is inventory
    assert calls == [True]


def test_startup_retry_runs_full_check_then_waits_for_confirmation(monkeypatch, drive_modal):
    calls, inventory = fake_checks(monkeypatch, "error", "warning")
    clicks = []

    def step(dialog):
        if not isinstance(dialog, HealthDialog) or not dialog.details.isVisible():
            return
        action = dialog.retry_button if dialog.retry_button.isVisible() else dialog.continue_button
        clicks.append((dialog.summary.text(), action.text()))
        action.click()

    drive_modal(step)
    report, devices = maintenance.show_health()
    assert clicks == [("1 项失败", "重试"), ("1 项提醒", "继续")]
    assert calls == [True, False]
    assert report["passed"] and devices is inventory


def test_settings_recheck_uses_main_window_and_updates_summary(monkeypatch, drive_modal, tmp_path):
    from linguaglass.app import MainWindow

    calls, _ = fake_checks(monkeypatch, "ok")
    clicks = []

    def confirm(dialog):
        if isinstance(dialog, HealthDialog) and dialog.continue_button.isVisible():
            clicks.append(dialog.continue_button.text())
            dialog.continue_button.click()

    drive_modal(confirm)
    prefs = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    w = MainWindow(inventory=Inventory(), auto_tune=False, settings=prefs, register_hotkeys=False)
    try:
        w.navigation.button(2).click()
        w.health_button.click()
        assert clicks == ["关闭"] and calls == [False]
        assert "自检通过" in w.health_summary.text() and "1 项" in w.health_summary.text()
    finally:
        w.close()


def wait_for_interruption(cancelled, events):
    deadline = monotonic() + 3
    while monotonic() < deadline and not cancelled():
        sleep(.005)
    events.append("interrupted" if cancelled() else "timeout")
    raise InterruptedError


def test_cancel_startup_interrupts_and_joins_worker(monkeypatch, drive_modal):
    events = []

    def inspect(progress, cancelled, *, fast):
        progress("正在检测 CPU…", 47)
        wait_for_interruption(cancelled, events)

    def cancel(dialog):
        if isinstance(dialog, HealthDialog) and dialog.progress.value() == 47:
            events.append("cancel")
            dialog.cancel_button.click()

    monkeypatch.setattr(maintenance, "inspect_machine", inspect)
    drive_modal(cancel)
    assert maintenance.show_health() is None
    assert events == ["cancel", "interrupted"]


@pytest.fixture
def transfer(tmp_path, monkeypatch, drive_modal):
    root = tmp_path / "program"
    root.mkdir()
    target = tmp_path / "译幕 测试.zip"
    save = Mock(return_value=(str(target), "ZIP"))
    messages = SimpleNamespace(information=Mock(), warning=Mock())
    monkeypatch.setattr(maintenance, "QFileDialog", SimpleNamespace(getSaveFileName=save))
    monkeypatch.setattr(maintenance, "QMessageBox", messages)
    monkeypatch.setattr(maintenance, "_packaged_root", lambda: root)
    progress = []

    def make_dialog(*args):
        dialog = QProgressDialog(*args)
        bar = dialog.findChild(QProgressBar)
        bar.valueChanged.connect(lambda value: progress.append((value, dialog.labelText())))
        return dialog

    monkeypatch.setattr(maintenance, "QProgressDialog", make_dialog)
    window = QWidget()
    try:
        yield SimpleNamespace(window=window, target=target, root=root, messages=messages,
                              save=save, progress=progress)
    finally:
        window.close()
        window.deleteLater()


def test_fast_transfer_finishes_real_progress_dialog(monkeypatch, transfer):
    paths = []

    def create(root, target, progress, cancelled):
        paths.append((root, target))
        progress(10)
        with ZipFile(target, "x") as archive:
            archive.writestr("demo.txt", "test")
        progress(60)
        progress(100)

    monkeypatch.setattr(maintenance, "create_transfer", create)
    maintenance.export_transfer(transfer.window)
    assert transfer.save.call_args.args[2].endswith("译幕-AB-多语词库完整版-Windows-x64.zip")
    assert paths == [(transfer.root, transfer.target)]
    with ZipFile(transfer.target) as archive:
        assert archive.read("demo.txt") == b"test"
    assert [value for value, _ in transfer.progress] == [10, 60, 100]
    assert "校验压缩包" in transfer.progress[1][1]
    transfer.messages.warning.assert_not_called()
    transfer.messages.information.assert_called_once()
    assert str(transfer.target) in transfer.messages.information.call_args.args[2]


@pytest.mark.parametrize("missing, variant", [
    (maintenance.SLIM_REMOVALS, "英译中精简版"),
    ({"multi", "ko", "eslav"}, "自选语言版"),
    ({"lex_en"}, "自选语言版"),
    (maintenance.SLIM_REMOVALS - {"lex_de"} | {"lex_en"}, "自选语言版"),
])
def test_custom_transfer_default_name_depends_on_exact_selection(transfer, missing, variant):
    transfer.window.missing_resources = missing
    transfer.save.return_value = ("", "")
    maintenance.export_transfer(transfer.window)
    assert transfer.save.call_args.args[2].endswith(f"译幕-AB-{variant}-Windows-x64.zip")


def test_transfer_cancel_button_interrupts_worker_quietly(monkeypatch, transfer, drive_modal):
    events = []

    def create(root, target, progress, cancelled):
        progress(17)
        wait_for_interruption(cancelled, events)

    def cancel(dialog):
        if isinstance(dialog, QProgressDialog) and dialog.value() == 17:
            button = dialog.findChild(QPushButton)
            events.append(button.text())
            button.click()

    monkeypatch.setattr(maintenance, "create_transfer", create)
    drive_modal(cancel)
    maintenance.export_transfer(transfer.window)
    assert events == ["取消", "interrupted"]
    assert not transfer.target.exists()
    transfer.messages.information.assert_not_called()
    transfer.messages.warning.assert_not_called()


@pytest.mark.parametrize("error,reason", [
    (OSError("磁盘空间不足"), "磁盘空间不足"),
    (KeyError("sensitive-path"), "KeyError"),
])
def test_transfer_failure_displays_actionable_message(monkeypatch, transfer, error, reason):
    def fail(root, target, progress, cancelled):
        progress(20)
        raise error

    monkeypatch.setattr(maintenance, "create_transfer", fail)
    maintenance.export_transfer(transfer.window)
    assert not transfer.target.exists()
    transfer.messages.information.assert_not_called()
    transfer.messages.warning.assert_called_once()
    detail = transfer.messages.warning.call_args.args[2]
    assert reason in detail and "sensitive-path" not in detail


@pytest.mark.parametrize("filename", ["", "bad.txt"])
def test_cancel_save_or_wrong_extension_does_not_start_transfer(monkeypatch, transfer, filename):
    transfer.save.return_value = (str(transfer.target.with_name(filename)) if filename else "", "")
    create = Mock()
    monkeypatch.setattr(maintenance, "create_transfer", create)
    maintenance.export_transfer(transfer.window)
    create.assert_not_called()
    transfer.messages.information.assert_not_called()
    assert transfer.messages.warning.called == bool(filename)
