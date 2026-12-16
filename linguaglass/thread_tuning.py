"""Benchmark CPU translation of fixed local sentences, in a separate process."""
from __future__ import annotations

import logging
from statistics import median
from time import perf_counter

from .cpu_runtime import available_threads
from .languages import DEFAULT_PAIR, validate_pair
from .translation import LocalTranslator


_SAMPLES = ("Open the door.", "The river is nearby.")
_ROUNDS = 3
_TIE_MARGIN = .05


def _candidates(count: int) -> list[int]:
    """Cover small and larger CPUs without trying every possible worker count."""
    limit = max(1, min(12, count * 3 // 4))
    return [n for n in (1, 2, 3, 4, 6, 8, 12) if n <= limit]


def _measure(pair: tuple[str, str], threads: int) -> tuple[float, str]:
    # Only one model lives at a time, including when benchmarking M2M-100.
    model = LocalTranslator(device="cpu", source=pair[0], target=pair[1],
                            cache_size=0, threads=threads)
    model.translate(list(_SAMPLES))  # Exclude loading and initial kernel setup.
    if model.device != "cpu" or model.threads != threads:
        raise RuntimeError("实际使用的 CPU 线程数与测速请求不符")
    backend = model.backend
    timings = []
    for _ in range(_ROUNDS):
        before = model.translated_lines
        start = perf_counter()
        output = model.translate(list(_SAMPLES))
        elapsed = (perf_counter() - start) * 1000
        if (len(output) != len(_SAMPLES) or any(not text.strip() for text in output)
                or model.cache_hits or model.translated_lines - before != len(_SAMPLES)
                or model.backend != backend or elapsed <= 0):
            raise RuntimeError("测速未能完成同一引擎的无缓存翻译")
        timings.append(elapsed)
    return median(timings), backend


def tune_threads(source: str, target: str) -> dict:
    """Return the least costly thread count within 5% of the best median.

    Both model families see the same English input. All multilingual directions
    share one M2M-100 engine, measured with English to French as representative.
    No capture, settings or user text are accessed.
    """
    pair = validate_pair(source, target)
    benchmark = DEFAULT_PAIR if pair == DEFAULT_PAIR else ("en", "fr")
    results = {}
    for count in _candidates(available_threads()):
        try:
            results[count] = _measure(benchmark, count)
        except MemoryError:
            break
        except (OSError, ImportError, RuntimeError, ValueError) as exc:
            logging.getLogger(__name__).warning("Skipping CPU benchmark at %s threads (%s)",
                                                count, type(exc).__name__)
    if not results:
        raise RuntimeError("CPU 线程测速失败，请使用默认线程数或手动设置。")
    fastest = min(ms for ms, _ in results.values())
    chosen = min(n for n, (ms, _) in results.items() if ms <= fastest * (1 + _TIE_MARGIN))
    return {"threads": chosen, "scores": {str(n): round(ms, 2) for n, (ms, _) in results.items()},
            "backend": results[chosen][1]}
