"""Optional English speech translation controls. No capture until explicit start."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from time import monotonic

from PySide6.QtCore import QProcess, QThread, QTimer, Signal
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QLabel, QMessageBox,
                               QProgressBar, QVBoxLayout, QWidget)

from .glass_motion import IconButton
from . import video_audio_pack as pack
from .video_audio_loopback import Loopback


class _Install(QThread):
    progress = Signal(int)

    def __init__(self, dest, source):
        super().__init__()
        self.dest, self.source = dest, source
        self.error = ""

    def run(self):
        from zipfile import BadZipFile
        try:
            pack.install(self.dest, self.source, self.progress.emit, self.isInterruptionRequested)
        except InterruptedError:
            self.error = "已取消安装。"
        except (BadZipFile, ValueError, KeyError):
            self.error = "语音包校验失败，请重新下载完整的英语语音包。"
        except Exception:
            self.error = ("导入失败，请检查 ZIP 和可用磁盘空间。" if self.source else
                          "下载失败，请检查网络连接和磁盘空间，或选择导入离线包。")


def _button(title, action, primary=False):
    button = IconButton(title)
    button.setObjectName("primary" if primary else "quiet")
    button.setAutoDefault(False)
    button.clicked.connect(action)
    return button


def _worker_command():
    if getattr(sys, "frozen", False):
        return sys.executable, ["--video-audio-worker"]
    return sys.executable, ["-B", "-X", "utf8", str(Path(__file__).resolve().parents[1] / "main.py"),
                            "--video-audio-worker"]


class AudioPanel(QWidget):
    text_ready = Signal(str)
    status_changed = Signal(str)
    running_changed = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._root = pack.root_directory()
        self._installer = self._proc = self._device = None
        self._closed = False
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._poll)
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(lambda: self._end("语音模型加载超时，请尝试重新开启。"))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.info = QLabel("没有字幕时，可识别默认扬声器或耳机播放的英语。"
                           "会同时听到其他程序的声音，建议先暂停其他音频。"
                           "只在本机处理，不使用麦克风，不保存录音。开启后会占用额外 CPU 和内存。")
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        buttons = QHBoxLayout()
        self.toggle = _button("开启英语语音识别", self._toggle, True)
        self.download = _button("下载英语语音包", lambda: self._install(None), True)
        self.choose = _button("导入离线包", self._choose)
        self.delete = _button("删除语音包", self._remove)
        self.cancel = _button("取消安装", self._cancel)
        for button in (self.toggle, self.download, self.choose, self.delete, self.cancel):
            buttons.addWidget(button)
        buttons.addStretch()
        layout.addLayout(buttons)
        self.meter = QProgressBar()
        self.meter.setRange(0, 100)
        layout.addWidget(self.meter)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setObjectName("muted")
        layout.addWidget(self.status)
        layout.addStretch()
        self._sync()
        self._tell("已安装英语语音包，语音识别已关闭。" if self._root.is_dir() else
                   "可选组件约 55 MB，安装后约 125 MB。点击下载会访问 PyPI 和 Vosk 模型站，也可直接导入 ZIP。")

    def _sync(self):
        busy = self._installer is not None
        present = self._root.is_dir()
        active = self.is_running()
        self.choose.setVisible(not busy and not present)
        self.download.setVisible(not busy and not present)
        self.meter.setVisible(busy)
        self.cancel.setVisible(busy)
        self.toggle.setVisible(not busy and present)
        self.toggle.setText("停止语音识别" if active else "开启英语语音识别")
        self.delete.setVisible(not busy and present and not active)

    def _tell(self, text):
        self.status.setText(text)
        self.status_changed.emit(text)

    def _choose(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入英语语音包", "", "英语语音包 (*.zip)")
        if path:
            self._install(Path(path))

    def _install(self, source):
        if self._closed or self._installer or self.is_running():
            return
        worker = self._installer = _Install(self._root, source)
        self.meter.setValue(0)
        self.cancel.setEnabled(True)
        self._sync()
        self._tell("正在导入并校验语音包…" if source else "正在下载并校验语音包…")
        worker.progress.connect(self.meter.setValue)
        worker.finished.connect(self._installed)
        worker.start()

    def _cancel(self):
        if self._installer:
            self._installer.requestInterruption()
            self.cancel.setEnabled(False)
            self._tell("正在取消安装，等待当前请求结束…")

    def _installed(self):
        worker = self._installer
        self._installer = None
        if not self._closed:
            self._sync()
            self._tell(worker.error or "语音包已安装。点击开启后才会处理系统声音。")
        worker.deleteLater()

    def _remove(self):
        if self.is_running() or self._installer:
            return
        msg = QMessageBox(self)
        msg.setWindowTitle("删除英语语音包")
        msg.setText("永久移除本账户下的英语语音包？所有版本将共用此更改，下载的 ZIP 会保留。")
        delete = msg.addButton("删除语音包", QMessageBox.DestructiveRole)
        msg.setDefaultButton(msg.addButton("取消", QMessageBox.RejectRole))
        msg.exec()
        if msg.clickedButton() is not delete:
            return
        try:
            pack.remove(self._root)
            self._tell("语音包已移除，需要时可重新安装。")
        except (OSError, ValueError):
            self._tell("无法删除，请检查语音包是否被其他版本占用，或目录中是否存在额外文件。")
        self._sync()

    def _toggle(self):
        if self.is_running():
            self.stop()
        else:
            self.start()

    def is_running(self):
        return self._proc is not None

    def start(self):
        if self.is_running() or self._closed or self._installer:
            return False
        if not self._root.is_dir():
            self._sync()
            self._tell("请先安装英语语音包。")
            return False
        self._proc = proc = QProcess(self)
        proc.setStandardErrorFile(QProcess.nullDevice())
        proc.readyReadStandardOutput.connect(self._output)
        proc.errorOccurred.connect(self._worker_error)
        proc.finished.connect(self._worker_error)
        self._sync()
        self._tell("正在校验并加载本地语音模型…")
        self._timeout.start(30000)
        proc.start(*_worker_command())
        if self._proc is not proc:
            return False
        self.running_changed.emit(True)
        return self.is_running()

    def _worker_error(self, *_):
        if self._proc is not None and self.sender() is self._proc:
            self._end("语音引擎不可用，请检查内存或重新安装英语语音包。")

    def _output(self):
        proc = self._proc
        if proc is None or self.sender() is not proc:
            return
        while proc is self._proc and proc.canReadLine():
            try:
                kind, value = json.loads(bytes(proc.readLine()))
            except (ValueError, TypeError):
                self._end("语音识别未完成，请重新开启。")
                return
            if kind == "invalid":
                self._end("本地语音组件缺失或已更改，请删除后重新安装。")
            elif kind == "ready" and self._device is None:
                self._timeout.stop()
                try:
                    self._device = Loopback()
                    self._device.start()
                except OSError:
                    self._end("无法使用默认播放设备。请连接扬声器或耳机后重试。")
                    return
                self._silence = 0
                self._timer.start()
                self._tell("正在识别系统播放的英语。切换耳机或扬声器后请重新开启。")
            elif kind == "text" and value and self._device is not None:
                self.text_ready.emit(value)

    def _poll(self):
        if self._device is None or self._proc is None:
            return
        try:
            data = self._device.read()
        except OSError:
            self._end("播放设备已断开或不可用。请检查默认声音输出并重新开启。")
            return
        if data and data.count(0) != len(data):
            self._silence = monotonic() + 1.2
        elif monotonic() < self._silence:
            # An idle Windows render endpoint can stop producing packets.
            # Supply a short silent tail so the last utterance can complete.
            data = data or bytes(1600)
        else:
            # Stop submitting silence even on devices that continue producing
            # zero-valued packets when the player is paused.
            return
        if data and (self._proc.bytesToWrite() > 64000 or self._proc.write(data) != len(data)):
            self._end("语音处理积压，已停止。请降低系统负载后再试。")

    def _end(self, message):
        proc, self._proc = self._proc, None
        self._timeout.stop()
        self._timer.stop()
        if self._device:
            self._device.close()
            self._device = None
        if proc:
            proc.closeWriteChannel()
            if proc.state() != QProcess.NotRunning:
                proc.kill()
                proc.waitForFinished(1500)
            proc.deleteLater()
            if not self._closed:
                self._sync()
                self._tell(message)
                self.running_changed.emit(False)

    def stop(self):
        self._end("语音识别已停止。")

    def shutdown(self):
        self._closed = True
        self.stop()
        if self._installer:
            self._installer.requestInterruption()
            self._installer.wait()
