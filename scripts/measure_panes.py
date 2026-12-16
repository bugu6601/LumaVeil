"""Replay synthetic panes against one project per run.

Run both commands in the current project with the same Python environment.
    python -B scripts/measure_panes.py --report panes-current.json
    python -B scripts/measure_panes.py --baseline PATH_TO_S_PROJECT --report panes-S.json

Use the project folder containing linguaglass, not the parent snapshot folder.
Compare cases by name. Each median includes 51 frame transitions per repeat.
Coordinates are checked once, on six central rows in each of 51 transitions.
Add --prepare to include BGRA thumbnail and preview preparation on both sides.
No desktop, OCR, model or GUI is used.
"""
from __future__ import annotations

import argparse
import inspect
import json
from pathlib import Path
import statistics
import sys
import time

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
HEIGHT, WIDTH = 1080, 1920
STEPS = (*range(0, 156, 6), *range(156, 0, -6))
CASES = ("scroll", "panes", "horizontal", "sidebar", "hot", "digit", "video", "still")


def page():
    from linguaglass.types import Box, OCRLine

    paper = np.full((HEIGHT + 420, WIDTH + 300, 3), 250, np.uint8)
    rows = []
    for y in range(35, HEIGHT + 380, 40):
        for left in (180, 1120):
            text = f"File {y:05d} {left // 2} document sample"
            cv2.putText(paper, text, (left, y + 20), cv2.FONT_HERSHEY_SIMPLEX,
                        .85, (20, 20, 20), 2, cv2.LINE_AA)
            if 240 <= y < HEIGHT:
                rows.append(OCRLine(text, Box(left, y - 180, 508, 26)))
    return paper, rows


def frame_at(paper, mode, step):
    from linguaglass.scroll import thumbnail

    if mode == "scroll":
        frame = paper[180 + step:180 + step + HEIGHT, :WIDTH]
    elif mode == "horizontal":
        frame = paper[180:180 + HEIGHT, step:step + WIDTH]
    else:
        frame = paper[180:180 + HEIGHT, :WIDTH].copy()
        if mode == "panes":
            split = WIDTH // 2
            frame[100:, :split] = paper[280 + step:180 + step + HEIGHT, :split]
            frame[100:, split:] = paper[280 - step:180 - step + HEIGHT, split:WIDTH]
        elif mode == "sidebar":
            frame[375:620, :640] = paper[555 + step:800 + step, :640]
            frame[200:255, -75:] = step
        elif mode == "hot":
            frame[250:274, 1300:1340] = step
        elif mode == "digit":
            cv2.putText(frame, f"{100 + step}%", (1350, 1040), 0, .6,
                        (10, 10, 10), 1, cv2.LINE_AA)
        elif mode == "video":
            rng = np.random.default_rng(10 + step)
            frame[298:825, :540] = rng.integers(256, size=(527, 540, 3), dtype=np.uint8)
    return thumbnail(frame), frame


def exact_points(mode, step, anchors, lines):
    # Match each source at most once. Missing labels and even a one-pixel
    # error count as misses. No assessment is based on OCR text similarity.
    visible = {(row.text, row.box.x, row.box.y) for row in lines}
    hits = 0
    for row in anchors:
        x, y = row.box.x, row.box.y
        if mode == "scroll":
            y -= step
        elif mode == "panes":
            y += -step if x < WIDTH // 2 else step
        elif mode == "horizontal":
            x -= step
        hits += (row.text, x, y) in visible
    return hits


def trial(mode, paper, rows, repeats, prepare=False):
    from linguaglass.scroll import Viewport, displacement, thumbnail

    frames = [frame_at(paper, mode, step) for step in STEPS]
    native = "frames" in inspect.signature(Viewport.observe).parameters
    buffers = cache = None
    if prepare:
        from linguaglass import pipeline
        frames = [(im, cv2.cvtColor(raw, cv2.COLOR_BGR2BGRA)) for im, raw in frames]
        if hasattr(pipeline, "_CaptureBuffers"):
            buffers = pipeline._CaptureBuffers(frames[0][1].shape)
            cache = pipeline.VisualCache()
            cache.remember(frames[0][0], rows, (), 480 / WIDTH, 0)
    # The sidebar crops and video deliberately hide parts of some labels.
    # They are load tests only, since an occluded row should disappear.
    score = mode in {"scroll", "panes", "horizontal"}
    anchors = [row for row in rows if 400 <= row.box.y <= 510]
    times, detect = [], []
    hits = 0
    for repeat in range(repeats):
        view = Viewport()
        previous, raw = frames[0]
        view.observe(previous, WIDTH, 0, 0)
        view.commit(view.plan(0), rows)
        for i, (image, current) in enumerate(frames[1:], 1):
            start = time.perf_counter()
            if prepare:
                image = thumbnail(current, buffers.gray) if buffers else thumbnail(current)
            ready = time.perf_counter() if prepare else start
            dy = displacement(previous, image)
            center = time.perf_counter()
            if buffers:
                buffers.preview(current)
                if dy == 0:
                    cache.lookup(image)
            elif prepare:
                # S capture loop, 1920 x 1080 downsampled to a 960 x 540 preview.
                pipeline._bgr(cv2.resize(current, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA))
            if native:
                view.observe(image, WIDTH, dy, i / 60, frames=(raw, current))
            else:
                view.observe(image, WIDTH, dy, i / 60)
            times.append((time.perf_counter() - start) * 1000)
            detect.append((center - ready) * 1000)
            previous, raw = image, current
            if score and repeat == 0:
                hits += exact_points(mode, STEPS[i], anchors, view.lines)
    result = dict(median_ms=round(statistics.median(times), 4),
                  p95_ms=round(float(np.percentile(times, 95)), 4),
                  displacement_median_ms=round(statistics.median(detect), 4),
                  timed_frames=len(times))
    if score:
        result.update(correct_points=hits, total_points=len(anchors) * (len(STEPS) - 1))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--baseline", type=Path, default=ROOT, help="measure this project instead of current")
    parser.add_argument("--report", type=Path, help="output JSON outside backups")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--prepare", action="store_true", help="include thumbnail and preview preparation")
    args = parser.parse_args()
    project = args.baseline.resolve()
    if not (project / "linguaglass" / "scroll.py").is_file() or args.repeats < 1:
        parser.error("A valid project root and a positive repeat count are required")
    if args.report:
        report = args.report.resolve()
        if report.suffix.lower() != ".json" or "backups" in (p.casefold() for p in report.parts):
            parser.error("Choose a .json report outside backups")

    sys.dont_write_bytecode = True
    sys.path.insert(0, str(project))
    import linguaglass

    cv2.setNumThreads(1)
    paper, rows = page()
    results = dict(version=linguaglass.__version__, size=[WIDTH, HEIGHT], initial_rows=len(rows),
                   opencv=cv2.__version__, threads=cv2.getNumThreads(), repeats=args.repeats,
                   scope="Synthetic displacement + observe only, with precomputed thumbnails.",
                   scoring="Exact source x,y on six central lines at 51 steps of the first repeat.",
                   cases={})
    if args.prepare:
        results["scope"] = "Synthetic BGRA thumbnail + displacement + preview + scene check + observe."
    print(results["version"], results["scope"])
    for name in CASES:
        result = trial(name, paper, rows, args.repeats, args.prepare)
        results["cases"][name] = result
        points = (f" {result['correct_points']}/{result['total_points']} exact"
                  if "correct_points" in result else "")
        print(f"{name}: median {result['median_ms']} ms, p95 {result['p95_ms']} ms{points}")
    if args.report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
