"""Responsive, local self-test and portable export. UI owns no native model."""
from __future__ import annotations

import os
from pathlib import Path
import sys

from PySide6.QtCore import QStandardPaths, Qt, QThread, Signal
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox, QProgressDialog

from .health_ui import HealthDialog
from .packs import SLIM_REMOVALS
from .preflight import inspect_machine, release_root
from .transfer import create_transfer


def _ready():
    """Let the small Windows bootstrap know that Qt can now report errors."""
    key = os.environ.pop("YIMU_READY_EVENT", "")
    if not key.startswith("Local\\YimuReady") or sys.platform != "win32":
        return
    import ctypes
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenEventW.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.OpenEventW(2, False, ctypes.c_wchar_p(key)))
    if handle:
        try:
            kernel.SetEvent(handle)
        finally:
            kernel.CloseHandle(handle)


def summarize(report):
    checks = report["checks"]
    errors = sum(row["status"] == "error" for row in checks)
    warnings = sum(row["status"] == "warning" for row in checks)
    if not report["passed"]:
        return f"自检未通过 · {errors} 项异常。请重新自检查看处理建议。"
    if warnings:
        return f"自检通过 · {warnings} 项提醒。点击「设备自检」可重新检查。"
    return f"自检通过 · {len(checks)} 项检查已完成。"


class HealthTask(QThread):
    progress = Signal(str, int)

    def __init__(self, fast=False):
        super().__init__()
        self.fast = fast
        self.result = None

    def run(self):
        self.result = None
        try:
            self.result = inspect_machine(self.progress.emit, self.isInterruptionRequested, fast=self.fast)
        except InterruptedError:
            pass


def _confirm_desktop(report, screens):
    """Confirm against the exact GUI session that will own the overlay."""
    from .screen_map import display_status

    rows = report["checks"]
    for row in rows:
        if row["name"] != "显示器与物理坐标":
            continue
        was_missing = row["status"] == "error"
        status, message = display_status(screens)
        if was_missing and status != "error":
            message = "桌面已就绪，主窗口复检通过。\n" + message
        row.update(status=status, message=message)
        # Only a failed screen check can be cleared. Keep all runtime errors.
        if status == "error":
            report["passed"] = False
        elif was_missing:
            report["passed"] = all(r["status"] in ("ok", "warning") for r in rows)
        break


def show_health(parent=None, *, unattended=False):
    """Run before registering global hotkeys or granting access to capture."""
    startup = parent is None
    dialog = HealthDialog(parent, startup=startup)
    if unattended:
        dialog.setAttribute(Qt.WA_DontShowOnScreen)
    job = HealthTask(fast=startup and not unattended)
    job.progress.connect(dialog.set_progress)
    closed = False

    def retry():
        if not job.isRunning():
            job.fast = False
            job.start()

    def present():
        if closed or job.result is None:
            return
        report, inventory = job.result
        if QApplication.platformName() == "windows":
            _confirm_desktop(report, QApplication.screens())
        dialog.show_report(report)
        if parent is not None:
            parent.health_summary.setText(summarize(report))
            # A completed, failed manual check must supersede a previous pass.
            # Merely cancelling the dialog leaves the last result unchanged.
            if not report["passed"] and getattr(parent, "startup_cache", None) is not None:
                parent.startup_cache.invalidate()
        if unattended:
            dialog.accept() if report["passed"] else dialog.reject()
        elif startup and report["passed"] and not any(c["status"] == "warning" for c in report["checks"]):
            dialog.accept()

    job.finished.connect(present, Qt.QueuedConnection)
    dialog.retry_requested.connect(retry)
    if startup:
        _ready()
    else:
        parent.cancel_calibration()
    job.start()
    try:
        accepted = dialog.exec() == QDialog.Accepted
    finally:
        closed = True
        job.requestInterruption()
        job.wait()
        dialog.deleteLater()
    if accepted:
        return job.result
    return None


def _packaged_root():
    root = release_root()
    if root is None:
        from scripts.restore_release import current_release
        root = current_release(Path(__file__).resolve().parents[1])
    return root


def transfer_command(output):
    target = Path(output).resolve()
    if target.exists():
        if sys.stderr:
            print("目标已存在，请指定新的 ZIP 文件名。", file=sys.stderr)
        return 2
    try:
        create_transfer(_packaged_root(), target)
    except (OSError, ValueError, RuntimeError) as exc:
        if sys.stderr:
            print(str(exc), file=sys.stderr)
        return 1
    return 0


class TransferTask(QThread):
    progress = Signal(int)

    def __init__(self, target):
        super().__init__()
        self.target = target
        self.error = ""
        self.success = False

    def run(self):
        try:
            create_transfer(_packaged_root(), self.target, self.progress.emit, self.isInterruptionRequested)
            self.success = True
        except InterruptedError:
            pass
        except (OSError, ValueError, RuntimeError) as exc:
            self.error = str(exc)
        except Exception as exc:
            self.error = f"制作搬运包未完成（{type(exc).__name__}），请检查文件完整性和可用空间。"


def export_transfer(window):
    location = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
    filename = "译幕-AB-多语词库完整版-Windows-x64.zip"
    missing = frozenset(getattr(window, "missing_resources", ()))
    if missing:
        filename = ("译幕-AB-英译中精简版-Windows-x64.zip" if missing == SLIM_REMOVALS
                    else "译幕-AB-自选语言版-Windows-x64.zip")
    name = Path(location or Path.home()) / filename
    path, _ = QFileDialog.getSaveFileName(window, "制作搬运包", str(name), "ZIP 压缩包 (*.zip)")
    if not path:
        return
    target = Path(path)
    if target.suffix.lower() != ".zip":
        QMessageBox.warning(window, "无法保存", "请选择以 .zip 结尾的文件名。")
        return
    progress = QProgressDialog("正在核对原文件并制作搬运包…", "取消", 0, 100, window)
    progress.setWindowTitle("译幕 · 制作搬运包")
    progress.setModal(True)
    progress.setMinimumDuration(0)
    progress.setMinimumWidth(390)
    progress.setAutoReset(False)
    progress.setAutoClose(False)
    task = TransferTask(target)

    def update(value):
        if not progress.wasCanceled():
            if value >= 50:
                progress.setLabelText("正在校验压缩包，请稍候…")
            progress.setValue(value)

    task.progress.connect(update, Qt.QueuedConnection)
    task.finished.connect(progress.accept)
    progress.canceled.connect(task.requestInterruption)
    progress.canceled.connect(progress.reject)
    task.start()
    try:
        progress.exec()
    finally:
        task.requestInterruption()
        task.wait()
        progress.deleteLater()
    if task.success:
        QMessageBox.information(window, "搬运包已校验", f"已保存到\n{target}\n\n"
                                "将 ZIP 复制到新电脑，全部解压后双击「启动译幕.exe」。")
    elif task.error:
        QMessageBox.warning(window, "无法制作搬运包", task.error)

