"""File subtitles have their own playback clock, independent of screen captures."""
from __future__ import annotations

from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from time import monotonic

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QHBoxLayout,
                               QLabel, QPushButton, QSizePolicy, QSlider,
                               QVBoxLayout, QWidget)

from .glass_controls import GlassCombo
from .option_wheel import pass_wheel_to_page
from .video_track_data import read_tracks
from .video_track_session import MediaClock


def _label(text="", style="muted", *, wrap=False):
    label = QLabel(text)
    label.setObjectName(style)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(wrap)
    return label


def _button(text, action, style=""):
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.setObjectName(style)
    button.clicked.connect(action)
    return button


def _time(ms):
    minutes, sec = divmod(ms // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{sec:02}"


def _load(path, target):
    # Never retain paths, contents or exception messages in settings or logs.
    try:
        target.put((read_tracks(path), ""))
    except ValueError as exc:
        target.put(([], str(exc) or "字幕格式不受支持。"))
    except OSError:
        target.put(([], "读取失败，请检查文件是否可访问。"))


class _Preview(QLabel):
    def __init__(self):
        super().__init__()
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumHeight(36)
        self.setAlignment(Qt.AlignCenter)
        self.transcript("尚未导入字幕")

    def transcript(self, text):
        self._text = text
        self.setAccessibleName(text)
        self.setText(self.fontMetrics().elidedText(text, Qt.ElideRight, max(4, self.width()-8)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.transcript(self._text)


class TrackPanel(QWidget):
    """UI and latest transcript. Empty text clears a gap without re-enabling OCR."""
    changed = Signal(str, tuple)
    loadedChanged = Signal(bool)
    start_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._active = self._playing = self._closed = False
        self._last = self._reader = self._remote = self._track = None
        self._pos = self._delay = 0
        self._anchor = monotonic()
        self._speed = 1.
        self._timer = QTimer(self)
        self._timer.setInterval(32)
        self._timer.timeout.connect(self._tick)
        self._loader = QTimer(self)
        self._loader.setInterval(45)
        self._loader.timeout.connect(self._finish_load)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.open_button = _button("导入字幕或视频", self._open)
        self.remove_button = _button("移除字幕", self.unload, "quiet")
        self.track_combo = GlassCombo()
        self.track_combo.setAccessibleName("视频文字轨")
        self.track_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.track_combo.setMinimumContentsLength(5)
        self.track_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.track_combo.currentIndexChanged.connect(self._select)
        row = QHBoxLayout()
        row.addWidget(self.open_button)
        row.addWidget(self.track_combo, 1)
        row.addWidget(self.remove_button)
        layout.addLayout(row)
        self.info = _label(wrap=True)
        layout.addWidget(self.info)
        self.preview = _Preview()
        layout.addWidget(self.preview)
        self.progress = QSlider(Qt.Horizontal)
        self.progress.setAccessibleName("字幕时间轴")
        self.progress.setSingleStep(1000)
        self.progress.setPageStep(5000)
        self.progress.setTracking(False)
        self.progress.setMinimumWidth(46)
        self.progress.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        pass_wheel_to_page(self.progress)
        self.progress.valueChanged.connect(self.seek)
        self.progress.sliderMoved.connect(lambda ms: self.elapsed.setText(_time(ms)))
        self.elapsed = _label(_time(0))
        self.end = _label(_time(0))
        row = QHBoxLayout()
        row.addWidget(self.elapsed)
        row.addWidget(self.progress, 1)
        row.addWidget(self.end)
        layout.addLayout(row)
        self.toggle = _button("播放字幕", self._toggle, "primary")
        self.rewind = _button("−5 秒", lambda: self.seek(self.position() - 5000))
        self.forward = _button("+5 秒", lambda: self.seek(self.position() + 5000))
        self.speed = GlassCombo()
        self.speed.setAccessibleName("字幕倍速")
        for rate in (.5, .75, 1., 1.25, 1.5, 1.75, 2., 3.):
            self.speed.addItem(f"{rate:g} ×", rate)
        self.speed.setCurrentIndex(2)
        self.speed.currentIndexChanged.connect(self._change_rate)
        row = QHBoxLayout()
        for item in (self.toggle, self.rewind, self.forward):
            row.addWidget(item)
        row.addStretch()
        row.addWidget(self.speed)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.earlier = _button("提前 0.2 秒", lambda: self._shift(-200))
        self.later = _button("延后 0.2 秒", lambda: self._shift(200))
        self.delay = _button("已对齐", lambda: self._shift(-self._delay), "quiet")
        self.delay.setToolTip("点击将字幕偏移重置为 0")
        row.addWidget(self.earlier)
        row.addWidget(self.later)
        row.addStretch()
        row.addWidget(self.delay)
        layout.addLayout(row)
        self.follow = QCheckBox("跟随 Windows 当前播放器的进度与倍速")
        self.follow.toggled.connect(self._sync_change)
        layout.addWidget(self.follow)
        self.note = _label(wrap=True)
        layout.addWidget(self.note)
        self._reset_labels()
        self._controls()

    @property
    def loaded(self):
        return self._track is not None

    def _reset_labels(self):
        self.info.setText("支持 SRT、ASS、SSA、VTT 和本地 MP4、M4V、MOV 中的普通文字轨。"
                          "画面中已烧录的字幕请用视频识别。")
        self.note.setText("手动播放只控制字幕，不会操作播放器。打开跟随后仅查询播放时间、状态和速率。")

    def _open(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "导入字幕或本地视频", "",
            "字幕及视频 (*.srt *.ass *.ssa *.vtt *.mp4 *.m4v *.mov);;"
            "字幕 (*.srt *.ass *.ssa *.vtt);;视频 (*.mp4 *.m4v *.mov)")
        if path:
            self.load_file(path)

    def load_file(self, path):
        """Asynchronous; invalid or interrupted imports leave the last timeline intact."""
        if self._closed or self._reader is not None:
            return
        self._reader = Queue()
        self.info.setText("正在读取字幕时间轴…")
        self.open_button.setEnabled(False)
        Thread(target=_load, args=(Path(path), self._reader), daemon=True,
               name="Yimu text track").start()
        self._loader.start()

    def _finish_load(self):
        if self._reader is None:
            return
        try:
            tracks, error = self._reader.get_nowait()
        except Empty:
            return
        self._reader = None
        self._loader.stop()
        self.open_button.setEnabled(True)
        if not tracks:
            self.info.setText(error + (" 已保留原字幕。" if self.loaded else ""))
            return
        self._disconnect()
        self._reset_labels()
        self._track = None
        self._pos = self._delay = 0
        self._last = None
        self._playing = self._active
        self._anchor = monotonic()
        with QSignalBlocker(self.track_combo):
            self.track_combo.clear()
            for title, track in tracks:
                self.track_combo.addItem(title, track)
        self._select()
        self.loadedChanged.emit(True)

    def _select(self, *_):
        item = self.track_combo.currentData()
        if item is None:
            return
        self._track = item
        self._pos = min(self.position(), self._duration())
        self._anchor = monotonic()
        self._last = None
        self.info.setText(f"已载入 {len(item.rows):,} 条字幕。请确认原文语言与所选轨道一致。")
        if self._active and self.follow.isChecked() and self._remote is None:
            self._connect()
        self._controls()
        self._tick()

    def unload(self):
        self._loader.stop()
        self._reader = None
        self._timer.stop()
        self._disconnect()
        self._playing = False
        with QSignalBlocker(self.follow):
            self.follow.setChecked(False)
        self._track = self._last = None
        self._pos = self._delay = 0
        self.open_button.setEnabled(True)
        with QSignalBlocker(self.track_combo):
            self.track_combo.clear()
        with QSignalBlocker(self.progress):
            self.progress.setValue(0)
        self.elapsed.setText(_time(0))
        self.end.setText(_time(0))
        self.preview.transcript("尚未导入字幕")
        self._reset_labels()
        self._controls()
        if self._active:
            self.changed.emit("", ())
        self.loadedChanged.emit(False)

    def set_active(self, active):
        """Bound to the main translation session. Pause between sessions, keep the file."""
        active = bool(active and not self._closed)
        if active == self._active:
            return
        self._pos = self.position()
        self._anchor = monotonic()
        self._active = active
        self._playing = active and self.loaded
        self._last = None
        if self._playing:
            if self._pos >= self._duration():
                self._pos = 0
            if self.follow.isChecked():
                self._connect()
            self._tick()
        else:
            self._timer.stop()
            self._disconnect()
            if self.follow.isChecked():
                self.note.setText("开始播放字幕时将连接 Windows 当前播放器。")
            if self.loaded:
                self.changed.emit("", ())
        self._controls()

    def refresh(self):
        """Replay the latest cue after a language/device change without moving the clock."""
        if self.loaded and self._active:
            self._last = None
            self._tick()

    def shutdown(self):
        self._closed = True
        self._loader.stop()
        self._timer.stop()
        self._disconnect()
        self._reader = None
        self._active = self._playing = False

    def _controls(self):
        manual = self.loaded and not self._remote
        for widget in (self.progress, self.speed, self.rewind, self.forward, self.toggle):
            widget.setEnabled(manual)
        self.track_combo.setEnabled(self.track_combo.count() > 1)
        self.track_combo.setVisible(self.track_combo.count() > 1)
        for widget in (self.remove_button, self.earlier, self.later, self.follow):
            widget.setEnabled(self.loaded)
        self.toggle.setText("跟随中" if self._remote else "暂停字幕" if self._playing else "播放字幕")
        self.delay.setText(f"偏移 {self._delay/1000:+.1f} 秒" if self._delay else "已对齐")
        self.delay.setEnabled(bool(self._delay))
        if self.loaded:
            with QSignalBlocker(self.progress):
                self.progress.setRange(0, self._duration())
            self.end.setText(_time(self._duration()))
        if self._active and self.loaded and (self._remote or self._playing):
            self._timer.start()
        else:
            self._timer.stop()

    def _duration(self):
        return max(0, self._track.duration + self._delay) if self.loaded else 0

    def position(self):
        elapsed = (monotonic() - self._anchor) * self._speed * 1000 if self._playing else 0
        return min(self._duration(), self._pos + round(elapsed))

    def seek(self, ms):
        if self.loaded and not self._remote:
            self._pos = min(self._duration(), max(0, ms))
            self._anchor = monotonic()
            self._tick()

    def _toggle(self):
        if not self.loaded or self._remote:
            return
        if not self._active:
            self.start_requested.emit()
            return
        self._pos = self.position()
        if self._pos >= self._duration():
            self._pos = 0
            self._playing = False
        self._anchor = monotonic()
        self._playing = not self._playing
        self._controls()
        self._tick()

    def _change_rate(self, *_):
        if not self._remote:
            self._pos = self.position()
            self._anchor = monotonic()
            self._speed = self.speed.currentData()

    def _shift(self, step):
        self._delay = max(-60_000, 1 - self._track.duration, min(60_000, self._delay + step))
        self._controls()
        self._tick()

    def _sync_change(self, enabled):
        if not self._active or not self.loaded:
            return
        if enabled:
            self._connect()
        else:
            self._pos = self.position()
            self._anchor = monotonic()
            self._disconnect()
            self.note.setText("已切换到手动计时。可拖动进度条并调整倍速。")
        self._controls()
        self._tick()

    def _connect(self):
        self._pos = self.position()
        self._playing = False
        self._remote = MediaClock()
        self._last_heartbeat = monotonic()
        self._awaiting = True
        self.note.setText("正在连接播放器时间轴…")

    def _disconnect(self):
        if self._remote:
            self._remote.close()
            self._remote = None
        self._speed = self.speed.currentData()
        self._awaiting = False

    def _tick(self):
        if self._closed or not self.loaded:
            return
        if self._remote:
            try:
                data = self._remote.samples.get_nowait()
            except Empty:
                if monotonic() - self._last_heartbeat > 4:
                    data = None
                elif self._awaiting:
                    return
                else:
                    data = False
            if data is None:
                self._pos = self.position()
                self._playing = False
                self.follow.setChecked(False)
                self.note.setText("未获取到播放器时间轴。请拖到当前进度后点击「播放字幕」，或在播放器就绪后重新勾选。")
                return
            if data:
                self._awaiting = False
                self._anchor = self._last_heartbeat = monotonic()
                self._pos = data.position(self._anchor)
                self._speed = data.rate
                self._playing = data.playing
                action = "播放中" if data.playing else "已暂停"
                self.note.setText(f"已同步 Windows 播放器 · {action} · {data.rate:g} ×。关闭跟随后可手动控制字幕。")
        pos = self.position()
        if not self.progress.isSliderDown():
            if self.elapsed.text() != _time(pos):
                self.elapsed.setText(_time(pos))
            if self.progress.value() != pos:
                with QSignalBlocker(self.progress):
                    self.progress.setValue(pos)
        if self._playing and not self._remote and pos >= self._duration():
            self._playing = False
            self._pos = pos
            self._controls()
        current, upcoming = self._track.at(pos-self._delay)
        state = (current, upcoming)
        if state != self._last:
            self._last = state
            self.preview.transcript(current or ("字幕已结束" if pos >= self._duration() else "等待下一句"))
            if self._active:
                self.changed.emit(current, upcoming)
