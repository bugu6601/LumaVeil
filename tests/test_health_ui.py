"""Use only synthetic reports, an isolated settings file and a mock clipboard."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QSettings, Qt
from PySide6.QtTest import QTest

from linguaglass import health_ui
from linguaglass.appearance import stylesheet


OK = {"name": "CPU 文字识别", "status": "ok", "message": "已正确识别两行英文。"}
WARNING = {"name": "可用内存", "status": "warning", "message": "建议关闭占用内存较多的程序。"}
ERROR = {"name": "翻译模型", "status": "error", "message": "缺少 <model.bin>。请重新解压。"}


@pytest.fixture
def dialog():
    opened = []

    def create(startup=True):
        d = health_ui.HealthDialog(startup=startup)
        opened.append(d)
        d.open()
        return d

    yield create
    for d in opened:
        d.close()
        d.deleteLater()


def test_checking_can_cancel_but_cannot_proceed(dialog):
    d = dialog()
    assert d.isModal()
    assert d.progress.isVisible() and not d.copy_button.isVisible()
    d.set_progress("正在检测 CPU…", 45)
    assert d.progress.value() == 45 and d.summary.text() == "45%"
    assert d.stage.text() == "正在检测 CPU…"
    assert not d.continue_button.isVisible() and not d.retry_button.isVisible()
    d.accept()
    assert d.isVisible()
    d.cancel_button.click()
    assert not d.isVisible() and d.result() == d.DialogCode.Rejected


def test_failure_copy_and_retry_with_severity_order(dialog, monkeypatch):
    d = dialog()
    d.show_report({"passed": False, "checks": [OK, WARNING, ERROR]})
    assert not d.continue_button.isVisible() and d.cancel_button.text() == "退出"
    assert d.retry_button.isVisible() and not d.progress.isVisible()
    d.accept()
    assert d.isVisible()
    clipboard = Mock()
    monkeypatch.setattr(health_ui, "QApplication", SimpleNamespace(clipboard=lambda: clipboard))
    d.copy_button.click()
    copied = clipboard.setText.call_args.args[0]
    assert "未通过" in copied and "缺少 <model.bin>。" in copied
    assert copied.index(ERROR["name"]) < copied.index(WARNING["name"]) < copied.index(OK["name"])
    assert d.copy_button.text() == "已复制"
    retried = Mock()
    d.retry_requested.connect(retried)
    d.retry_button.click()
    retried.assert_called_once_with()
    assert d.progress.isVisible() and d.progress.value() == 0 and not d.details.isVisible()
    assert d.cancel_button.text() == "取消" and not d.retry_button.isVisible()
    d.show_report({"passed": True, "checks": [OK]})
    assert "未通过" not in d.title.text() and ERROR["name"] not in d.details.toPlainText()
    assert d.copy_button.text() == "复制报告" and d.isVisible()
    d.accept()
    assert d.result() == d.DialogCode.Accepted


@pytest.mark.parametrize("proceed", [True, False])
def test_startup_warning_keeps_choice_open(dialog, proceed):
    d = dialog()
    d.show_report({"passed": True, "checks": [OK, WARNING]})
    assert d.isVisible() and "提醒" in d.summary.text()
    assert d.continue_button.isVisible() and d.continue_button.text() == "继续"
    assert d.cancel_button.isVisible() and d.cancel_button.text() == "退出"
    if proceed:
        d.continue_button.click()
        assert d.result() == d.DialogCode.Accepted
    else:
        QTest.keyClick(d, Qt.Key_Escape)
        assert not d.isVisible() and d.result() == d.DialogCode.Rejected


@pytest.mark.parametrize("report", [{"passed": True, "checks": [ERROR]}, {"passed": False, "checks": [OK]},
                                     {"passed": True, "checks": []}])
def test_inconsistent_report_cannot_authorize_startup(dialog, report):
    d = dialog()
    d.show_report(report)
    assert d.retry_button.isVisible() and not d.continue_button.isVisible()
    d.accept()
    assert d.isVisible()


@pytest.mark.parametrize("dark", [False, True])
def test_small_settings_report_scrolls_and_exit_stays_visible(dialog, dark, qt_application):
    d = dialog(startup=False)
    d.setStyleSheet(stylesheet(dark))
    long = dict(WARNING, message="a" * 300)
    d.show_report({"passed": True, "checks": [long, *([OK] * 20)]})
    d.resize(350, 300)
    qt_application.processEvents()
    assert d.details.verticalScrollBar().maximum() > 0
    assert d.details.horizontalScrollBar().maximum() == 0
    assert d.isVisible() and not d.cancel_button.isVisible()
    assert d.continue_button.text() == "关闭"
    for button in (d.continue_button, d.copy_button):
        assert d.rect().contains(button.geometry())
        assert button.geometry().top() > d.details.geometry().bottom()
    d.continue_button.click()
    assert not d.isVisible()


def test_settings_controls_are_linked_at_top_of_page(monkeypatch, tmp_path, qt_application):
    from linguaglass import app
    from linguaglass.devices import Inventory

    calls = []
    monkeypatch.setattr(app.MainWindow, "run_health_check", lambda *_: calls.append("check"))
    monkeypatch.setattr(app.MainWindow, "export_transfer", lambda *_: calls.append("export"))
    settings = QSettings(str(tmp_path / "health.ini"), QSettings.IniFormat)
    w = app.MainWindow(inventory=Inventory(), auto_tune=False, settings=settings, register_hotkeys=False)
    try:
        w.resize(780, 650)
        w.navigation.button(2).click()
        w.show()
        qt_application.processEvents()
        assert w.health_summary.isVisible()
        for button in (w.health_button, w.transfer_button):
            assert button.isVisible() and button.y() < w.scan_button.y()
            button.click()
        assert calls == ["check", "export"]
    finally:
        w.close()
