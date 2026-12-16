"""Replay a private, local Chromium page through the CPU capture/OCR/translation workers.

No desktop capture, browser profile reuse, input injection or network content.
Use --baseline <backup/project> to measure the same scenario on a previous build.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import numpy as np
from PIL import Image
from PySide6.QtCore import QCoreApplication


ROOT = Path(__file__).resolve().parents[1]
WIDTH, HEIGHT, HEADER = 900, 640, 80
DOWN = (20, 40, 60, 80, 160, 240)
UP = (160, 80, 60, 40, 20, 0)
JUMP = 800
TITLE = "Travel notes"
ROWS = (
    "Open the door to continue.", "A small river runs through the village.",
    "The road leads to an old tower.", "The morning train arrives at noon.",
    "We stopped at the harbor for lunch.", "The sky was bright and clear.",
    "Our guide showed us the way home.", "She found the key in the garden.",
    "The northern gate is locked.", "Watch the stars above the bridge.",
    "I left my umbrella on the table.", "The library is closed on Sundays.",
    "Travelers waited in the square.", "The city lights reflected on the water.",
    "Read the notice near the museum.", "The park opens in the morning.",
    "The hotel is across the street.", "Next year we plan to visit again.",
)
PAGE = """<!doctype html><meta charset="utf-8">
<style>
body { font:30px/80px Arial; margin:0; color:#25323c }
main { position:absolute; inset:0; overflow:auto; padding:80px 0 0 42px }
header { position:fixed; top:0; left:0; background:#e5effb; width:100%%;
         padding-left:42px; color:#133365; font-weight:bold }
</style>
<main>%s</main><header>%s</header>
<script>document.querySelector('main').scrollTop = Number(location.search.slice(1));</script>"""


def render():
    paths = [Path(os.environ[key]) / app for key in ("ProgramFiles", "ProgramFiles(x86)") if key in os.environ
             for app in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe")]
    browser = next((path for path in paths if path.is_file()), None)
    if browser is None:
        raise RuntimeError("This test requires Chrome or Edge")
    frames = {}
    with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        base = Path(folder)
        doc = base / "local.html"
        doc.write_text(PAGE % ("".join(f"<div>{row}</div>" for row in ROWS), TITLE), "utf-8")
        for y in (0, *DOWN, JUMP):
            target = base / f"page-{y}.png"
            subprocess.run([
                str(browser), "--headless", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                "--disable-background-networking", "--disable-default-apps", "--disable-component-update",
                "--disable-sync", "--host-resolver-rules=MAP * ~NOTFOUND", "--force-device-scale-factor=1",
                f"--window-size={WIDTH},{HEIGHT}", f"--user-data-dir={base / 'profile'}",
                f"--screenshot={target}", doc.as_uri() + f"?{y}",
            ], creationflags=subprocess.CREATE_NO_WINDOW, timeout=30, check=True, capture_output=True)
            with Image.open(target) as image:
                assert image.size == (WIDTH, HEIGHT)
                frames[y] = np.asarray(image.convert("RGB"))[:, :, ::-1].copy()
            assert np.array_equal(frames[0][:HEADER], frames[y][:HEADER])
            if y in DOWN:
                assert np.array_equal(frames[0][HEADER+y:], frames[y][HEADER:-y])
    return browser.name, frames


def key(text):
    return re.sub("[^a-z]", "", text.lower())


def verify(app, frames, report):
    from linguaglass.ocr import OCRService
    from linguaglass.pipeline import Pipeline
    from linguaglass.translation import LocalTranslator
    from linguaglass.types import CaptureRegion

    scans, translations, errors, samples = [], [], [], []
    report.update(ocr=scans, translation_inputs=translations, positions=samples, errors=errors)
    phase = "initial"
    visible = {}

    class Capture:
        offset = 0
        observed = None

        def grab(self, _):
            y = self.offset
            self.observed = y
            return frames[y]

        def close(self):
            pass

    class Recognize(OCRService):
        def __call__(self, image):
            height, width = image.shape[:2]
            scan = {"phase": phase, "height": height, "width": width}
            if phase in ("down", "settle"):
                # Match against the actual rendered strip, including any OCR context margin.
                scan["bottom_strip"] = height < HEIGHT and any(
                    np.array_equal(image, frames[y][-height:]) for y in DOWN)
            scans.append(scan)
            return super().__call__(image)

    class Translate(LocalTranslator):
        def translate(self, texts):
            translations.extend({"phase": phase, "source": s} for s in texts)
            return super().translate(texts)

    def receive(lines):
        visible.clear()
        visible.update({key(line.source): line for line in lines if re.search("[\u3400-\u9fff]", line.text)})

    def wait(condition, seconds=30):
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            app.processEvents()
            if errors:
                raise RuntimeError(errors[-1])
            if condition():
                return True
            time.sleep(.005)
        return False

    def matches(rows):
        return all(key(s) in visible for s in (TITLE, *rows))

    def position(text):
        line = visible.get(key(text))
        return line.box.y if line else None

    def move(offsets):
        for y in offsets:
            capture.offset = y
            assert wait(lambda: capture.observed == y, 3), "No capture"
            # Sample before the next 250 ms OCR cycle could relocate the page.
            wait(lambda: False, .105)
            error = {row: None if position(row) is None else position(row) - origin[row] + y
                     for row in ROWS[3:7]}
            samples.append({"phase": phase, "offset": y, "fixed_y": position(TITLE), "errors_px": error})

    capture = Capture()
    pipeline = Pipeline(ocr_factory=Recognize, translator_factory=Translate, capture_factory=lambda: capture)
    pipeline.lines_ready.connect(receive)
    pipeline.error.connect(errors.append)
    try:
        pipeline.start(CaptureRegion(0, 0, WIDTH, HEIGHT), interval_ms=250)
        assert wait(lambda: matches(ROWS[:7])), f"Initial OCR incomplete: {list(visible)}"
        origin = {s: position(s) for s in (TITLE, *ROWS[:7])}
        report["origin_y"] = origin
        phase = "down"
        move(DOWN)
        phase = "settle"
        down_complete = wait(lambda: matches(ROWS[3:10]) and not any(key(r) in visible for r in ROWS[:3]), 12)
        wait(lambda: False, .35)
        phase = "up"
        move(UP)
        phase = "return"
        up_complete = wait(lambda: matches(ROWS[:7]) and not any(key(r) in visible for r in ROWS[7:10]), 12)
        wait(lambda: False, .45)
        phase = "jump"
        capture.offset = JUMP
        jump_complete = wait(lambda: matches(ROWS[10:17]) and not any(key(r) in visible for r in ROWS[:10]))
        jump_complete = jump_complete and abs(position(TITLE) - origin[TITLE]) <= 2
    finally:
        pipeline.shutdown()

    changes = [s for s in scans if s["phase"] in ("down", "settle")]
    returning = [s for s in scans if s["phase"] in ("up", "return")]
    calls = [s for s in translations if s["phase"] in ("down", "settle")]
    deltas = [delta for sample in samples for delta in sample["errors_px"].values()]
    report["max_abs_error_px"] = max((abs(d) for d in deltas if d is not None), default=None)
    report["ocr_pixels_during_roundtrip"] = sum(s["width"] * s["height"] for s in changes + returning)
    report["checks"] = {
        "fixed_header": all(s["fixed_y"] == origin[TITLE] for s in samples),
        "moving_body": all(d is not None and abs(d) <= 2 for d in deltas),
        "new_rows_visible": down_complete,
        "new_rows_only": sorted(key(s["source"]) for s in calls) == sorted(map(key, ROWS[7:10])),
        "cropped_ocr": bool(changes) and all(s["bottom_strip"] for s in changes),
        "return_visible": up_complete,
        "return_without_full_ocr": all(s["height"] < HEIGHT for s in returning),
        "return_without_retranslation": not any(s["phase"] in ("up", "return") for s in translations),
        "jump_replaced_body": jump_complete,
        "clean_exit": not any(t.is_alive() for t in pipeline._threads),
    }
    report["passed"] = all(report["checks"].values())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    sys.path.insert(0, str((args.baseline or ROOT).resolve()))
    target = ROOT / "artifacts" / ("scroll-baseline.json" if args.baseline else "scroll-verification.json")
    target.parent.mkdir(exist_ok=True)
    report = {"passed": False, "frame_size": [WIDTH, HEIGHT], "device": "cpu"}
    try:
        report["browser"], frames = render()
        verify(QCoreApplication([]), frames, report)
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        target.write_text(json.dumps(report, indent=2, ensure_ascii=False), "utf-8")
        print(target, report.get("checks"), flush=True)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
