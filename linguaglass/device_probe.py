"""Keep driver startup, timeouts and native driver errors outside the GUI process."""
import json
from pathlib import Path
import sys

from PySide6.QtCore import QObject, QProcess, QTemporaryDir, QTimer, Signal

from .devices import Inventory, inventory_from


class DeviceProbe(QObject):
    ready = Signal(object)

    def __init__(self, parent):
        super().__init__(parent)
        self.process = QProcess(self)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._error)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._timeout)
        self.folder = None

    def start(self):
        if self.folder is not None:
            return
        self.folder = QTemporaryDir()
        if not self.folder.isValid():
            self._finish(Inventory(warnings=("无法创建临时检测目录",)))
            return
        args = ["--probe-devices", self.folder.filePath("adapters.json")]
        if not getattr(sys, "frozen", False):
            args.insert(0, str(Path(__file__).resolve().parents[1] / "main.py"))
        self.timer.start(20000)
        self.process.start(sys.executable, args)

    def _finished(self, code, status):
        if self.folder is None:
            return
        try:
            if code or status != QProcess.NormalExit:
                raise RuntimeError("显卡驱动检测未完成")
            path = Path(self.folder.filePath("adapters.json"))
            inventory = inventory_from(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, TypeError, KeyError, OSError, RuntimeError) as exc:
            inventory = Inventory(warnings=(str(exc),))
        self._finish(inventory)

    def _error(self, error):
        if error == QProcess.FailedToStart:
            self._finish(Inventory(warnings=("无法启动显卡检测",)))

    def _finish(self, inventory):
        self.timer.stop()
        self.folder = None
        self.ready.emit(inventory)

    def _timeout(self):
        self.close()
        self.ready.emit(Inventory(warnings=("设备检测超时",)))

    def close(self):
        self.timer.stop()
        self.folder = None
        if self.process.state() != QProcess.NotRunning:
            self.process.kill()
            self.process.waitForFinished(1000)
