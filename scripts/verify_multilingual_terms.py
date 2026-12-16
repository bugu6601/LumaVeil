"""Exercise hidden term tables for all routes to Chinese and use real OCR on sample menus."""
from pathlib import Path
import json
import os
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication
from linguaglass.app import MainWindow
from linguaglass.devices import Inventory
from linguaglass.glossary import builtin_group
from linguaglass.language_check import FONTS
from linguaglass.languages import LANGUAGES
from linguaglass.lexicons import aligned, read_table
from linguaglass.ocr import OCRService
from linguaglass.pipeline import _term_lookup, _term_key

REFERENCE = ROOT / "dist/Yimu-20261214-003901/_internal/lexicons"


def menu(source, labels, lookup):
    frame = Image.new("RGB", (1040, 70 * len(labels) + 52), "#132338")
    face = ImageFont.truetype(FONTS.get(source, "arial.ttf"), 38)
    draw = ImageDraw.Draw(frame)
    for index, label in enumerate(labels):
        draw.text((46, 26 + index * 70), label, fill="white", font=face)
    reader = OCRService(source=source, device="cpu")
    rows = reader(np.asarray(frame)[:, :, ::-1].copy())
    found = {row.text: lookup(row.text) for row in rows}
    passed = sum(found.get(text) == target for text, target in labels.items())
    return dict(input=labels, recognized=found, matched=passed, total=len(labels))


def report(window):
    result = {}
    def original(code):
        return json.loads((REFERENCE / (code + ".json")).read_text("utf8"))["terms"]
    zh = read_table(ROOT / "lexicons", "zh")
    previous = original("zh") if REFERENCE.is_dir() else None
    page = window.glossary_page
    for source, language in LANGUAGES.items():
        if source == "zh":
            continue
        pair = (source, "zh")
        window._set_languages(*pair)
        inputs = read_table(ROOT / "lexicons", source)
        assert page.model.rowCount() == 0 and not page.terms
        entries = page.entries(pair)
        lookup = _term_lookup(pair, entries)
        # Exact matches should reach the pipeline even with no page rows.
        assert all(lookup(text) == target for text, target in entries.items())
        actual = {_term_key(t.source, source == "en"):t.target for t in page.extended.values()}
        data = dict(installed=len(entries), extension=len(actual))
        if previous:
            old = {_term_key(t, source == "en"): v for t, v in aligned(pair, original(source), previous).items()
                   if not builtin_group((pair, _term_key(t, source == "en")))}
            data.update(previous_extension=len(old), new=len(actual.keys() - old.keys()),
                        no_longer_matched=len(old.keys() - actual.keys()))
        labels = {inputs[key]:zh[key] for key in ("pmenu00","ponline01","poptions00","pquests00","pmenu07")}
        data["phrases"] = {label:lookup(label) for label in labels}
        data["software"] = {name:lookup(name) for name in ("Google Chrome", "Microsoft Edge")}
        if source in ("ja","ko","fr","de","es","ru"):
            data["ocr"] = menu(source, labels, lookup)
        print(language, data["extension"], data.get("new"), data.get("no_longer_matched"),
              data.get("ocr",{}).get("matched"), flush=True)
        result[source] = data
    return result


if __name__ == "__main__":
    app = QApplication([])
    with tempfile.TemporaryDirectory() as folder:
        prefs = QSettings(str(Path(folder)/"settings.ini"), QSettings.IniFormat)
        window = MainWindow(inventory=Inventory(), auto_tune=False, settings=prefs, register_hotkeys=False)
        try:
            results = report(window)
            path = ROOT / "artifacts/AB-to-Chinese.json"
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps(results, indent=2, ensure_ascii=False), "utf8")
            assert len(results) == 22
            assert all(all(d["phrases"].values()) and not d.get("no_longer_matched") for d in results.values())
            assert all(results[key].get("new", 1001) > 1000 for key in ("en","ja"))
            assert all(r["ocr"]["matched"] for r in results.values() if "ocr" in r)
        finally:
            window.close()
