"""Replay a stationary application window through Pipeline and an offscreen Qt overlay.

The scene, OCR and translations are synthetic. No desktop, models, user input
or settings are read. Changes are measured after the first complete paint.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
from time import monotonic, sleep

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
W, H = 960, 540
OCR_MS = 60
WORDS = {"Workspace": "工作区", "Find documents": "搜索文档", "Project files": "项目文件",
         "Cloud backup": "云备份", "Connection status": "连接状态", "Remote access": "远程访问",
         "Project file": "项目文档", "Access denied": "拒绝访问"}


def frames():
    """Keep changes local. The leftmost static column encodes crop coordinates."""
    from linguaglass.types import Box, OCRLine

    names = list(WORDS)[:6]
    caret = hover = spin = dot = 0

    def draw():
        image = np.full((H, W, 3), (246, 244, 241), np.uint8)
        image[:64] = (77, 53, 38)
        image[85:461, 85:875] = 255
        image[99:149, 122:838] = (247, 245, 242)
        image[170:222, 122:838] = (255 - hover // 3, 255 - hover, 255 - hover * 2)
        for y in (229, 303, 377):
            image[y, 122:838] = 235
        image[:, 0, 0] = np.arange(H) % 256
        image[:, 0, 1] = np.arange(H) // 256
        rows = []
        for i, (name, y) in enumerate(zip(names, (18, 109, 181, 253, 327, 401))):
            ink = (40, 38, 36) if i else (246, 246, 246)
            width = cv2.getTextSize(name, cv2.FONT_HERSHEY_SIMPLEX, .72, 1)[0][0]
            cv2.putText(image, name, (148, y + 21), 0, .72, ink, 1, cv2.LINE_AA)
            rows.append(OCRLine(name, Box(144, y, width + 16, 30)))
            if i == 1 and caret:
                x = 154 + width
                image[y + 3:y + 26, x:x + 2] = 40
        cv2.ellipse(image, (799, 268), (11, 11), spin, 0, 238, (190, 128, 59), 3, cv2.LINE_AA)
        cv2.circle(image, (799, 342), 7, (80, 98 + dot, 64), -1, cv2.LINE_AA)
        return image, rows

    yield "initial", draw()
    for caret in (1, 0, 1, 0):
        yield "caret", draw()
    for hover in (14, 24, 10, 0):
        yield "hover", draw()
    for spin in (60, 120, 180, 240):
        yield "spinner", draw()
    for dot in (45, 90, 30, 0):
        yield "status", draw()
    # One lost letter and a whole phrase change, on separate rows.
    names[2] = "Project file"
    yield "word", draw()
    names[5] = "Access denied"
    yield "word", draw()


def run(app):
    from PySide6.QtGui import QImage
    from linguaglass.pipeline import Pipeline
    from linguaglass.types import Box, CaptureRegion
    from linguaglass.windows import Overlay

    overlay = Overlay()
    overlay.resize(W, H)
    overlay.region = Box(0, 0, W, H)
    canvas = QImage(W, H, QImage.Format_ARGB32_Premultiplied)
    source = frames()
    _, current = next(source)
    scans, translated, paints, errors, trace = [], [], [], [], []

    class Capture:
        def grab(self, _):
            return current[0]

        def close(self):
            pass

    def recognize(crop):
        image, rows = current
        top = int(crop[0, 0, 0]) + 256 * int(crop[0, 0, 1])
        bottom = top + len(crop)
        if not np.array_equal(crop, image[top:bottom]):
            raise RuntimeError("An OCR crop crossed a replay step")
        scans.append(len(crop))
        # Leave time to display a transient omission before OCR fills it.
        sleep(OCR_MS / 1000)
        return [replace(r, box=replace(r.box, y=r.box.y - top)) for r in rows
                if top <= r.box.y and r.box.bottom <= bottom]

    class Translator:
        def translate(self, texts):
            translated.extend(texts)
            return [WORDS[t] for t in texts]

    def preview(frame):
        overlay.set_frame(QImage(frame.data, W, H, frame.strides[0], QImage.Format_BGR888).copy())

    def paint(lines):
        overlay.set_lines(lines)
        canvas.fill(0)
        overlay.render(canvas)
        paints.append({r.source: r.box for r, _ in overlay.placed if r.text == WORDS.get(r.source)})

    def wait(done):
        deadline = monotonic() + 5
        while True:
            app.processEvents()
            if errors or monotonic() > deadline:
                raise RuntimeError(errors or f"Replay timed out at step {len(trace)}")
            if done():
                return
            sleep(.002)

    def expected(rows):
        return {r.text: r.box for r in rows}

    pipe = Pipeline(ocr_factory=lambda: recognize, capture_factory=Capture, translator_factory=Translator)
    pipe.error.connect(errors.append)
    pipe.frame_ready.connect(preview)
    pipe.lines_ready.connect(paint)
    try:
        pipe.start(CaptureRegion(0, 0, W, H), interval_ms=40, refresh_hz=60)
        before = expected(current[1])
        wait(lambda: paints and paints[-1] == before)
        for kind, frame in source:
            first, start, serial = len(paints), len(scans), pipe._serial
            current = frame
            after = expected(current[1])
            stable = before.keys() & after.keys()
            wait(lambda: pipe._serial >= serial + 2)
            until = monotonic() + (.5 if kind == "word" else .15)
            wait(lambda: monotonic() >= until and pipe._scan_token is None)
            # A missing paint callback leaves the previous overlay on screen.
            visible = paints[first:] or [paints[-1]]
            lost = sorted(t for t in stable if any(t not in p for p in visible))
            moved = sorted(t for t in stable if any(t in p and p[t] != after[t] for p in visible))
            trace.append(dict(change=kind, lost=lost, moved=moved, settled=paints[-1] == after,
                              replacements=sorted(after.keys() - before.keys()),
                              ocr_calls=len(scans) - start, full_reads=scans[start:].count(H)))
            before = after
    finally:
        pipe.shutdown()
        overlay.close()
    cosmetic = [step for step in trace if step["change"] != "word"]
    words = [step for step in trace if step["change"] == "word"]
    return dict(cosmetic_changes=len(cosmetic),
                changes_with_label_loss=sum(bool(s["lost"]) for s in cosmetic),
                changes_with_position_error=sum(bool(s["moved"]) for s in cosmetic),
                cosmetic_ocr_calls=sum(s["ocr_calls"] for s in cosmetic),
                cosmetic_full_reads=sum(s["full_reads"] for s in cosmetic),
                word_changes=len(words), word_updates=sum(s["settled"] for s in words),
                word_ocr_calls=sum(s["ocr_calls"] for s in words),
                repeated_model_rows=len(translated) - len(set(translated)), steps=trace)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, default=ROOT, help="alternative project root")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    project = args.baseline.resolve()
    if not (project / "linguaglass/pipeline.py").is_file():
        parser.error("Choose a project directory containing linguaglass/pipeline.py")
    if args.report:
        report = args.report.resolve()
        if "backups" in (p.casefold() for p in report.parts) or report.suffix != ".json":
            parser.error("Choose a .json report outside backups")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(project))
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication
    import linguaglass
    if Path(linguaglass.__file__).resolve().parent != project / "linguaglass":
        raise RuntimeError("Loaded the wrong project")
    app = QApplication([])
    result = dict(version=linguaglass.__version__, size=[W, H], simulated_ocr_ms=OCR_MS,
                  scope="Synthetic input and models, real Pipeline and offscreen Overlay. "
                        "A loss counts once per change if a stable translation disappears "
                        "from any paint. Read counts exclude startup.", **run(app))
    output = json.dumps(result, ensure_ascii=False, indent=2)
    print(output)
    if args.report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(output + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
