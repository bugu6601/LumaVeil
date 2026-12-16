"""Shared CTranslate2 CPU policy for the small and multilingual translators."""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import sysconfig
from typing import Callable

from .windows_version import MIN_BUILD, windows_build


log = logging.getLogger(__name__)


def ensure_ct2_compatible() -> None:
    """Reject processors missing the minimum ISA before importing native CT2."""
    if sys.platform != "win32" or sysconfig.get_platform() != "win-amd64":
        return
    # Windows supports querying PF_SSE4_1_INSTRUCTIONS_AVAILABLE from 19041.
    if windows_build(sys.getwindowsversion()) < MIN_BUILD:
        return
    if not ctypes.WinDLL("kernel32").IsProcessorFeaturePresent(37):
        raise RuntimeError("未检测到 SSE4.1 指令集，无法使用当前 CTranslate2 翻译引擎。")


def _windows_affinity_count() -> int:
    """Respect launchers that restrict the process to a subset of the CPU."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    mask_ptr = ctypes.POINTER(ctypes.c_size_t)
    kernel.GetProcessAffinityMask.argtypes = [ctypes.c_void_p, mask_ptr, mask_ptr]
    process, system = ctypes.c_size_t(), ctypes.c_size_t()
    if kernel.GetProcessAffinityMask(kernel.GetCurrentProcess(),
                                     ctypes.byref(process), ctypes.byref(system)):
        return process.value.bit_count()
    return 0


def available_threads() -> int:
    """Logical CPUs currently available to this process, up to one 64-CPU group."""
    count = getattr(os, "process_cpu_count", os.cpu_count)() or os.cpu_count() or 1
    if sys.platform == "win32":
        try:
            available = _windows_affinity_count()
            if available:
                count = min(count, available)
        except (OSError, AttributeError):
            pass
    return min(64, max(1, count))


def cpu_threads(threads: int | None = None) -> int:
    """Clamp a saved choice to the current affinity; default leaves room for OCR."""
    count = available_threads()
    if threads is None:
        return min(4, max(1, count // 2))
    if type(threads) is not int or threads < 1:
        raise ValueError("CPU 翻译线程数必须是正整数")
    return min(threads, count)


class CpuTranslator:
    """One synchronous engine per worker, retrying at most once in FP32.

    The factory accepts (precision, threads). It must open model files afresh,
    so retaining it for a potential retry does not pin the weights twice.
    """

    def __init__(self, ctranslate2, factory: Callable, *, threads: int | None = None):
        self.threads = cpu_threads(threads)
        self._retry = None
        try:
            use_int8 = "int8" in ctranslate2.get_supported_compute_types("cpu")
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
            log.warning("CPU precision probe failed (%s), using FP32", type(exc).__name__)
            use_int8 = False

        if use_int8:
            try:
                self._engine = factory("int8", self.threads)
            except (RuntimeError, ValueError, OSError) as exc:
                log.warning("CPU INT8 load failed (%s), using FP32", type(exc).__name__)
            else:
                self._retry = factory
                return
        self._engine = factory("float32", self.threads)

    @property
    def device(self):
        return self._engine.device

    @property
    def device_index(self):
        return self._engine.device_index

    @property
    def compute_type(self):
        return self._engine.compute_type

    def translate_batch(self, *args, **kwargs):
        if self._engine is None:
            raise RuntimeError("CPU 翻译模型未能加载，请重新选择设备。")
        try:
            return self._engine.translate_batch(*args, **kwargs)
        except (RuntimeError, ValueError, OSError) as exc:
            if self._retry is None:
                raise
            log.warning("CPU INT8 inference failed (%s), retrying in FP32", type(exc).__name__)

        # Exit the exception handler and release the old engine before reading
        # the potentially much larger FP32 weights on a low-memory machine.
        factory, self._retry = self._retry, None
        self._engine = None
        self._engine = factory("float32", self.threads)
        return self._engine.translate_batch(*args, **kwargs)
