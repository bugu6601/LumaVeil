"""Compare local term/context handling on identical, synthetic OCR data. No desktop capture."""
from __future__ import annotations
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter_ns

from PySide6.QtCore import QCoreApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from linguaglass.glossary import BUILTINS
from linguaglass.languages import DEFAULT_PAIR
from linguaglass.lexicons import ActiveLexicon
from linguaglass.pipeline import Pipeline
from linguaglass.translation import LocalTranslator
from linguaglass.types import OCRLine, Box


def lines(items):
    return [OCRLine(t, Box(10, 30*i, 250, 21)) for i, t in enumerate(items)]


def measure():
    active = ActiveLexicon(None).select(DEFAULT_PAIR, set())
    terms = {k:v for k,v in active.items() if (DEFAULT_PAIR,k.casefold()) not in BUILTINS}
    terms.update({t.source:t.target for t in BUILTINS.values()})
    pipes = {"off": Pipeline(), "on": Pipeline()}
    for name, pipe in pipes.items():
        pipe._timer.stop()
        pipe.set_glossary(DEFAULT_PAIR, terms, context=name == "on")
    data = {"terms": len(terms), "ocr_included": False, "threads": 2, "rounds": 13}
    try:
        # Use new sentences in every iteration to avoid a prompt cache hit.
        pages = [lines(["Default browser", "Edge", "Chrome", "Browser extensions"] +
                       [f"Article {page} item {i} was posted today." for i in range(48)])
                 for page in range(400)]
        routing = {name: [] for name in pipes}
        for n, page in enumerate(pages):
            for name in (("off", "on") if n % 2 else ("on", "off")):
                pipe = pipes[name]
                pipe._detected = page
                start = perf_counter_ns()
                missing = pipe._queue_visible(1, 0)
                rendered = pipe._current_translations()
                routing[name].append((perf_counter_ns() - start) / 1e6)
                assert len(rendered) == 52
                assert ("Edge" in missing) == (name == "off")
        data["new_52_routing_ms"] = {k: round(median(v), 4) for k, v in routing.items()}
        data["new_52_routing_overhead_ms"] = round(median(routing["on"]) - median(routing["off"]), 4)
        engine = LocalTranslator(threads=2, cache_size=0)
        texts = ["Press Ctrl to open Microsoft Edge.", "Some content won't load in Google Chrome.",
                 "Try again after you have restarted the device.", "Remember to keep a copy of your receipt."]
        rows = lines(texts)
        engine.translate(texts)
        for name, pipe in pipes.items():
            pipe._detected = rows
        timings = {name: [] for name in pipes}
        for n in range(data["rounds"]):
            for name in (("off", "on") if n % 2 else ("on", "off")):
                pipe = pipes[name]
                pipe._cache.clear()
                start = perf_counter_ns()
                missing = pipe._queue_visible(1, 0)
                output = pipe._english_context.translate(missing, engine.translate)
                pipe._cache.update(zip(missing, output))
                rendered = pipe._current_translations()
                timings[name].append(round((perf_counter_ns() - start) / 1e6, 4))
                assert len(missing) == 4 and all(r.text for r in rendered)
                assert "微软 Edge 浏览器" in rendered[0].text and "谷歌浏览器" in rendered[1].text
        data["median_4_cpu_ms"] = {k: median(v) for k, v in timings.items()}
        data["samples_4_cpu_ms"] = timings
        data["sentences"] = texts
        data["translated"] = [t.text for t in rendered]
    finally:
        for pipe in pipes.values():
            pipe.shutdown()
    return data


if __name__ == "__main__":
    app = QCoreApplication([])
    payload = json.dumps(measure(), indent=2, ensure_ascii=False)
    (ROOT / "artifacts").mkdir(exist_ok=True)
    (ROOT / "artifacts/AB-speed.json").write_text(payload, encoding="utf8")
    print(payload)

