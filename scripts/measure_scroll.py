"""Replay a synthetic 60 Hz page through the real capture, tracking and Qt mailbox.

Time samples measure coordinates delivered to the GUI or offscreen overlay,
without the physical monitor or Windows compositor.
No desktop, input devices, user settings, models or network are needed.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time

import cv2
import numpy as np
from mss.screenshot import ScreenShot
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]


def run(app, width, height, with_activity, paint=False, wheel=False):
    from linguaglass.pipeline import Pipeline
    from linguaglass.types import Box, CaptureRegion, OCRLine
    if paint:
        from PySide6.QtGui import QImage
        from linguaglass.windows import Overlay
        overlay = Overlay()
        overlay.resize(width, height)
        overlay.region = Box(0, 0, width, height)
        canvas = QImage(width, height, QImage.Format_ARGB32_Premultiplied)

        def preview(bgr):
            h, w = bgr.shape[:2]
            overlay.set_frame(QImage(bgr.data, w, h, bgr.strides[0], QImage.Format_BGR888).copy())

    # Slow start, several quick notches, immediate reversal, then 1 px steps.
    down = [1, 2, 4, 7, 11, 17, 25, 36] + list(range(48, 301, 12))
    steps = down + down[-2::-1] + list(range(21)) + list(range(19, -1, -1))
    body = np.full((height + max(steps), width, 4), 246, np.uint8)
    rows = [OCRLine("Menu", Box(36, 16, 128, 24))]
    for i, y in enumerate(range(92, len(body) - 30, 40)):
        title = f"{i:02}  The {i * 79 % 311} stops along the river bank"
        cv2.putText(body, title, (135, y + 19), 0, .76, (38, 38, 38, 255), 1, cv2.LINE_AA)
        if y + 24 < height:
            rows.append(OCRLine(title, Box(130, y, 510, 24)))
    bar = np.full((64, width, 4), 222, np.uint8)
    cv2.putText(bar, "Menu", (36, 35), 0, .76, (0, 0, 0, 255), 1, cv2.LINE_AA)
    anchor = rows[len(rows) * 2 // 3]
    start = float("inf")
    reads, ocr, translated, errors = [], [], [], []
    updates, fixed, missing, delivered, events = [], [], [], {}, []
    clock = time.perf_counter

    def current(now):
        return steps[int((now - start) * 60)] if 0 <= now - start < len(steps) / 60 else 0

    class Capture:
        def grab(self, _):
            now = clock()
            offset = current(now)
            reads.append((now, offset))
            buffer = bytearray(memoryview(body[offset:offset + height]).cast("B"))
            image = np.frombuffer(buffer, np.uint8).reshape(height, width, 4)
            image[:64] = bar
            return ScreenShot.from_size(buffer, width, height)

        def close(self):
            pass

    def recognize(_):
        ocr.append(clock())
        return rows

    class Translator:
        def translate(self, texts):
            translated.extend(texts)
            return ["译文"] * len(texts)

    def receive(lines):
        if not lines:
            delivered.clear()
            events.append((clock(), None))
            return
        if paint:
            overlay.set_lines(lines)
            overlay.render(canvas)
            lines = [line for line, _ in overlay.placed]
        now = clock()
        delivered.clear()
        delivered.update({line.source: line.box.y for line in lines if line.text})
        events.append((now, delivered.get(anchor.text)))
        if now >= start:
            fixed.append(delivered.get("Menu") == 16)
            if anchor.text in delivered:
                updates.append((now, anchor.box.y - delivered[anchor.text]))

    def until(predicate):
        deadline = clock() + 5
        while not predicate():
            app.processEvents()
            if errors or clock() > deadline:
                raise RuntimeError(errors or "Replay timed out")
            time.sleep(.001)

    pipeline = Pipeline(ocr_factory=lambda: recognize, translator_factory=Translator,
                        capture_factory=Capture)
    if with_activity:
        # Only a change in the last-activity timestamp. No wheel distance.
        pipeline._activity_stamp = lambda: int(clock() >= start)
    if wheel:
        class Wheel:
            handle = True
            def poll(self):
                if self.handle and clock() >= start:
                    self.handle = False
                    return True
                return False

            def close(self):
                self.handle = False

        pipeline._wheel_factory = Wheel
    pipeline.lines_ready.connect(receive)
    if paint:
        pipeline.frame_ready.connect(preview)
    pipeline.error.connect(errors.append)
    samples = []
    try:
        pipeline.start(CaptureRegion(0, 0, width, height), interval_ms=250, refresh_hz=60)
        until(lambda: len(delivered) == len(rows))
        # Begin 20 ms after a passive sample to expose any cold-start wait.
        count = len(reads)
        until(lambda: len(reads) > count)
        start = reads[-1][0] + .020
        until(lambda: clock() >= start + len(steps) / 60 + .31)
        # Sample the completed timeline. A late paint must not retroactively
        # count as being present at an earlier monitor refresh.
        ix = 0
        for i, offset in enumerate(steps):
            while ix + 1 < len(events) and events[ix + 1][0] <= start + (i + .8) / 60:
                ix += 1
            y = events[ix][1]
            if y is not None:
                samples.append(abs(anchor.box.y - y - offset))
            else:
                missing.append(i)
        assert delivered.get(anchor.text) == anchor.box.y
        assert updates and all(fixed) and not errors
    finally:
        pipeline.shutdown()
        if paint:
            overlay.close()
    return dict(size=[width, height], samples=len(steps), missing=len(missing),
                first_motion_ms=round(1000 * (updates[0][0] - start), 1),
                position_updates=len(updates), fixed_header=all(fixed),
                mean_lag_px=round(float(np.mean(samples)), 2),
                p95_lag_px=round(float(np.percentile(samples, 95)), 2),
                ocr_calls=len(ocr), repeated_translations=len(translated) - len(set(translated)),
                activity_simulated=with_activity, wheel_simulated=wheel, offscreen_paint=paint)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--no-activity", action="store_true")
    parser.add_argument("--wheel", action="store_true", help="Replay one wheel wake, no position or delta")
    parser.add_argument("--paint", action="store_true")
    parser.add_argument("--size", choices=["1920x1080", "3072x1920", "3840x2160"], default="1920x1080")
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    sys.path.insert(0, str((args.baseline or ROOT).resolve()))
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    application = QApplication([])
    w, h = map(int, args.size.split("x"))
    results = [run(application, w, h, not args.no_activity, args.paint, args.wheel) for _ in range(args.repeat)]
    output = json.dumps(results, indent=2)
    print(output)
    if args.report:
        args.report.write_text(output, encoding="utf-8")
