"""Run the bundled OCR and CPU model on generated browser labels, without capturing a desktop."""

from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import QCoreApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from linguaglass.glossary import BUILTINS
from linguaglass.languages import DEFAULT_PAIR
from linguaglass.lexicons import ActiveLexicon
from linguaglass.ocr import OCRService
from linguaglass.pipeline import Pipeline
from linguaglass.translation import LocalTranslator
from linguaglass.types import Box, OCRLine


def fixture():
    img = Image.new("RGB", (1050, 550), "#162334")
    draw = ImageDraw.Draw(img)
    font = ImageFont.truetype("segoeui.ttf", 23)
    for i, gap in enumerate((0, 2, 6, 31, 34, 37)):
        y = 20 + i * 80
        draw.text((20, y), "Google", fill="white", font=font)
        draw.text((20 + round(font.getlength("Google")) + gap, y), "Chrome", fill="white", font=font)
    for i, label in enumerate(("GoogleChrome", "MicrosoftEdge", "Chrome", "Chrome Settings",
                               "Install Google Chrome", "Download Chrome for Windows")):
        draw.text((360, 20 + i * 80), label, fill="white", font=font)
    return np.asarray(img)[:, :, ::-1].copy()


def main():
    app = QCoreApplication([])
    pipe = Pipeline()
    pipe._timer.stop()
    try:
        cpu = LocalTranslator(threads=2)
        raw = ["GoogleChrome", "Chrome", "Google Chrome (1)", "Google Color", "chrome plating"]
        print("Raw model", dict(zip(raw, cpu.translate(raw))))
        ocr = OCRService()
        rows = ocr.read_frame(fixture())
        print("OCR", [r.text for r in rows])
        assert any(r.text == "GoogleChrome" for r in rows)
        active = ActiveLexicon(None).select(DEFAULT_PAIR, set())
        terms = {k: v for k, v in active.items() if (DEFAULT_PAIR, k.casefold()) not in BUILTINS}
        terms.update({t.source:t.target for t in BUILTINS.values()})
        print("Active terms", len(terms))
        for enabled in (False, True):
            pipe.set_glossary(DEFAULT_PAIR, terms, context=enabled)
            pipe._view.lines = rows
            pipe._detected = pipe._visible_rows()
            missing = pipe._queue_visible(1, 0)
            output = [(line.source, line.text) for line in pipe._current_translations()]
            print(f"Context={enabled}, model inputs={missing}, labels={output}")
            assert not missing
            assert len(output) == 12
            assert all("谷歌浏览器" in text or "微软 Edge 浏览器" in text for _, text in output)
        sentences = ["Open GoogleChrome and MicrosoftEdge today.", "Please install Chrome.",
                     "Google Color", "chrome plating"]
        pipe._detected = [OCRLine(t, Box(0, 80 * i, 300, 20)) for i, t in enumerate(sentences)]
        missing = pipe._queue_visible(1, 0)
        pipe._cache.update(zip(missing, pipe._english_context.translate(missing, cpu.translate)))
        output = [line.text for line in pipe._current_translations()]
        print("Model with terms", dict(zip(sentences, output)))
        assert "谷歌浏览器" in output[0] and "微软 Edge 浏览器" in output[0]
        assert "谷歌浏览器" in output[1]
        assert output[2:] == cpu.translate(sentences[2:])
    finally:
        pipe.shutdown()
        app.quit()


if __name__ == "__main__":
    main()
