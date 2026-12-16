"""Compare sequential and bounded OCR on the same generated local pages."""
import argparse
import json
from pathlib import Path
import re
from statistics import median
import sys
from time import perf_counter

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from linguaglass.ocr import OCRService


def page(width, height, size, count, dark):
    canvas = Image.new("RGB", (width, height), "#222" if dark else "white")
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.truetype("arial.ttf", size)
    phrases = [f"Chapter {i:02d} about the trip." for i in range(count)]
    for i, text in enumerate(phrases):
        draw.text((110, round(i * height / count) + 3), text, font=font,
                  fill="white" if dark else "#222")
    return np.asarray(canvas)[:, :, ::-1].copy(), phrases


def normalized(text):
    return re.sub("[^0-9a-z]", "", text.lower())


def check(reader, pixels, phrases):
    updates = []
    start = perf_counter()

    def elapsed():
        return round((perf_counter() - start) * 1000, 1)

    def progress(rows, *_):
        if rows:
            updates.append((elapsed(), rows[-1].text))

    rows = reader.read_frame(pixels, progress)
    total = elapsed()
    values = {normalized(row.text) for row in rows}
    expected = {normalized(text) for text in phrases}
    last = bool(rows and normalized(rows[-1].text) == normalized(phrases[-1])
                and rows[-1].box.bottom > pixels.shape[0] * .85)
    return dict(workers=reader.workers, first_ms=updates[0][0] if updates else total,
                full_ms=total, count=len(rows), correct=len(values & expected),
                bottom=last, footer_in_first_batch=not updates or
                normalized(updates[0][1]) == normalized(phrases[-1]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--gpu", action="store_true")
    parser.add_argument("--repeats", type=int, choices=range(1, 10), default=3)
    args = parser.parse_args()
    reader = OCRService(device="dml" if args.gpu else "cpu")
    workers = reader.workers
    results = {}
    for w, h, size, count, dark in [
            (3072, 1920, 28, 54, False),
            (3840, 2160, 18, 66, True),
            (960, 2800, 24, 65, True),
            (3840, 100, 20, 3, False),
            (1920, 1080, 16, 50, False)]:
        pixels, phrases = page(w, h, size, count, dark)
        attempts = []
        if not results:
            # Warm both models and alternate test order to reduce startup bias.
            check(reader, pixels, phrases)
            modes = sorted({1, workers})
            for _ in range(args.repeats):
                for reader.workers in modes:
                    attempts.append(check(reader, pixels, phrases))
                modes.reverse()
        else:
            reader.workers = workers
            attempts.append(check(reader, pixels, phrases))
        record = dict(expected=count, attempts=attempts,
                      passed=all(r["bottom"] and r["correct"] >= .95 * count
                                 and r["count"] == count for r in attempts))
        results[f"{w}x{h}"] = record
        print(w, h, record, flush=True)
    for worker in sorted({1, workers}):
        runs = [r for r in results["3072x1920"]["attempts"] if r["workers"] == worker]
        print("Workers", worker, "median first/full ms", median(r["first_ms"] for r in runs),
              median(r["full_ms"] for r in runs))
    report = ROOT / "artifacts" / f"ocr-blocks-{reader.device}.json"
    report.parent.mkdir(exist_ok=True)
    report.write_text(json.dumps(results, indent=2), encoding="utf8")
    return 0 if all(run["passed"] for run in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
