"""Offscreen mixed-font OCR, translation and source-relative layout benchmark."""
import json
import os
from pathlib import Path
from statistics import median
import sys
from time import perf_counter

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from PySide6.QtGui import QFontDatabase, QImage, QPainter
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from linguaglass.layout import overlaps
from linguaglass.lettering import paint_labels, shape_labels
from linguaglass.ocr import OCRService
from linguaglass.translation import LocalTranslator
from linguaglass.types import Box, TranslatedLine
from linguaglass.windows import Overlay


def scene():
    image = Image.new("RGB", (1480, 820), "#17263a")
    draw = ImageDraw.Draw(image)
    regions = []
    for y, size, sentence in [
        (92, 76, "The Northern Gate"),
        (207, 46, "Choose your destination"),
        (290, 31, "Find the key near the old tower."),
        (357, 24, "Open the map to start your journey."),
        (423, 18, "Please remember to save your work."),
        (557, 50, "Language settings"),
        (642, 29, "Select the language used for menus and messages."),
        (716, 21, "You can change these settings at any time."),
    ]:
        font = ImageFont.truetype("arial.ttf", size)
        draw.text((100, y), sentence, fill="white", font=font, anchor="lm")
        regions.append((y, size))
    pixels = np.asarray(image)[:, :, ::-1].copy()
    small = cv2.resize(pixels, None, fx=960/image.width, fy=960/image.width, interpolation=cv2.INTER_AREA)
    preview = QImage(small.data, small.shape[1], small.shape[0], small.strides[0], QImage.Format_BGR888).copy()
    result = OCRService()(pixels)
    translated = LocalTranslator(threads=2).translate([row.text for row in result])
    lines = [TranslatedLine(row.text, text, row.box) for row, text in zip(result, translated)]
    assert len(lines) == len(regions), [r.source for r in lines]
    heights = []
    for (y, size), row in zip(regions, lines):
        assert abs(row.box.y + row.box.h / 2 - y) < 24
        # Reference height is measured on full-resolution source pixels,
        # independently from OCR margins and the downsampled preview.
        half = min(50, max(18, size))
        ink = pixels[y-half:y+half, :, 1] > 120
        visible = np.flatnonzero(ink.any(axis=1))
        heights.append(int(visible[-1] - visible[0]) + 1)
    full = QImage(pixels.data, image.width, image.height, pixels.strides[0], QImage.Format_BGR888).copy()
    return lines, heights, preview, full


def measure(action):
    for _ in range(6):
        action()
    samples = []
    for _ in range(100):
        start = perf_counter()
        action()
        samples.append((perf_counter() - start) * 1000)
    return round(median(samples), 4)


def benchmark(output):
    rows, heights, frame, full = scene()
    width, height = full.width(), full.height()
    region = Box(0, 0, width, height)
    report = {}
    for match in (False, True):
        def layout():
            return shape_labels(rows, width, height, region, "replace", 19, match_font=match, frame=frame)
        labels = layout()
        assert len(labels) == len(rows)
        measured = []
        for i, label in enumerate(labels):
            assert all(not overlaps(label.box, other.box) for other in labels[:i])
            ink = label.path.boundingRect()
            assert ink.height() <= label.box.h and ink.width() <= label.box.w
            measured.append(round(ink.height(), 2))
        view = Overlay()
        view.match_font = match
        view.resize(width, height)
        view.region = region
        view.set_frame(frame)
        view.set_lines(rows)
        shifted = [TranslatedLine(l.source, l.text, Box(l.box.x, l.box.y - 3, l.box.w, l.box.h)) for l in rows]
        def scroll():
            view.set_lines(shifted if view.lines == rows else rows)
        mode = "matched" if match else "manual_19pt"
        report[mode] = {"ink_px": measured, "layout_ms_median": measure(layout),
                        "scroll_ms_median": measure(scroll), "unchanged_ms_median": measure(view.relayout)}
        view.close()
        image = full.copy()
        p = QPainter(image)
        paint_labels(p, labels, frame, region)
        p.end()
        assert image.save(str(output / f"font-{mode}.png"))
    report["source_px"] = heights
    report["ocr_translation"] = [[l.source, l.text] for l in rows]
    report["trials"] = 100
    report["max_difference_px"] = round(max(abs(y - h) for y, h in zip(report["matched"]["ink_px"], heights)), 2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    (output / "font-match.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf8")
    assert report["max_difference_px"] <= 4.0


if __name__ == "__main__":
    app = QApplication([])
    assert app.platformName() == "offscreen"
    for family in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf"):
        QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / family))
    dest = ROOT / "artifacts"
    dest.mkdir(exist_ok=True)
    benchmark(dest)
