"""Compare native CT2 batching and independently scheduled CPU groups."""
from contextlib import closing
import logging
from math import isfinite
from statistics import median
from time import perf_counter

from .cpu_runtime import cpu_threads
from .group_translation import GroupTranslator
from .ocr_decode import is_source_candidate
from .translation import LocalTranslator

_ROWS = (
    "The northern gate is locked.",
    "Please wait for the next train.",
    "The library is closed on Sundays.",
    "Find the key near the river.",
    "We will return tomorrow morning.",
    "Click here to continue.",
    "The shop opens at nine.",
    "Where is the bus station?",
)


def _timed(model, matches):
    durations = []
    for _ in range(4):
        before = model.translated_lines
        start = perf_counter()
        rows = model.translate(list(_ROWS))
        elapsed = (perf_counter() - start) * 1000
        if (not matches() or model.device != "cpu"
                or model.cache_hits or model.translated_lines - before != len(_ROWS)
                or len(rows) != len(_ROWS) or len(set(rows)) != len(_ROWS)
                or not all(is_source_candidate(text, "zh") for text in rows)
                or elapsed <= 0 or not isfinite(elapsed)):
            raise RuntimeError("无法验证当前 CPU 分组的翻译结果。")
        durations.append(elapsed)
    return median(durations[1:])


def _measure(threads: int, parallel: bool):
    model = LocalTranslator(device="cpu", source="en", target="zh", cache_size=0,
                            threads=threads, parallel=parallel)
    return _timed(model, lambda: model.parallel == parallel and model.threads == threads)


def _measure_groups(groups):
    with closing(GroupTranslator("en", "zh", groups, cache_size=0)) as model:
        return _timed(model, lambda: model.active_groups == model.last_used_groups == groups)


def tune_batches(threads: int) -> dict:
    """Do not use the two-group path without a measured 10% latency reduction."""
    if cpu_threads(threads) != threads or threads < 2 or threads % 2:
        raise ValueError("双组测速需要至少两个可用线程，且总数应为偶数。")
    single = _measure(threads, False)
    dual = _measure(threads, True)
    return {"parallel": dual <= .9 * single,
            "single_ms": round(single, 3), "dual_ms": round(dual, 3)}


def tune_groups(threads: int) -> dict:
    """Compare one CPU budget. An invalid baseline cannot support a speedup claim."""
    if cpu_threads(threads) != threads or threads < 2:
        raise ValueError("分组测速需要至少两个可用线程。")
    single = _measure(threads, False)
    dual = None
    scores = {}
    for count in range(2, min(threads, 4) + 1):
        base, extra = divmod(threads, count)
        groups = tuple(base + (i < extra) for i in range(count))
        try:
            if count == 2 and not extra:
                dual = _measure(threads, True)
            else:
                elapsed = _measure_groups(groups)
                scores["+".join(map(str, groups))] = round(elapsed, 3)
        except (OSError, ImportError, RuntimeError, ValueError, TypeError, MemoryError) as exc:
            logging.getLogger(__name__).warning("Skipping CPU groups %s (%s)",
                                                groups, type(exc).__name__)
    return {"single_ms": round(single, 3), "parallel": dual is not None and dual <= .9 * single,
            "dual_ms": round(dual, 3) if dual is not None else None, "group_scores": scores}
