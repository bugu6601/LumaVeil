"""Compare warmed CPU translation latency from synthetic OCR rows to ready lines.

Run from the checkout, optionally selecting an older project with --baseline.
No desktop, user preferences, GPU selection or OCR engine are involved.
"""
import argparse
import json
import statistics
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PAIR = ("en", "zh")
NORMAL = ("We stopped at the harbor for lunch.", "The road leads to an old tower.")
MIXED = NORMAL + ("20.6 GB (4.0 GB)",)


def traces():
    # End each run with a revisit, without clearing caches between frames.
    numbers = (180, 181, 182, 183, 184, 180)
    return {
        "meters": [(f"{n / 10:.1f} MB", f"{3 + n % 10 / 100:.2f} GHz", f"CPU {n % 100}%")
                   for n in numbers],
        "labels": [(f"Memory {n / 10:.1f} GB", f"Download speed {n} MB/s") for n in numbers],
        "counts": [(f"{n} hamburgers",) for n in (50, 48, 60, 52, 55, 50)],
        "events": [(f"Obtained {item}", f"Welcome, {name}") for item, name in (
            ("Iron", "Alice"), ("Gold", "Bob"), ("Iron", "Charlie"), ("Iron", "Alice"))],
    }


def summarize(frames, *, independent):
    def duplicates(field):
        rows = [s for frame in frames for s in frame[field]]
        return len(rows) - len(set(rows)) if not independent else 0

    return {
        "reset_result_caches": "before each frame" if independent else "before trace",
        "median_ms": round(statistics.median(f["ms"] for f in frames), 4),
        "input_rows": sum(len(f["input"]) for f in frames),
        "repeated_input_rows": duplicates("input"),
        "model_calls": sum(f["model_calls"] for f in frames),
        "model_rows": sum(len(f["model_input"]) for f in frames),
        "repeated_model_rows": duplicates("model_input"),
        "translated_rows": sum(f["translated_rows"] for f in frames),
        "frames": frames,
    }


def measure(project, repeats):
    # Keep the selected version read-only, including its imported modules.
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(project))
    from PySide6.QtCore import QCoreApplication
    import linguaglass
    if Path(linguaglass.__file__).resolve().parent != project / "linguaglass":
        raise RuntimeError("Loaded the wrong project")
    from linguaglass.glossary import BUILTINS, builtin_group
    from linguaglass.lexicons import ActiveLexicon
    from linguaglass.pipeline import Pipeline
    from linguaglass.translation import LocalTranslator
    from linguaglass.types import Box, CaptureRegion, OCRLine

    app = QCoreApplication.instance() or QCoreApplication([])
    lex = ActiveLexicon(None)
    entries = {s: t for s, t in lex.select(PAIR, set()).items()
               if not builtin_group((PAIR, s.casefold()))}
    if lex.error:
        raise RuntimeError(lex.error)
    entries.update({t.source: t.target for t in BUILTINS.values()})
    phrases = lex.phrases | {t.source for t in BUILTINS.values() if t.daily}
    instances = []
    calls = []

    class Counted(LocalTranslator):
        def __init__(self):
            super().__init__(device="cpu", threads=2)
            instances.append(self)

        def translate(self, texts):
            before = self.translated_lines
            outputs = super().translate(texts)
            calls.append((tuple(texts), self.translated_lines - before))
            return outputs

    class Synthetic(Pipeline):
        def _capture_loop(self):
            pass

        def _ocr_loop(self):
            pass

        def _publish_stats(self, token):
            super()._publish_stats(token)
            self._lock.notify_all()

        def reset_results(self):
            with self._lock:
                self._cache.clear()
                self._overrides.clear()
                model = instances[0]
                (model._onnx or model)._cache.clear()

        def offer(self, texts):
            def ready():
                return "error" in self._mailbox or (
                    "lines" in self._mailbox and all(r.text for r in self._mailbox["lines"][1]))

            rows = [OCRLine(s, Box(30, 20 + i * 38, 620, 30)) for i, s in enumerate(texts)]
            with self._lock:
                calls.clear()
                self._mailbox.clear()
                self._view.lines = rows
                start = time.perf_counter()
                self._detected = self._visible_rows()
                missing = self._queue_visible(self._token, start)
                resolved = self._current_translations()
                if missing:
                    self._lock.notify_all()
                    if not self._lock.wait_for(ready, timeout=15):
                        raise TimeoutError(texts)
                    if "error" in self._mailbox:
                        raise RuntimeError(self._mailbox["error"])
                    resolved = self._mailbox["lines"][1]
                elapsed = (time.perf_counter() - start) * 1000
                if not all(r.text for r in resolved):
                    raise RuntimeError(f"Incomplete frame: {texts}")
                if texts in (NORMAL, MIXED) and tuple(r.source for r in resolved[:2]) != NORMAL:
                    raise RuntimeError("Missing normal sentence")
                return {
                    "ms": round(elapsed, 4),
                    "input": texts,
                    "output": [(r.source, r.text) for r in resolved],
                    "model_calls": len(calls),
                    "model_input": [s for batch, _ in calls for s in batch],
                    "translated_rows": sum(n for _, n in calls),
                }

    pipe = Synthetic(capture_factory=lambda: None, ocr_factory=lambda: None, translator_factory=Counted)
    pipe._timer.stop()
    try:
        pipe.set_glossary(PAIR, entries, phrases=phrases, context=True)
        pipe.start(CaptureRegion(0, 0, 960, 540), threads=2)
        warm = pipe.offer(("The lamps by the hillside are still shining.",))
        if warm["translated_rows"] < 1 or len(instances) != 1 or instances[0].threads != 2:
            raise RuntimeError("Expected a warmed two-thread CPU model")
        independent = {"normal": [], "mixed": []}
        order = (("normal", NORMAL), ("mixed", MIXED))
        for trial in range(repeats):
            for name, texts in (order if trial % 2 == 0 else order[::-1]):
                pipe.reset_results()
                independent[name].append(pipe.offer(texts))
        cases = {name: summarize(frames, independent=True) for name, frames in independent.items()}
        for name, trace in traces().items():
            pipe.reset_results()
            cases[name] = summarize([pipe.offer(frame) for frame in trace], independent=False)
        return {
            "version": linguaglass.__version__, "backend": instances[0].backend,
            "terms": len(entries), "pair": PAIR, "context": True,
            "scope": "Synthetic OCR rows to ready lines, warmed model, no capture/OCR/painting.",
            "counts": ("Totals per case. Calls and model rows count LocalTranslator.translate inputs. "
                       "Translated rows count uncached inference. Repeats count exact duplicates "
                       "between result-cache resets."),
            "cases": cases,
        }
    finally:
        pipe.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=ROOT, help="alternative project root")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--repeats", type=int, default=5, help="independent normal and mixed trials")
    args = parser.parse_args()
    project = args.baseline.resolve()
    if not (project / "linguaglass" / "pipeline.py").is_file() or args.repeats < 1:
        parser.error("A valid project and positive trial count are required")
    if args.report:
        report = args.report.resolve()
        if "backups" in (part.casefold() for part in report.parts) or report.suffix != ".json":
            parser.error("Choose a .json report outside backups")
    results = measure(project, args.repeats)
    print(results["version"], results["backend"], results["terms"], "terms")
    for name, case in results["cases"].items():
        print(name, case["median_ms"], "ms,", case["model_calls"], "model calls,",
              case["translated_rows"], "inferred rows,", case["repeated_model_rows"], "repeats")
    if args.report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
