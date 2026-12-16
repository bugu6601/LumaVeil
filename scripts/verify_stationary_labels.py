"""Replay only generated Windows labels through real CPU OCR and the live queue."""
from pathlib import Path
import sys
import json
from time import monotonic, sleep
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont
import numpy as np
from PySide6.QtCore import QCoreApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from linguaglass.daily import DAILY
from linguaglass.languages import DEFAULT_PAIR
from linguaglass.lexicons import ActiveLexicon
from linguaglass.pipeline import Pipeline
from linguaglass.translation import LocalTranslator
from linguaglass.types import CaptureRegion

EXPECTED = {
    "TRAE CN": "TRAE CN", "TRAECN": "TRAE CN", "NVIDIA": "英伟达",
    "NVIDIA Control Panel": "英伟达控制面板",
    "NVIDIA GeForce RTX 4060 Laptop GPU": "英伟达 GeForce RTX 4060 笔记本电脑显卡",
    "0.2 MB/秒": "0.2 兆字节/秒", "8.6 MB/s": "8.6 兆字节/秒", "152 Mbps": "152 兆比特/秒",
    "Settings": "设置", "English (United States)": "英语（美国）",
}
STYLES = [(32, "#232323", "white"), (26, "white", "#212121"), (20, "white", "#171717")]


def card(style):
    size, bg, fg = style
    image = Image.new("RGB", (1040, 660), bg)
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype("msyh.ttc", size)
    labels = list(EXPECTED)
    labels.insert(8, "4.0 GHz")
    for i, text in enumerate(labels):
        draw.text((42, 42 + i * 55), text, font=font, fill=fg, anchor="lm")
    return np.asarray(image)[:, :, ::-1].copy()


def verify(app):
    lexicon = ActiveLexicon(None)
    terms = {**lexicon.select(DEFAULT_PAIR, ()), **DAILY}
    styles = []
    model_rows = []
    translate = LocalTranslator.translate

    def track(engine, batch):
        model_rows.extend(batch)
        return translate(engine, batch)

    for style in STYLES:
        frame = card(style)

        class Capture:
            grabs = 0

            def grab(self, _):
                self.grabs += 1
                return frame

            def close(self):
                pass

        capture = Capture()
        pipe = Pipeline(capture_factory=lambda: capture)
        pipe.set_glossary(DEFAULT_PAIR, terms, phrases=lexicon.phrases | set(DAILY))
        errors, states, previews = [], [], []
        pipe.error.connect(errors.append)
        pipe.lines_ready.connect(lambda rows: states.append({r.source: r.text for r in rows if r.text}))
        pipe.frame_ready.connect(lambda _: previews.append(capture.grabs))
        try:
            with patch.object(LocalTranslator, "translate", track):
                pipe.start(CaptureRegion(0, 0, 1040, 660), 80, threads=2)
                deadline = monotonic() + 20
                settled = None
                while not errors and monotonic() < deadline:
                    app.processEvents()
                    if states and states[-1] == EXPECTED:
                        if settled is None:
                            settled = len(states), capture.grabs
                        elif capture.grabs >= settled[1] + 24:
                            break
                    sleep(.005)
                assert not errors and settled and capture.grabs >= settled[1] + 24, (style, errors, states[-1:])
                assert len(states) == settled[0] and len(previews) == 1, (style, states, previews)
                assert not model_rows, model_rows
                sample = dict(style=style, visible=states[-1], previews=len(previews),
                              still_frames=capture.grabs-settled[1], extra_line_updates=len(states)-settled[0])
                styles.append(sample)
                if style == STYLES[0]:
                    # A blinking text cursor and a distant animated status
                    # block force full reads. Real OCR can see an extra I.
                    font = ImageFont.truetype("msyh.ttc", style[0])
                    x = int(font.getlength("TRAE CN")) + 44
                    for i in range(12):
                        next_frame = card(style)
                        if i % 2 == 0:
                            next_frame[29:57, x:x+2] = 250
                        next_frame[636:651, 982:1020] = 20 + i * 17
                        frame = next_frame
                        until = monotonic() + (.54 if i < 11 else 1.74)
                        while monotonic() < until and not errors:
                            app.processEvents()
                            sleep(.005)
                    sample.update(cursor_changes=12, cursor_line_updates=len(states)-settled[0],
                                  changed_previews=len(previews)-1)
                    assert not errors and not model_rows and sample["changed_previews"] == 12, sample
                    assert not sample["cursor_line_updates"], states[settled[0]:]
        finally:
            pipe.shutdown()
    return dict(passed=True, styles=styles, model_rows=model_rows)


if __name__ == "__main__":
    report = verify(QCoreApplication([]))
    path = ROOT / "artifacts/AB-stationary-labels.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print(path, len(report["styles"]), "styles passed")
