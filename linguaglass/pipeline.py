"""Bounded, local capture → OCR → translation pipeline.

Each stage consumes a single latest-value slot. A GUI timer drains the mailbox.
Moving text also requests one coalesced, payload-free wakeup on the Qt thread.
A session token invalidates results after pause, restart or a region change.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import nullcontext
from dataclasses import dataclass, replace
from functools import lru_cache
import logging
import threading
import time
from typing import Callable

import numpy as np
from mss.exception import ScreenShotError
from mss.screenshot import ScreenShot
from PySide6.QtCore import QObject, QTimer, Signal, Slot, Qt

from .inference import ModelSlot
from .devices import Device, Devices
from .cadence import ActivityPulse, DetectionCadence
from .dynamic import classify
from .technical import technical_label
from .visual_cache import VisualCache
from .languages import DEFAULT_PAIR, validate_pair
from .grouping import DEFAULT_GROUPS, GroupPlan
from .ocr import OCRService
from .ocr_decode import decode_ocr_result, is_english_candidate, normalize_text
from .scroll import Viewport, displacement, thumbnail
from .unit_columns import UnitColumns
from .types import Box, CaptureRegion, OCRLine, TranslatedLine
from .video import VideoOptions, VideoGate, VideoViewport, VideoScan, join_caption_lines

log = logging.getLogger(__name__)

# GDI can briefly reject BitBlt or invalidate a desktop DC during a switch.
# Leave enough time for the desktop to settle without retrying indefinitely.
_CAPTURE_RETRY_DELAYS = (.08, .16, .32, .64, 1.0)


def _bgr(image):
    if image.shape[2] == 4:
        import cv2
        return cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
    return image


def _snapshot(raw):
    # Windows MSS gives each grab a new bytearray. Retain it through the
    # NumPy view and drop alpha only for the preview and actual OCR crops.
    # Other capture providers may reuse a buffer on their next call.
    pixels = np.asarray(raw)
    if isinstance(raw, ScreenShot):
        return pixels
    return _bgr(pixels) if pixels.shape[2] == 4 else pixels[:, :, :3].copy()


class _CaptureBuffers:
    """Only intermediate arrays may be reused, never frames handed to other workers."""
    def __init__(self, shape):
        self.shape = shape
        h, w, channels = shape
        self.scale = min(1., 960 / max(h, w))
        self.gray = np.empty((h, w), np.uint8) if w > 480 else None
        self.half = self.small = None
        if channels == 4 and self.scale < 1:
            # The final BGRA -> BGR conversion returns a private preview.
            self.small = np.empty((max(1, round(h * self.scale)), max(1, round(w * self.scale)), 4), np.uint8)
            if self.scale == .25 and not (h % 4 or w % 4):
                # Two SIMD 2x2 area averages are faster on UHD captures.
                # This affects the preview only, never OCR or alignment.
                self.half = np.empty((h // 2, w // 2, 4), np.uint8)

    def preview(self, frame):
        import cv2
        h, w = frame.shape[:2]
        if self.half is not None:
            frame = cv2.resize(frame, (w // 2, h // 2), dst=self.half, interpolation=cv2.INTER_AREA)
            frame = cv2.resize(frame, (w // 4, h // 4), dst=self.small, interpolation=cv2.INTER_AREA)
        elif self.scale < 1:
            if min(w, h) * self.scale < 1:
                size = (max(1, round(w * self.scale)), max(1, round(h * self.scale)))
            else:
                size = None
            frame = cv2.resize(frame, size, dst=self.small, fx=self.scale, fy=self.scale,
                               interpolation=cv2.INTER_AREA)
        return _bgr(frame)


def _term_key(text: str, english: bool) -> str:
    text = " ".join(text.split())
    return text.casefold() if english else text


def _term_lookup(pair, entries, *, phrases=(), personal=None):
    """Compile once per edit, outside the frame lock. No file or network I/O."""
    english = pair[0] == "en"
    index = {_term_key(k, english): v for k, v in entries.items() if k.strip() and v.strip()}
    if not index:
        return None
    if phrases and pair in (DEFAULT_PAIR, ("ja", "zh")):
        from .phrase_match import PhraseMatcher
        private = {_term_key(k, english): v for k, v in (personal or {}).items()}
        matcher = PhraseMatcher(english, index, ((s, _term_key(s, english)) for s in phrases), private)

        @lru_cache(maxsize=2048)
        def matched(raw):
            value, blocked = matcher.match(_term_key(raw, english))
            if not value and not blocked and pair == DEFAULT_PAIR:
                value = technical_label(raw, index)
            return value, blocked

        def phrase_lookup(raw):
            return matched(raw)[0]

        # A disabled curly-quote variant must not be reintroduced by the
        # earlier English punctuation/context rules after this lookup misses.
        phrase_lookup.blocked = lambda raw: matched(raw)[1]
        phrase_lookup.custom_numbers = any(k[:1].isdigit() for k in private)
        phrase_lookup.split_heads = frozenset(
            s.casefold() for s in phrases if s.casefold() in {"google", "microsoft", "trae"}
            and s.casefold() not in private)
        return phrase_lookup

    disabled = {_term_key(k, english) for k, v in (personal or {}).items() if v is None}

    @lru_cache(maxsize=2048)
    def lookup(raw):
        # OCR may issue multiple partial updates for one page before the
        # translator finishes. Cache negative matches as well as positive ones.
        key = _term_key(raw, english)
        if key in disabled:
            return None
        value = index.get(key)
        return value or (technical_label(raw, index) if pair == DEFAULT_PAIR else None)

    lookup.custom_numbers = any(k[:1].isdigit() for k in (personal or entries))
    return lookup


def _changed_names(before, after):
    """Predicate for cached/inflight translations affected by a software-name edit."""
    if before is after or (before.signature if before else ()) == (after.signature if after else ()):
        return None

    def affected(text):
        return (before is not None and before.contains(text)) or (after is not None and after.contains(text))

    return affected


@dataclass(frozen=True)
class _Session:
    token: int
    region: CaptureRegion
    devices: Devices
    pair: tuple[str, str]
    threads: int | None = None
    gpu_only: bool = False
    refresh_hz: float = 0
    parallel: bool = False
    group_plan: GroupPlan = DEFAULT_GROUPS
    video: VideoOptions = VideoOptions()


class Pipeline(QObject):
    _motion_ready = Signal()
    lines_ready = Signal(object)
    frame_ready = Signal(object)
    stats_ready = Signal(object)
    error = Signal(str)
    status = Signal(str)

    def __init__(self, parent=None, *, ocr_factory: Callable | None = None,
                 translator_factory: Callable | None = None,
                 capture_factory: Callable | None = None):
        super().__init__(parent)
        self._ocr_factory = ((lambda device, source: ocr_factory()) if ocr_factory else self._make_ocr)
        self._translator_factory = ((lambda device, pair, **_: translator_factory()) if translator_factory
                                    else self._make_translator)
        self._capture_factory = capture_factory
        self._activity_stamp = None
        self._wheel_factory = None
        if capture_factory is None:
            from .native import activity_clock
            self._activity_stamp = activity_clock()
        self._native_ocr = ocr_factory is None
        self._native_translation = translator_factory is None
        self._lock = threading.Condition(threading.RLock())
        self._adapter_locks: dict[int, threading.Lock] = {}
        self._closed = threading.Event()
        self._session: _Session | None = None
        self._devices = Devices()
        self._pair = DEFAULT_PAIR
        self._cadence = DetectionCadence()
        self._refresh_hz = 0
        self._token = 0
        self._serial = 0
        self._frame = None
        self._video_gate = VideoGate(VideoOptions())
        self._video_notice = ""
        self._view = Viewport()
        self._columns = UnitColumns()
        self._visual = VisualCache()
        self._counter_ref = None
        self._templates = {}
        self._protected = []
        self._detected: list[OCRLine] = []
        self._translation_task = None
        self._pending_report = None
        self._scan_token = None
        self._cache: OrderedDict[str, str] = OrderedDict()
        self._glossaries = {}
        self._lookup = None
        self._english_context = None
        # Position-specific results belong only to the current list of OCR rows.
        self._row_translations: dict[int, str] = {}
        # The hot path reads only _cache. Save the model's previous value
        # for overridden keys so deleting a correction takes effect instantly.
        self._overrides: dict[str, str | None] = {}
        self._mailbox: dict[str, tuple[int, object]] = {}
        self._metrics: dict = {}
        self._threads: list[threading.Thread] = []
        self._wake_pending = False
        self._presented = None
        self._motion_ready.connect(self._drain_motion, Qt.QueuedConnection)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(30)
        self._timer.timeout.connect(self._drain)
        self._timer.start()

    @property
    def running(self) -> bool:
        with self._lock:
            return self._session is not None

    @property
    def following_page(self) -> bool:
        with self._lock:
            return self._view.page

    @property
    def tracking_motion(self) -> bool:
        # Page history can outlast a scroll. Only actual motion should
        # disable OCR box stabilization.
        with self._lock:
            return self._view.moving

    def _device_guard(self, device):
        # Keep DirectML model loading and execution on the same adapter from
        # competing during shader compilation. Other adapters run independently.
        if device.kind != "dml":
            return nullcontext()
        with self._lock:
            if device.index not in self._adapter_locks:
                self._adapter_locks[device.index] = threading.Lock()
            return self._adapter_locks[device.index]

    @staticmethod
    def _make_ocr(device, source):
        options = device.kwargs()
        if source != "en":
            options["source"] = source
        return OCRService(**options)

    @staticmethod
    def _make_translator(device, pair=DEFAULT_PAIR, *, threads=None, parallel=False, groups=()):
        if groups and device.kind == "cpu":
            from .group_translation import GroupTranslator
            return GroupTranslator(*pair, groups)
        if device.kind == "dml":
            if pair != DEFAULT_PAIR:
                raise RuntimeError("所选翻译方向支持 CPU 和 CUDA，DirectML 仍可用于识别。")
            from .dml_translation import DmlTranslator
            return DmlTranslator(device_index=device.index)
        from .translation import LocalTranslator
        options = device.kwargs()
        if device.kind == "cpu" and threads is not None:
            options["threads"] = threads
        if parallel and device.kind == "cpu" and pair == DEFAULT_PAIR:
            options["parallel"] = True
        if pair != DEFAULT_PAIR:
            options.update(source=pair[0], target=pair[1])
        return LocalTranslator(**options)

    def set_interval(self, interval_ms):
        """Update timing without discarding text, models or the active region."""
        with self._lock:
            self._cadence = DetectionCadence(interval_ms, refresh_hz=self._refresh_hz)
            self._metrics["interval_ms"] = self._cadence.interval_ms
            if "stats" in self._mailbox:
                token, pending = self._mailbox["stats"]
                self._mailbox["stats"] = (token, dict(pending, interval_ms=self._cadence.interval_ms))
            self._lock.notify_all()

    def set_glossary(self, pair: tuple[str, str], entries: dict[str, str], *, context=False,
                     retain_other_pairs=True, phrases=(), personal=None) -> None:
        """Replace one direction's terms and repaint visible text without a new OCR pass."""
        pair = validate_pair(*pair)
        lookup = _term_lookup(pair, entries, phrases=phrases, personal=personal)
        if pair == DEFAULT_PAIR:
            from .context import make_context
            engine = make_context(entries, context)
        with self._lock:
            if not retain_other_pairs:
                self._glossaries.clear()
                if pair != DEFAULT_PAIR:
                    self._english_context = None
                if pair != self._pair:
                    # The app loads the new direction before starting its next
                    # session. Drop the last lookup even if translation is paused.
                    self._lookup = None
                    self._cache.clear()
                    self._overrides.clear()
            affected = None
            if pair == DEFAULT_PAIR:
                affected = _changed_names(self._english_context, engine)
                self._english_context = engine
            if lookup is None:
                self._glossaries.pop(pair, None)
            else:
                self._glossaries[pair] = lookup
            if self._pair != pair:
                return
            self._lookup = lookup
            # A personal correction can turn a protected counter into text.
            self._visual = VisualCache()
            self._counter_ref = None
            for text, original in self._overrides.items():
                if original is None:
                    self._cache.pop(text, None)
                else:
                    self._cache[text] = original
            self._overrides.clear()
            if affected:
                # Run after restoring the model values hidden by corrections.
                # Only the underlying names can change normal model results.
                for text in tuple(self._cache):
                    if affected(text):
                        del self._cache[text]
            if lookup:
                for text, original in self._cache.items():
                    corrected = lookup(text)
                    if corrected is not None:
                        self._overrides[text] = original
                        self._cache[text] = corrected
            if self._columns.lines and self._frame is not None:
                self._columns.refresh(self._frame[3], self._lookup, force=True)
                self._view.dirty = True
            if self._session and (self._detected or self._view.lines or self._columns.lines):
                token = self._session.token
                self._detected = self._visible_rows()
                missing = self._queue_visible(token, time.monotonic())
                self._mailbox["lines"] = (token, self._current_translations())
                self._mailbox["status"] = (token, "正在翻译…" if missing else "实时识别中")
                if self._pending_report:
                    self._metrics.update(translation_cached=not missing,
                                         cache_hits=len(self._detected) - len(missing))
                    self._publish_stats(token)
                self._lock.notify_all()

    def set_refresh_hz(self, hz):
        with self._lock:
            self._refresh_hz = hz
            self._cadence.set_refresh_hz(hz)
            self._metrics["interval_ms"] = self._cadence.interval_ms
            self._lock.notify_all()

    def _reset_view(self):
        """Under the session lock, discard screen-derived work but keep the text cache."""
        self._presented = None
        self._video_gate = VideoGate(self._session.video if self._session else VideoOptions())
        self._video_notice = ""
        self._frame = None
        self._view = Viewport()
        self._columns = UnitColumns()
        self._visual = VisualCache()
        self._counter_ref = None
        self._protected = []
        self._templates = {}
        self._detected = []
        self._row_translations = {}
        self._translation_task = None
        self._pending_report = self._scan_token = None
        self._mailbox.clear()

    def start(self, region: CaptureRegion, interval_ms: int = 0, *, device="cpu",
              source="en", target="zh", threads=None, gpu_only=False, refresh_hz=0, parallel=False,
              group_plan=DEFAULT_GROUPS, video=VideoOptions()) -> None:
        if self._closed.is_set():
            raise RuntimeError("翻译管线已经关闭")
        pair = validate_pair(source, target)
        cadence = DetectionCadence(interval_ms, refresh_hz=refresh_hz)
        if isinstance(device, Devices):
            devices = device
        elif device in ("cpu", "cuda"):
            # Preserve the single-device API for scripts using the original presets.
            devices = Devices(Device(device), Device(device))
        else:
            raise ValueError("不支持的推理设备")
        if gpu_only and "cpu" in (devices.ocr.kind, devices.translate.kind):
            raise ValueError("仅 GPU 模式需要同时支持文字识别和当前语言的翻译。")
        group_plan.check()
        threads = group_plan.total or threads
        parallel = parallel and group_plan.mode == "auto"
        if threads is not None:
            from .cpu_runtime import cpu_threads
            threads = cpu_threads(threads)
        with self._lock:
            self._token += 1
            if devices != self._devices or pair != self._pair:
                self._cache.clear()
                self._overrides.clear()
                self._lookup = self._glossaries.get(pair)
                self._devices = devices
                self._pair = pair
            self._cadence = cadence
            self._refresh_hz = refresh_hz
            self._session = _Session(self._token, region, devices, pair, threads, gpu_only, refresh_hz, parallel, group_plan, video)
            self._reset_view()
            self._metrics = {"ocr_ms": 0.0, "translate_ms": 0.0, "interval_ms": cadence.interval_ms,
                             "latency_ms": 0.0, "lines": 0, "cache_hits": 0}
            self._lock.notify_all()
        self.lines_ready.emit([])
        self.status.emit("正在启用 GPU，首次加载可能需要数十秒…" if devices != Devices()
                         else "正在加载本地 CPU 识别和翻译引擎…")
        if not self._threads:
            for name, target in (("capture", self._capture_loop),
                                 ("ocr", self._ocr_loop),
                                 ("translate", self._translate_loop)):
                thread = threading.Thread(target=target, name=f"linguaglass-{name}",
                                          daemon=True)
                self._threads.append(thread)
                thread.start()

    def submit_caption(self, current, upcoming=()):
        """External subtitles and opt-in speech share the translation worker, never OCR."""
        with self._lock:
            s = self._session
            if not s or not s.video.external:
                return
            w, h = s.region.width, s.region.height
            text = " ".join(str(current).split())[:1200]
            line_h = min(h*.24, max(22, min(w/21, h*.054)))
            box = Box(w*.1, h*.87-line_h/2, w*.8, line_h)
            self._detected = [OCRLine(text, box)] if text else []
            self._view.lines = list(self._detected)
            now = time.monotonic()
            missing = self._queue_visible(s.token, now)
            self._mailbox["lines"] = (s.token, self._current_translations())
            self._mailbox["status"] = (s.token, "正在翻译…" if missing else
                                      ("字幕时间轴已接入" if s.video.external == "track" else "正在聆听系统播放的英语"))
            # Start the visible cue alone. Only then prefetch a small number
            # of future cues. A seek replaces all pending work atomically.
            future = []
            for raw in upcoming[:3]:
                line = " ".join(str(raw).split())[:1200]
                if line and line != text and line not in self._cache and line not in future:
                    if not (self._lookup and self._lookup(line) is not None):
                        future.append(line)
            if future:
                self._translation_task = (s.token, now, [*missing, *future])
            self._lock.notify_all()

    @property
    def video_notice(self):
        return self._video_notice

    def _video_change(self, session, sample, frame, dy, now, wheel):
        gate = self._video_gate
        active = gate.update(sample, dy, now, wheel)
        if (not active and isinstance(self._view, VideoViewport) and self._view.band_hits
                and not wheel and (not dy or session.video.scene == "game")):
            # A paused player needs no fresh full-screen OCR. Retain its native
            # boxes at the idle capture rate, until a real switch or a scroll.
            if dy is None:
                return self._view.watch(sample, frame, now, False)
            if any(self._view.in_band(a.row) and a.matches(frame) for a in self._view.anchors):
                gate.last_motion = now
                active = gate.active = True
        if active != isinstance(self._view, VideoViewport):
            self._columns = UnitColumns()
            self._counter_ref = None
            self._visual = VisualCache()
            self._protected = []
            self._pending_report = None
            self._scan_token = None
            old = self._view
            if active:
                self._view = VideoViewport(session.video, frame.shape[1], frame.shape[0])
                self._view.watch(sample, frame, now)
                if self._frame and not old.moving:
                    self._view.adopt(self._frame[3], frame, old.lines)
            else:
                self._view = Viewport()
                self._view.observe(sample, frame.shape[1], 0, now)
                # Pausing a movie should not blank out its caption during a full scan.
                self._view.lines = [a.row for a in old.anchors if a.matches(frame)]
            self._mailbox["status"] = (session.token, "正在识别视频字幕…" if active else "实时识别中")
            return True
        if active:
            return self._view.watch(sample, frame, now, dy is not None)
        return None

    def reroute(self, devices, threads, *, parallel=False, group_plan=None):
        """Automatic handoff only. Keep the same language, selected screen and verified rows."""
        with self._lock:
            s = self._session
            if not s or s.gpu_only or self._closed.is_set():
                return False
            group_plan = group_plan or s.group_plan
            group_plan.check()
            threads = group_plan.total or threads
            parallel = parallel and group_plan.mode == "auto"
            if (s.devices, s.threads, s.parallel, s.group_plan) == (devices, threads, parallel, group_plan):
                return True
            self._token += 1
            self._session = replace(s, token=self._token, devices=devices, threads=threads,
                                    parallel=parallel, group_plan=group_plan)
            self._devices = devices
            # Old workers may finish later. Only retry a scan if we interrupted
            # one. A static, fully translated screen needs no new inference.
            if self._scan_token == s.token:
                self._view.dirty = True
            self._pending_report = self._scan_token = None
            self._frame = None
            self._mailbox.clear()
            self._metrics = dict(interval_ms=self._cadence.interval_ms, lines=len(self._detected),
                                 ocr_ms=0., translate_ms=0., latency_ms=0., cache_hits=0)
            missing = self._queue_visible(self._token, time.monotonic())
            self._mailbox["lines"] = (self._token, self._current_translations())
            self._mailbox["status"] = (self._token, "正在翻译…" if missing else "实时识别中")
            self._lock.notify_all()
            return True

    def stop(self) -> None:
        with self._lock:
            self._token += 1
            self._session = None
            self._reset_view()
            self._lock.notify_all()
        self.lines_ready.emit([])
        self.status.emit("已暂停")

    def shutdown(self) -> None:
        self.stop()
        self._closed.set()
        self._timer.stop()
        with self._lock:
            self._lock.notify_all()
        # All calls have bounded input sizes. Daemon workers are a last-resort
        # safety net for an unresponsive native capture/model call at OS exit.
        deadline = time.monotonic() + 15
        for thread in self._threads:
            thread.join(max(0, deadline - time.monotonic()))

    def _valid(self, token: int) -> bool:
        session = self._session
        return session is not None and session.token == token

    def _post(self, kind: str, token: int, value) -> None:
        with self._lock:
            if self._valid(token):
                self._mailbox[kind] = (token, value)

    @Slot()
    def _drain_motion(self):
        # Only consumption of the queued wake clears this flag. A timer can
        # drain or a session can restart in the meantime without queuing more.
        with self._lock:
            self._wake_pending = False
        self._drain()

    def _drain(self) -> None:
        with self._lock:
            messages = self._mailbox
            self._mailbox = {}
            delivery = min(30, round(1000 * self._cadence.capture_period)) if self._session else 30
        if self._timer.interval() != delivery:
            self._timer.setInterval(delivery)
        # Measure new text against the frame at its new location. A translation
        # may have occupied the lines slot before the capture arrived.
        for kind in ("frame", "lines", "stats", "status", "error"):
            if kind not in messages:
                continue
            message_token, value = messages[kind]
            # A signal handler may pause/restart while this mailbox is drained.
            if message_token != self._token:
                continue
            if kind == "error":
                self.error.emit(str(value))
            elif kind == "status":
                self.status.emit(str(value))
            elif kind == "lines":
                # Recognition of a neighbouring area can finish without
                # changing any line. Avoid resetting Qt and PiP on that path.
                if self._presented != (message_token, value):
                    self._presented = (message_token, value)
                    self.lines_ready.emit(value)
            elif kind == "frame":
                self.frame_ready.emit(value)
            elif kind == "stats":
                self.stats_ready.emit(value)

    def _fail(self, token: int, stage: str, exc: Exception) -> None:
        log.exception("%s failed", stage)
        with self._lock:
            if not self._valid(token):
                return
            self._session = None
            self._reset_view()
            self._mailbox["lines"] = (token, [])
            self._mailbox["error"] = (token, f"{stage}失败：{exc}")
            self._mailbox["status"] = (token, "已停止，请检查错误信息后重试")
            self._lock.notify_all()

    def _await_session(self) -> _Session | None:
        with self._lock:
            self._lock.wait_for(lambda: self._session is not None or self._closed.is_set())
            return self._session

    def _wait_for_capture_retry(self, token, attempt):
        with self._lock:
            if not self._valid(token):
                return None
            if not attempt:
                # Invalidate OCR and translation still running against the old
                # desktop. Keep the selected region, settings and model workers.
                self._token += 1
                token = self._token
                self._session = replace(self._session, token=token)
                self._reset_view()
                self._mailbox["lines"] = (token, [])
            self._mailbox["status"] = (token, "画面采集暂时中断，正在重新连接…")
            self._lock.notify_all()
            # Do not schedule a restart. The next loop re-reads the active
            # session, so a stop, replacement or shutdown cancels this retry.
            self._lock.wait_for(lambda: not self._valid(token) or self._closed.is_set(),
                                timeout=_CAPTURE_RETRY_DELAYS[attempt])
            return token

    @staticmethod
    def _close_capture(capture):
        if capture is not None:
            try:
                capture.close()
            except Exception:
                log.debug("Failed to release an invalid capture handle", exc_info=True)

    def _observe(self, sample, frame, dy, now):
        """Compare against previously read screens only on non-scroll changes."""
        if dy == 0 and self._view.image is not None:
            if (self._counter_ref is self._view.image and not self._view.moving
                    and self._visual.only_counters(sample, now)):
                # Hidden numbers are not lost anchors. Keep the original
                # deadline and schedule a fresh OCR even if the value stops.
                if self._protected:
                    # The old numbers are now unverified. A glossary edit
                    # during the pause must not reveal the old values.
                    hidden = set(self._protected)
                    self._view.lines = [row for row in self._view.lines if row not in hidden]
                    self._protected = []
                self._view.image = self._counter_ref = sample
                self._view.last_change = now
                self._view.dirty = True
                return False
            rows = self._visual.lookup(sample)
            if rows:
                # An exact return to a known panel. Keep the text cache but
                # discard earlier motion coordinates and reject outstanding OCR.
                view = Viewport()
                view.observe(sample, frame.shape[1], 0, now)
                view.commit(view.plan(now), rows)
                self._view = view
                self._counter_ref = None
                self._metrics["visual_hits"] = self._metrics.get("visual_hits", 0) + 1
                return True
        previous = self._frame[3] if self._frame is not None else None
        return self._view.observe(sample, frame.shape[1], dy, now,
                                  frames=(previous, frame) if previous is not None else None)

    def _project_visible(self, token, started):
        rows = self._visible_rows()
        prev, self._detected = self._detected, rows
        # A pure translation preserves the ordering and relative distances
        # used by the English context rules. Don't requeue pending work.
        if rows and len(prev) == len(rows):
            dy = rows[0].box.y - prev[0].box.y
            dx = rows[0].box.x - prev[0].box.x
            if all(a.text == b.text and b.box.y - a.box.y == dy and b.box.x - a.box.x == dx
                   and a.box.w == b.box.w and a.box.h == b.box.h
                   for a, b in zip(prev, rows)):
                return
        self._queue_visible(token, started)

    def _capture_loop(self) -> None:
        capture = None
        capture_token = None
        buffers = None
        previous = None
        previous_token = None
        retry_token = None
        failures = 0
        pulse = ActivityPulse(self._activity_stamp) if self._activity_stamp else None
        wheel = None
        wheel_until = 0.
        last_preview = None
        preview_token = None
        try:
            while not self._closed.is_set():
                # Release native sessions on this same worker, outside the lock.
                current = self._session
                if capture is not None and (not current or capture_token != current.token):
                    self._close_capture(capture)
                    capture = capture_token = None
                with self._lock:
                    if self._session is None or self._session.video.external:
                        buffers = previous = previous_token = None
                        last_preview = preview_token = None
                        if wheel is not None:
                            wheel.close()
                            wheel = None
                        wheel_until = 0.
                    if self._session is None or self._session.video.external:
                        if capture is None:
                            self._lock.wait(timeout=.25)
                        continue
                    session = self._session
                if wheel is None:
                    if self._wheel_factory:
                        wheel = self._wheel_factory()  # synthetic replay
                    elif self._capture_factory is None:
                        from .wheel import WheelProbe
                        wheel = WheelProbe()
                if session.token != retry_token:
                    failures = 0
                started = time.monotonic()
                period = .125
                probe = wake = False
                try:
                    try:
                        if capture is not None and capture_token != session.token:
                            self._close_capture(capture)
                            capture = None
                        if capture is None:
                            capture_token = session.token
                            if self._capture_factory:
                                capture = self._capture_factory()
                            else:
                                from .native import enable_capture_dpi
                                enable_capture_dpi()
                                from .video_capture import VideoCapture
                                capture = VideoCapture(session.video.backend, prefer_video=session.video.explicit,
                                                       cancelled=lambda token=session.token: self._closed.is_set() or not self._valid(token))
                            if not self._valid(session.token):
                                self._close_capture(capture)
                                capture = None
                                continue
                        raw = capture.grab(session.region.as_mss())
                    except (ScreenShotError, OSError):
                        if failures >= len(_CAPTURE_RETRY_DELAYS):
                            raise
                        self._close_capture(capture)
                        capture = previous = previous_token = None
                        retry_token = self._wait_for_capture_retry(session.token, failures)
                        failures += 1
                        continue
                    failures = 0
                    frame = _snapshot(raw)
                    del raw
                    if buffers is None or buffers.shape != frame.shape:
                        buffers = _CaptureBuffers(frame.shape)
                    sample = thumbnail(frame, buffers.gray) if buffers.gray is not None else thumbnail(frame)
                    # On an automatic hardware handoff the viewport stays live.
                    previous_image = previous if previous_token == session.token else self._view.image
                    if session.video.explicit:
                        import cv2
                        dy = (None if previous_image is not None and previous_image.shape == sample.shape
                              and cv2.norm(sample, previous_image, cv2.NORM_INF) == 0 else 0)
                    else:
                        dy = displacement(previous_image, sample)
                    previous, previous_token = sample, session.token
                    preview = buffers.preview(frame)
                    changed_preview = True
                    if (dy is None and preview_token == session.token and last_preview is not None
                            and preview.shape == last_preview.shape):
                        # Preserve colour-only changes in the PiP. A duplicate
                        # preview must not trigger an overlay repaint on every tick.
                        import cv2
                        changed_preview = cv2.norm(preview, last_preview, cv2.NORM_INF) != 0
                    if wheel and wheel.poll():
                        wheel_until = time.monotonic() + .070
                    with self._lock:
                        if self._valid(session.token):
                            now = time.monotonic()
                            following = self._view.moving
                            units_changed = False
                            notice = getattr(capture, "notice", "")
                            if notice != self._video_notice:
                                self._video_notice = notice
                                self._mailbox["status"] = (session.token, notice or "实时识别中")
                            video_change = self._video_change(session, sample, frame, dy, now, now < wheel_until)
                            self._metrics.update(video=self._video_gate.active,
                                                 capture_backend=getattr(capture, "backend", "mss"))
                            if dy is not None and self._columns.columns:
                                units_changed = self._columns.refresh(frame, self._lookup)
                            if video_change is not None:
                                changed = video_change
                            elif (dy == 0 and not units_changed and self._columns.lines
                                    and not self._view.moving and not self._view.recovery_pending
                                    and self._columns.only_values(self._view.image, sample, now)):
                                changed = False
                                self._metrics["unit_skips"] = self._metrics.get("unit_skips", 0) + 1
                            else:
                                changed = self._observe(sample, frame, dy, now)
                            capture_ms = (time.monotonic() - started) * 1000
                            self._cadence.record_change(dy is not None, now)
                            self._cadence.record_capture(capture_ms)
                            period = self._cadence.capture_period
                            if self._video_gate.active and self._cadence.automatic:
                                period = min(period, max(.033 if self._view.band_hits else .05,
                                                         self._cadence.motion_period, capture_ms*.002))
                            if self._view.moving and not following:
                                self._mailbox["status"] = (session.token, "正在跟随滚动…")
                            tracking = now - self._view.last_move < .24
                            if (tracking or self._view.recovery_pending or now < wheel_until
                                    or (pulse and now < pulse.until)):
                                period = self._cadence.motion_period
                            elif pulse and self._detected and period > .035:
                                # Avoid repeatedly boosting active game/video
                                # frames just because the user is interacting.
                                probe = (dy is None or self._view.page) and self._cadence.motion_period < period
                            if changed or units_changed:
                                self._pending_report = None
                                self._project_visible(session.token, started)
                                self._mailbox["lines"] = (session.token, self._current_translations())
                                if not self._wake_pending:
                                    self._wake_pending = wake = True
                            self._serial += 1
                            self._frame = (session.token, self._serial, started, frame)
                            if changed_preview:
                                last_preview, preview_token = preview, session.token
                                self._mailbox["frame"] = (session.token, preview)
                            self._metrics["capture_ms"] = capture_ms
                            self._lock.notify_all()
                    if wake:
                        self._motion_ready.emit()
                except Exception as exc:
                    self._fail(session.token, "画面采集", exc)
                    self._close_capture(capture)
                    capture = None
                delay = max(0.002, period - (time.monotonic() - started))
                check_wheel = (wheel and wheel.handle and period > .025
                               and self._cadence.motion_period < period)
                if probe or check_wheel:
                    deadline = started + period
                    # Poll for a wake hint, cap it at the measured motion rate.
                    earliest = started + self._cadence.motion_period
                    while not self._closed.is_set() and self._valid(session.token):
                        now = time.monotonic()
                        if now >= deadline:
                            break
                        scrolled = check_wheel and wheel.poll()
                        if scrolled:
                            wheel_until = now + .070
                        if scrolled or (probe and pulse.changed(now)):
                            if earliest - now > .032:
                                self._closed.wait(earliest - now)
                            elif earliest > now:
                                time.sleep(earliest - now)
                            break
                        time.sleep(min(.008 if check_wheel else .013, deadline - now))
                elif period < .033:
                    # Python's short waitable timer avoids rounding these presets
                    # up to a full Windows scheduler tick. At most 32 ms to close.
                    time.sleep(delay)
                else:
                    self._closed.wait(delay)
        finally:
            if wheel:
                wheel.close()
            self._close_capture(capture)

    def _ocr_loop(self) -> None:
        def partition(rows):
            nonlocal learned
            units = self._columns
            if session.pair != DEFAULT_PAIR:
                return rows, False
            if not job.partial:
                units.learn(frame, rows, self._lookup, first=not learned)
                learned = True
            current = self._frame[3] if self._frame else frame
            changed = units.refresh(current, self._lookup) if units.columns else False
            return units.separate(rows, self._lookup, job.top), changed

        def progress(rows, done, total):
            with self._lock:
                if not self._valid(token) or view is not self._view:
                    return False
                rows, units_changed = partition(rows)
                if not view.accepts_progress(job):
                    # A late OCR row is never shown here. The column
                    # templates were re-located on the current frame.
                    if units_changed:
                        self._mailbox["lines"] = (token, self._current_translations())
                    return False
                if self._view.preview(job, rows) or units_changed:
                    self._detected = self._visible_rows()
                    self._queue_visible(token, captured_at)
                    self._mailbox["lines"] = (token, self._current_translations())
                    self._lock.notify_all()
                self._mailbox["status"] = (token, f"正在识别网页和画面文字… {done} / {total}")
                return True

        def recognize(engine, frame):
            meters.clear()  # also discard an unsuccessful accelerator attempt
            if isinstance(job, VideoScan):
                if job.fast and type(engine) is OCRService:
                    from .video_ocr import read_caption
                    return read_caption(engine, frame, session.pair[0], session.video.enhance,
                                        fast=True, focus=job.focus, known=job.known,
                                        original=source_frame, top=job.top, retry=job.retry,
                                        baseline=job.baseline)
                return engine(frame)
            if self._native_ocr and type(engine) is OCRService and known_units:
                return engine.read_frame(frame, None if job.partial else progress,
                                         meters=meters, units=known_units)
            if self._native_ocr and not job.partial and hasattr(engine, "read_frame"):
                if type(engine) is OCRService:
                    return engine.read_frame(frame, progress, meters=meters)
                return engine.read_frame(frame, progress)
            return engine(frame)

        def create(device, key):
            source, workers = key
            ocr = self._ocr_factory(device, source)
            if self._native_ocr and workers is not None and device.kind == "cpu":
                ocr.workers = workers
            return ocr

        model = ModelSlot("ocr", create, recognize,
                          session_key=lambda s: (s.pair[0], s.group_plan.workers))
        last_serial = -1
        last_token = -1
        last_scan = 0.0
        while not self._closed.is_set():
            with self._lock:
                self._lock.wait_for(lambda: self._closed.is_set() or model.needs_release(self._session) or
                                    (self._session is not None and self._frame is not None
                                     and self._frame[1] != last_serial), timeout=0.25)
                if self._closed.is_set():
                    break
                session, item = self._session, self._frame
            if model.needs_release(session):
                model.release()
            if session is None or item is None:
                continue
            token, serial, captured_at, frame = item
            if token != session.token or serial == last_serial:
                continue
            with self._lock:
                if not self._valid(token) or item is not self._frame:
                    continue
                view = self._view
                interval = self._cadence.recovery_ms if view.recovery_pending else self._cadence.interval_ms
                if isinstance(view, VideoViewport) and self._cadence.automatic:
                    interval = min(interval, 44 if view.urgent else 80)
                wait = interval / 1000 - (time.monotonic() - last_scan)
                if token == last_token and wait > 0:
                    self._lock.wait(timeout=wait)
                    continue
                last_serial = serial
                if (view.dirty and self._counter_ref is view.image and not view.moving and not view.recovery_pending
                        and self._visual.only_counters(view.image, time.monotonic())):
                    # Leave dirty set so an unmoving new label is rechecked too.
                    self._metrics["counter_skips"] = self._metrics.get("counter_skips", 0) + 1
                    continue
                following = self._view.moving
                job = self._view.plan(time.monotonic())
                if job is None:
                    if following and not self._view.moving:
                        self._mailbox["status"] = (token, "实时识别中")
                    continue
                self._pending_report = None
                self._scan_token = token
                source_frame = frame if isinstance(job, VideoScan) else None
                known_units = ()
                if self._columns.lines and not getattr(self._lookup, "custom_numbers", False):
                    known_units = tuple(replace(line.box, y=line.box.y-job.top)
                                        for line in self._columns.lines
                                        if job.top <= line.box.y and line.box.bottom <= job.bottom)
                initial_cache = frozenset(self._cache)
                if job.partial:
                    self._mailbox["status"] = (token, "正在识别新内容…")
                elif not self._detected and last_token == token:
                    self._mailbox["status"] = (token, "正在识别画面…")
            last_token = token
            last_scan = time.monotonic()
            meters = []
            learned = False
            try:
                with self._device_guard(session.devices.ocr):
                    if not self._valid(token):
                        continue
                    lines = model.run(session, _bgr(frame[job.top:job.bottom]))
                elapsed = (time.monotonic() - last_scan) * 1000
                with self._lock:
                    if self._scan_token == token:
                        self._scan_token = None
                    if not self._valid(token) or view is not self._view:
                        continue
                    if isinstance(job, VideoScan):
                        units_changed = False
                        current = self._frame[3] if self._frame else frame
                        accepted = view.accept_video(job, lines, frame, current)
                    else:
                        original = lines
                        lines, units_changed = partition(lines)
                        if not job.partial and self._columns.lines and view.accepts_progress(job):
                            self._columns.remember(job.image, view.scale, original, meters, time.monotonic())
                        accepted = view.commit(job, lines)
                    if not accepted:
                        if units_changed:
                            self._mailbox["lines"] = (token, self._current_translations())
                        continue
                    self._detected = lines = self._visible_rows()
                    if not isinstance(job, VideoScan) and not job.partial and job.image is view.image and job.generation == view.generation:
                        self._visual.remember(job.image, view.lines, self._protected, view.scale,
                                              time.monotonic(), meters=meters)
                        self._counter_ref = view.image if self._protected or meters else None
                    missing = self._queue_visible(token, captured_at)
                    if lines and job.generation == self._view.generation:
                        fresh = sum(row.text not in initial_cache and i not in self._row_translations
                                    for i, row in enumerate(lines))
                        self._pending_report = (serial, captured_at, job.partial, fresh >= .75 * len(lines))
                    self._cadence.record_ocr(elapsed)
                    self._metrics.update(model.metrics(), ocr_ms=round(elapsed, 1),
                                         lines=len(lines)+len(self._columns.lines), units=len(self._columns.lines),
                                         interval_ms=self._cadence.interval_ms,
                                         translation_cached=bool(lines) and not missing,
                                         cache_hits=sum(i in self._row_translations or row.text in self._cache
                                                        for i, row in enumerate(lines)),
                                         latency_ms=round((time.monotonic() - captured_at) * 1000, 1))
                    self._mailbox["lines"] = (token, self._current_translations())
                    self._publish_stats(token)
                    self._mailbox["status"] = (token, "正在翻译…" if missing else "实时识别中")
                    self._lock.notify_all()
            except Exception as exc:
                model.release()
                self._fail(token, "文字识别", exc)

    def _publish_stats(self, token):
        """Report whole-frame latency once, never one sample per translated batch."""
        report = dict(self._metrics)
        if self._pending_report and all(row.text in self._cache or i in self._row_translations
                                        for i, row in enumerate(self._detected)):
            serial, started, partial, fresh = self._pending_report
            self._pending_report = None
            report["completed_scan"] = {
                "id": serial, "rows": len(self._detected), "fresh": fresh, "partial": partial,
                "chars": sum(len(line.text) for line in self._detected),
                "ms": max(.01, (time.monotonic() - started) * 1000),
            }
        self._mailbox["stats"] = (token, report)

    def _visible_rows(self):
        # Keep unmerged rows in Viewport for pixel tracking and to undo a
        # joined label immediately when the user disables or corrects a term.
        rows = self._columns.separate(self._view.lines, self._lookup)
        # Keep protected data as visual landmarks. Leaving the original
        # pixels exposed also means a live number cannot be painted stale.
        self._protected = []
        visible = []
        for row in rows:
            rule = classify(row.text, self._pair)
            if rule and rule.skip and not (self._lookup and self._lookup(row.text)):
                self._protected.append(row)
            else:
                visible.append(row)
        rows = visible
        if (isinstance(self._view,VideoViewport) and self._session and self._pair[0]=="en"
                and self._session.video.scene != "game"):
            rows = join_caption_lines(rows,self._lookup)
        if self._pair == DEFAULT_PAIR and self._lookup and len(rows) > 1:
            from .context import join_browser_labels
            return join_browser_labels(rows, self._lookup)
        return rows

    def _queue_visible(self, token, captured_at):
        cache = self._cache
        missing = [line.text for line in self._detected if line.text not in cache]
        if missing:
            missing = list(dict.fromkeys(missing))
            if self._lookup:
                unresolved = []
                for text in missing:
                    value = self._lookup(text)
                    if value is None:
                        unresolved.append(text)
                    else:
                        self._overrides[text] = None
                        cache[text] = value
                self._trim_cache()
                missing = unresolved
        # Reevaluate when OCR, scrolling or a settings edit changes the visible
        # rows. Different occurrences of one string may have different meanings.
        engine = self._english_context if self._pair == DEFAULT_PAIR else None
        resolved = engine.resolve(self._detected) if engine is not None and self._detected else {}
        if resolved:
            blocked = getattr(self._lookup, "blocked", None)
            if self._overrides or blocked:
                resolved = {i: value for i, value in resolved.items()
                            if (text := self._detected[i].text) not in self._overrides
                            and not (blocked and blocked(text))}
            if missing:
                missing = list(dict.fromkeys(row.text for i, row in enumerate(self._detected)
                                             if i not in resolved and row.text not in cache))
        self._row_translations = resolved
        self._templates = {}
        if missing:
            # Templates are local to the visible rows. Only their real language
            # fragments enter the shared model queue, never every new number.
            for i, row in enumerate(self._detected):
                if i in resolved or row.text in cache:
                    continue
                rule = classify(row.text, self._pair)
                if rule and not rule.skip:
                    self._templates[i] = rule
            if self._templates:
                missing = self._resolve_templates()
                self._trim_cache()
        self._translation_task = (token, captured_at, missing) if missing else None
        return missing

    def _resolve_templates(self):
        missing = {}
        for i, row in enumerate(self._detected):
            if i in self._row_translations or row.text in self._cache:
                continue
            rule = self._templates.get(i)
            if not rule:
                missing[row.text] = None
                continue
            values = []
            for part in rule.parts:
                if part not in self._cache and self._lookup:
                    value = self._lookup(part)
                    if value is not None:
                        self._overrides[part] = None
                        self._cache[part] = value
                if part in self._cache:
                    values.append(self._cache[part])
                else:
                    missing[part] = None
            if len(values) == len(rule.parts):
                self._row_translations[i] = rule.render(tuple(values))
        return list(missing)

    def _trim_cache(self):
        if len(self._cache) <= 2000:
            return
        # A page can contain a mixture of older model results and newly
        # matched terms. Keep visible rows from vanishing at the eviction edge.
        for row in self._detected:
            if row.text in self._cache:
                self._cache.move_to_end(row.text)
        for rule in self._templates.values():
            for part in rule.parts:
                if part in self._cache:
                    self._cache.move_to_end(part)
        while len(self._cache) > 2000:
            key, _ = self._cache.popitem(last=False)
            self._overrides.pop(key, None)

    def _current_translations(self) -> list[TranslatedLine]:
        # Preserve every original text box, even before its translation arrives.
        # Layout needs these obstacles to avoid painting a cached translation
        # over a different source line which is still being translated.
        resolved = self._row_translations
        lines = [TranslatedLine(line.text, resolved[i] if i in resolved else self._cache.get(line.text, ""),
                                line.box) for i, line in enumerate(self._detected)]
        return self._columns.append(lines)

    def _translate_loop(self) -> None:
        def create(device, key):
            pair, threads, parallel, groups = key
            kwargs = {"threads": threads} if threads is not None and device.kind == "cpu" else {}
            if parallel and device.kind == "cpu":
                kwargs["parallel"] = True
            if groups and device.kind == "cpu":
                kwargs["groups"] = groups
            return self._translator_factory(device, pair, **kwargs)

        model = ModelSlot("translate", create,
                          lambda engine, texts: engine.translate(texts),
                          session_key=lambda s: (s.pair, s.threads, s.parallel, s.group_plan.groups))
        def can_preload():
            # CUDA context creation can take seconds on a cold start. Overlap
            # it with OCR startup once, on this translator's own worker.
            s = self._session
            return (self._native_translation and s is not None and not s.gpu_only and s.pair == DEFAULT_PAIR
                    and s.devices.translate.kind == "cuda" and model.requested is None)

        while not self._closed.is_set():
            with self._lock:
                self._lock.wait_for(lambda: self._closed.is_set() or model.needs_release(self._session) or
                                    can_preload() or
                                    (self._session is not None and self._translation_task is not None))
                if self._closed.is_set():
                    break
                session = self._session
                task = self._translation_task
                preload = can_preload()
            if model.needs_release(session):
                model.release()
            if preload and task is None and self._valid(session.token):
                try:
                    model.prepare(session)
                except Exception as exc:
                    model.release()
                    self._fail(session.token, "翻译模型加载", exc)
                continue
            if task is None or session is None:
                continue
            token, captured_at, texts = task
            started = time.monotonic()
            try:
                with self._lock:
                    if not self._valid(token) or task is not self._translation_task:
                        continue
                    self._translation_task = None
                    texts = [text for text in texts if text not in self._cache]
                    lookup_at_start = self._lookup
                    engine = self._english_context if session.pair == DEFAULT_PAIR else None
                    # Small batches allow fresh subtitles to supersede a dense
                    # menu without waiting for every menu item to translate.
                    limit = 1 if session.video.external else 8
                    if len(texts) > limit:
                        self._translation_task = (token, captured_at, texts[limit:])
                        texts = texts[:limit]
                if not texts:
                    continue
                with self._device_guard(session.devices.translate):
                    if not self._valid(token):
                        continue
                    if engine is not None:
                        translations = engine.translate(texts, lambda batch: model.run(session, batch))
                    else:
                        translations = model.run(session, texts)
                if len(translations) != len(texts):
                    raise RuntimeError("翻译引擎返回的结果数量与输入不一致")
                with self._lock:
                    # A device switch invalidates both pending work and its cache.
                    if not self._valid(token):
                        continue
                    affected = (_changed_names(engine, self._english_context)
                                if session.pair == DEFAULT_PAIR else None)
                    for source, translation in zip(texts, translations):
                        if affected and affected(source):
                            # The edited terms already requeued the current page.
                            continue
                        # An edit may have arrived while the model ran, even
                        # for a line which has since scrolled offscreen.
                        corrected = (self._lookup(source) if self._lookup
                                     and self._lookup is not lookup_at_start else None)
                        if corrected is not None:
                            self._overrides[source] = str(translation)
                        self._cache[source] = corrected if corrected is not None else str(translation)
                        self._cache.move_to_end(source)
                    if self._templates:
                        self._resolve_templates()
                    self._trim_cache()
                    duration = (time.monotonic() - started) * 1000
                    self._cadence.record_translation(duration)
                    self._metrics.update(model.metrics() if model.device is not None else {},
                                         interval_ms=self._cadence.interval_ms,
                                         translation_cached=False,
                                         translate_ms=round(duration, 1),
                                         latency_ms=round((time.monotonic() - captured_at) * 1000, 1))
                    self._mailbox["lines"] = (token, self._current_translations())
                    self._publish_stats(token)
                    if not session.video.external:
                        self._mailbox["status"] = (token, "实时识别中")
            except Exception as exc:
                model.release()
                self._fail(token, "本地翻译", exc)
        model.release()
