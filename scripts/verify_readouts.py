"""Replay two generated scenes through local CPU OCR and translation. No desktop access."""
import json
from pathlib import Path
import sys
from time import monotonic, sleep
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw
from PySide6.QtCore import QCoreApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from linguaglass.diagnostics import subtitle_font
from linguaglass.pipeline import Pipeline
from linguaglass.types import CaptureRegion
from linguaglass.ocr import OCRService
from linguaglass.translation import LocalTranslator


def card(memory, load, amount):
    image = Image.new("RGB", (950, 620), "#17263a")
    canvas = ImageDraw.Draw(image)
    font = subtitle_font()
    for index, text in enumerate(("Open the door", "18.0 MB", "20.6 GB ( 4.0 GB )", "3.41 GHz",
                                  f"{load}%", f"Memory {memory} GB", f"{amount} hamburgers")):
        canvas.text((70, 48 + 83 * index), text, fill="white", font=font, anchor="lm")
    return np.asarray(image)[:, :, ::-1].copy()


def verify(app, report):
    frames = [card(18, 82, 50), card(19, 76, 48)]

    class Capture:
        index = 0

        def grab(self, _):
            return frames[self.index]

        def close(self):
            pass

    capture = Capture()
    pipe = Pipeline(capture_factory=lambda: capture)
    scans, shown, meters, inputs, errors, stages = [], [], [], [], [], []
    report.update(ocr=scans, meters=meters, inference=inputs, stages=stages, errors=errors)
    pipe.lines_ready.connect(lambda rows: shown.append({r.source: r.text for r in rows if r.text}))
    pipe.error.connect(errors.append)
    translate = LocalTranslator.translate
    read = OCRService.read_frame

    def observe(engine, frame, *args, **kwargs):
        result = read(engine, frame, *args, **kwargs)
        scans.append([line.text for line in result])
        meters.append([x.text for x in kwargs.get("meters", [])])
        return result

    def track(engine, batch):
        inputs.extend(batch)
        return translate(engine, batch)

    try:
        with patch.object(OCRService, "read_frame", observe), patch.object(LocalTranslator, "translate", track):
            pipe.start(CaptureRegion(0, 0, 950, 620), 80, threads=2)
            for page, amount, memory in [(0, 50, 18), (1, 48, 19), (0, 50, 18)]:
                capture.index = page
                end = monotonic() + 30
                expected = {"Open the door": "开门", f"Memory {memory} GB": f"内存 {memory} GB",
                            f"{amount} hamburgers": f"{amount}个汉堡"}
                while monotonic() < end and not errors:
                    app.processEvents()
                    if shown and shown[-1] == expected:
                        break
                    sleep(.005)
                stages.append(dict(page=page, visible=shown[-1] if shown else {}, scans=len(scans),
                                   visual_hits=pipe._metrics.get("visual_hits", 0)))
                assert not errors and stages[-1]["visible"] == expected, stages
    finally:
        pipe.shutdown()
    assert len(scans) == 2 and stages[-1]["visual_hits"] == 1
    assert "82%" in meters[0] and "18.0 MB" in scans[0] and "3.41 GHz" in scans[0]
    assert sorted(inputs) == ["Memory", "Open the door"]
    report["passed"] = True


if __name__ == "__main__":
    result = {"passed": False}
    try:
        verify(QCoreApplication([]), result)
    finally:
        target = ROOT / "artifacts/AB-readouts.json"
        target.parent.mkdir(exist_ok=True)
        target.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(target, result["passed"])
