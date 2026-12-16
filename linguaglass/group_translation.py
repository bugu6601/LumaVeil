"""Manual CPU groups. Each active worker owns one synchronous translator."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import ctypes
import logging
import os
from queue import Empty, SimpleQueue
import sys
import threading
import time

from .cpu_runtime import available_threads
from .languages import DEFAULT_PAIR, validate_pair
from .translation import LocalTranslator, default_model_dir


_MIB = 1024 * 1024
_RESERVE = 768 * _MIB
_IDLE_SECONDS = 30
_log = logging.getLogger(__name__)


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                ("physical", ctypes.c_uint64), ("free", ctypes.c_uint64),
                ("commit", ctypes.c_uint64), ("uncommitted", ctypes.c_uint64),
                ("remaining", ctypes.c_uint64 * 3)]


def _available_bytes():
    """Windows can exhaust the commit limit even with physical RAM left."""
    try:
        if sys.platform != "win32":
            return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")

        status = _MemoryStatus()
        status.length = ctypes.sizeof(status)
        if ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(status)):
            return min(status.free, status.uncommitted)
    except (AttributeError, OSError, ValueError):
        pass
    return None


def _load_budget(pair):
    # Allow for the Python file buffer, a native copy and FP32 expansion of
    # INT8 weights. Check before each load so two cold loads never overlap.
    root = default_model_dir()
    weights = (root / "model/model.bin" if pair == DEFAULT_PAIR
               else root.parent / "m2m100/model.bin")
    try:
        size = weights.stat().st_size
    except OSError:
        size = (96 if pair == DEFAULT_PAIR else 512) * _MIB
    return _RESERVE + 6 * size


def _translate(model, batch):
    values = model.translate(batch)
    if len(values) != len(batch) or any(not value.strip() for value in values):
        raise RuntimeError("CPU 翻译分组返回的结果不完整。")
    return dict(zip(batch, values))


def _failure(exc):
    _log.warning("CPU group failed (%s)", type(exc).__name__)
    return "内存不足" if isinstance(exc, MemoryError) else "分组翻译失败"


def _drain(model, batch, pending):
    """Reserve a first batch per group, then let faster groups take more."""
    done = {}
    while True:
        try:
            done.update(_translate(model, batch))
        except Exception as exc:
            # Never retain a traceback pointing at a failed native model.
            return done, _failure(exc)
        try:
            batch = pending.get_nowait()
        except Empty:
            return done, ""


class GroupTranslator:
    device = "cpu"
    device_index = 0

    def __init__(self, source, target, groups, *, cache_size=0):
        if (not isinstance(groups, tuple) or not 2 <= len(groups) <= 4
                or any(type(n) is not int or n < 1 for n in groups)):
            raise ValueError("请选择 2～4 组，每组线程数必须为正整数。")
        self.pair = validate_pair(source, target)
        limit = available_threads()
        self.active_groups = (min(groups[0], limit),)
        for count in groups[1:]:
            if sum(self.active_groups) + count > limit:
                break
            self.active_groups += (count,)
        self._reason = "可用线程不足" if groups != self.active_groups else ""
        self.last_used_groups = ()
        self._budget = _load_budget(self.pair)
        self._lock = threading.Lock()
        self._cache = OrderedDict()
        self._cache_size = max(0, int(cache_size))
        self.cache_hits = self.translated_lines = 0
        self._models = [self._load(self.active_groups[0])]
        self._pool = ThreadPoolExecutor(max_workers=len(self.active_groups),
                                        thread_name_prefix="yimu-translate")
        self._timer = None
        self._last_used = [0.] * len(self.active_groups)

    def _load(self, count):
        return LocalTranslator(source=self.pair[0], target=self.pair[1], device="cpu",
                               threads=count, cache_size=0)

    @property
    def backend(self):
        groups = self.active_groups
        description = (f"CPU · 最多 {len(groups)} 组 · {'+'.join(map(str, groups))} 线程"
                       f" · 本批 {len(self.last_used_groups)} 组")
        return description + (f" · {self._reason}，已降级" if self._reason else "")

    def _prepare(self, count):
        if len(self._models) > 1 and (_available_bytes() or 0) < _RESERVE:
            del self._models[1:]
            self.active_groups = self.active_groups[:1]
            self._reason = "可用内存不足"
        while len(self._models) < min(count, len(self.active_groups)):
            free = _available_bytes()
            if free is None or free < self._budget:
                self._reason = "无法确认可用内存" if free is None else "可用内存不足"
            else:
                try:
                    self._models.append(self._load(self.active_groups[len(self._models)]))
                    continue
                except Exception as exc:
                    _log.warning("CPU group load failed (%s)", type(exc).__name__)
                    self._reason = "内存不足" if isinstance(exc, MemoryError) else "分组加载失败"
            self.active_groups = self.active_groups[:len(self._models)]
            break

    def _schedule_release(self, delay=_IDLE_SECONDS):
        # One timer per active translator, never a new timer for every frame.
        self._timer = threading.Timer(delay, self._release_idle)
        self._timer.daemon = True
        self._timer.start()

    def _release_idle(self):
        with self._lock:
            self._timer = None
            now = time.monotonic()
            # Two busy groups should not keep the third and fourth alive.
            while len(self._models) > 1:
                remaining = self._last_used[len(self._models) - 1] + _IDLE_SECONDS - now
                if remaining > 0:
                    self._schedule_release(remaining)
                    break
                self._models.pop()

    def _serial(self, lines, used=1):
        while True:
            try:
                done = _translate(self._models[0], lines)
            except Exception as exc:
                if len(self._models) == 1:
                    raise
                self._reason = _failure(exc)
            else:
                self.last_used_groups = self.active_groups[:max(1, used)]
                return done
            # A previous dense frame may have left a healthy worker on hand.
            del self._models[0], self._last_used[0]
            self.active_groups = self.active_groups[1:]
            used -= 1

    def _run(self, lines):
        self._prepare(len(lines))
        count = min(len(lines), len(self._models))
        if count == 1:
            return self._serial(lines)

        # Start long rows first. Keep short two-row CT2 batches on dense
        # pages without splitting a sentence or pinning a screen area.
        lines = sorted(lines, key=len, reverse=True)
        size = 2 if len(lines) >= 2 * count else 1
        batches = [lines[i:i + size] for i in range(0, len(lines), size)]
        pending = SimpleQueue()
        for batch in batches[count:]:
            pending.put(batch)
        futures = [self._pool.submit(_drain, self._models[i], batches[i], pending)
                   for i in range(count)]
        done = {}
        failed = []
        for i, future in enumerate(futures):
            values, error = future.result()
            done.update(values)
            if error:
                failed.append(i)
                self._reason = error
        for i in reversed(failed):
            del self._models[i], self._last_used[i]
            self.active_groups = self.active_groups[:i] + self.active_groups[i + 1:]
        if not self._models:
            raise RuntimeError(f"所有 CPU 翻译分组均失败（{self._reason}）。")
        if failed:
            # Preserve all completed work, including that of the failed group.
            missing = [line for line in lines if line not in done]
            done.update(self._serial(missing, count - len(failed)))
        else:
            self.last_used_groups = self.active_groups[:count]
        if len(self._models) > 1:
            used = len(self.last_used_groups)
            self._last_used[:used] = [time.monotonic()] * used
            if self._timer is None:
                self._schedule_release()
        return done

    def translate(self, texts):
        with self._lock:
            if not self._models:
                raise RuntimeError("CPU 翻译分组已释放。")
            self.last_used_groups = ()
            keys = [" ".join(text.split()) for text in texts]
            resolved = {"": ""}
            for key in keys:
                if key in self._cache:
                    self.cache_hits += 1
                    self._cache.move_to_end(key)
                    resolved[key] = self._cache[key]
            missing = list(dict.fromkeys(key for key in keys if key not in resolved))
            if missing:
                resolved.update(self._run(missing))
                self.translated_lines += len(missing)
                if self._cache_size:
                    for key in missing:
                        self._cache[key] = resolved[key]
                        if len(self._cache) > self._cache_size:
                            self._cache.popitem(last=False)
            return [resolved[key] for key in keys]

    def close(self):
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._pool.shutdown(wait=True)
            self._models.clear()
            self._cache.clear()
