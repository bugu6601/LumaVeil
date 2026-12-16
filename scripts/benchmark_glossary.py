"""Time glossary routing with synthetic OCR results and a warmed English CPU model.

Run with the same flags before and after a change. No screen, settings or network.
Routing includes the visible translation list, not OCR, model startup or Qt rendering.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter_ns

from PySide6.QtCore import QCoreApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from linguaglass.languages import DEFAULT_PAIR
from linguaglass.pipeline import Pipeline
from linguaglass.types import Box, OCRLine


def rows(texts):
    return [OCRLine(text, Box(10, 20 * i, 320, 19), .999) for i, text in enumerate(texts)]


def set_terms(pipe, terms):
    if hasattr(pipe, "set_glossary"):
        pipe.set_glossary(DEFAULT_PAIR, terms)
    else:
        assert not terms


def route(pipe):
    missing = pipe._queue_visible(0, 0.)
    rendered = pipe._current_translations()
    return missing, rendered


def routing(pipe, text, terms, cached):
    pipe._cache.clear()
    set_terms(pipe, terms)
    pipe._detected = rows(text)
    if cached:
        pipe._cache.update((line, "测试") for line in text)
    missing, rendered = route(pipe)
    assert len(rendered) == len(text)
    values = []
    for _ in range(11):
        start = perf_counter_ns()
        for _ in range(1200):
            route(pipe)
        values.append((perf_counter_ns() - start) / 1200 / 1000)
    return dict(median_us=round(median(values), 3), inferred=len(missing))


def fresh(pipe, terms):
    pipe._cache.clear()
    set_terms(pipe, terms)
    sets = [rows([f"Page {page} chapter {i}." for i in range(52)]) for page in range(240)]
    values = []
    for _ in range(9):
        start = perf_counter_ns()
        for block in sets:
            pipe._detected = block
            missing, rendered = route(pipe)
            assert len(missing) == 52
        values.append((perf_counter_ns() - start) / len(sets) / 1000)
    return round(median(values), 3)


def cpu(pipe, terms, repeats):
    from linguaglass.translation import LocalTranslator
    engine = LocalTranslator(threads=2, cache_size=0)
    texts = ["Find the key.", "Open the door to continue.", "The northern gate is locked.",
             "Go back to the entrance."]
    engine.translate(texts)
    results = {}
    specs = {"none": {}, "miss": terms, "hit": dict(terms, **{t: "匹配" for t in texts})}
    if not terms:
        specs = {"none": {}}
    for i in range(repeats):
        keys = list(specs)
        if i % 2:
            keys.reverse()
        for key in keys:
            pipe._cache.clear()
            set_terms(pipe, specs[key])
            pipe._detected = rows(texts)
            begin = perf_counter_ns()
            missing = pipe._queue_visible(0, 0.)
            if missing:
                pipe._cache.update(zip(missing, engine.translate(missing)))
            rendered = pipe._current_translations()
            elapsed = (perf_counter_ns() - begin) / 1e6
            assert all(row.text for row in rendered)
            assert len(missing) == (0 if key == "hit" else len(texts))
            results.setdefault(key, []).append(round(elapsed, 4))
    return dict(threads=engine.threads, rows=len(texts),
                median_ms={k: median(v) for k, v in results.items()}, samples_ms=results)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--size", type=int, default=10000)
    parser.add_argument("--repeats", type=int, default=9)
    args = parser.parse_args()
    qt = QCoreApplication([])
    pipe = Pipeline()
    pipe._timer.stop()
    texts = [f"Chapter {i} of the new book." for i in range(52)]
    terms = ({f"test game {i}": f"测试游戏 {i}" for i in range(args.size)}
             if hasattr(pipe, "set_glossary") else {})
    data = {"terms": len(terms)}
    try:
        for key, entries in (("none", {}), ("miss", terms)):
            if key == "miss" and not terms:
                continue
            data[key] = {"cached_52": routing(pipe, texts, entries, True),
                         "new_52_us": fresh(pipe, entries)}
        if args.repeats:
            data["warm_cpu"] = cpu(pipe, terms, args.repeats)
    finally:
        pipe.shutdown()
    result = json.dumps(data, ensure_ascii=False, indent=2)
    args.output.write_text(result, encoding="utf-8")
    print(result)


if __name__ == "__main__":
    main()
