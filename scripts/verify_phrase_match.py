"""Test phrase lookup and CPU fallback on generated text. No desktop or user profile."""
from pathlib import Path
import argparse
import json
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import QCoreApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from linguaglass.language_check import FONTS
from linguaglass.lexicons import ActiveLexicon
from linguaglass.ocr import OCRService
from linguaglass.pipeline import Pipeline, _term_lookup
from linguaglass.translation import LocalTranslator


SAMPLES = {
    "en": ["I’m new here!", "What's going on?", "Have a seat.",
           "I’m new here. What's going on?", "The northern gate is locked."],
    "ja": ["初めまして。", "よろしく お願いします！", "メッセージ届いた？",
           "初めまして。よろしくお願いします。", "ドアを開けてください。"],
}


def variant(source, language):
    text = (source.replace("'", "’").replace(" ", "   ")
            if language == "en" else "　".join(source))
    endings = {"?": "？", "？": "?", "!": "！", "！": "!", ".": "。", "。": "."}
    if text[-1] in endings:
        return text[:-1] + endings[text[-1]]
    return text + ("。" if language == "ja" else ".")


def verify(language, source_tsv=False):
    pair = language, "zh"
    if source_tsv:
        lines = (ROOT / "scripts" / f"phrases_{language}.tsv").read_text("utf8").splitlines()
        phrases = dict(line.split("\t") for line in lines if line and not line.startswith("#"))
        entries = authorized = phrases
    else:
        phrases = json.loads((ROOT / "lexicons" / f"{language}.json").read_text("utf8"))["to_zh"]
        active = ActiveLexicon(None)
        entries = active.select(pair, ())
        authorized = active.phrases
        assert phrases and set(phrases) <= authorized and not active.error, active.error
    lookup = _term_lookup(pair, entries, phrases=authorized)
    missed = []
    for source, value in phrases.items():
        assert lookup(source) == value, source
        text = variant(source, language)
        actual = lookup(text)
        if not actual or actual.rstrip("。？！…") != value.rstrip("。？！…"):
            missed.append(source)
    samples = SAMPLES[language]
    picture = Image.new("RGB", (1000, 465), "#213345")
    face = ImageFont.truetype(FONTS.get(language, "arial.ttf"), 36)
    pen = ImageDraw.Draw(picture)
    for n, sample in enumerate(samples):
        pen.text((30, 86 * n + 25), sample, fill="white", font=face)
    reader = OCRService(device="cpu", source=language)
    rows = reader(np.asarray(picture)[:, :, ::-1].copy())
    pipe = Pipeline()
    pipe._timer.stop()
    try:
        pipe._pair = pair
        pipe.set_glossary(pair, entries, phrases=authorized)
        pipe._detected = rows
        missing = pipe._queue_visible(1, 0.)
        assert len(rows) == len(samples) and missing == [rows[-1].text], (rows, missing)
        cpu = LocalTranslator(source=language, target="zh", threads=2)
        pipe._cache.update(zip(missing, cpu.translate(missing)))
        result = [(item.source, item.text) for item in pipe._current_translations()]
        assert all(text for _, text in result)
        assert "。" in result[3][1] and result[3][1].startswith(result[0][1].rstrip("！。"))
        return dict(resource="source TSV" if source_tsv else "lexicon JSON",
                    phrases=len(phrases), unresolved_variants=missed, model_inputs=missing, results=result)
    finally:
        pipe.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-tsv", action="store_true", help="Test source files before generating the lexicons.")
    args = parser.parse_args()
    app = QCoreApplication([])
    print(json.dumps({code: verify(code, args.source_tsv) for code in SAMPLES}, ensure_ascii=False, indent=2))
