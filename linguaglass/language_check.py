"""Check local CPU OCR and translation with generated subtitles, never desktop capture."""
from __future__ import annotations

import gc
import json
from pathlib import Path
import re
import socket
import sys
from time import perf_counter
from unicodedata import normalize

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .languages import LANGUAGES
from .ocr import OCRService
from .ocr_decode import OCR_SOURCES, is_source_candidate
from .translation import LocalTranslator


SAMPLES = {
    "en": "Open the door to continue.",
    "zh": "打开门继续前进。",
    "ja": "ドアを開けてください。",
    "ko": "계속하려면 문을 여세요.",
    "fr": "Ouvrez la porte pour continuer.",
    "de": "Öffne die Tür, um fortzufahren.",
    "es": "Abre la puerta para continuar.",
    "ru": "Откройте дверь, чтобы продолжить.",
    "it": "Apri la porta per continuare.",
    "pt": "Abra a porta para continuar.",
    "nl": "Open de deur om verder te gaan.",
    "pl": "Otwórz drzwi, aby kontynuować.",
    "uk": "Відкрийте двері, щоб продовжити.",
    "tr": "Devam etmek için kapıyı açın.",
    "id": "Buka pintu untuk melanjutkan.",
    "ms": "Buka pintu untuk meneruskan.",
    "sv": "Öppna dörren för att fortsätta.",
    "da": "Åbn døren for at fortsætte.",
    "no": "Åpne døren for å fortsette.",
    "fi": "Avaa ovi jatkaaksesi.",
    "cs": "Otevřete dveře a pokračujte.",
    "ro": "Deschide ușa pentru a continua.",
    "hu": "A folytatáshoz nyissa ki az ajtót.",
}

# Independent vocabulary cues. They can flag suspicious outputs but cannot
# establish grammatical correctness, meaning, or the exact target language.
KEYWORDS = {
    "en": ("open", "door"), "zh": ("[开開]", "[门門]"), "ja": ("開|あけ", "ドア|扉|戸"),
    "ko": ("열|여세|엽|여십|여는|여십시오", "문"), "fr": ("ouvr", "porte"),
    "de": ("öffn", "tür"), "es": ("abr", "puerta"), "ru": ("откр", "двер"),
    "it": ("apr", "porta"), "pt": ("abr", "porta"), "nl": ("open", "deur"),
    "pl": ("otw", "drzwi"), "uk": ("відкр|відчин", "двер"),
    "tr": ("aç", "kapı"), "id": ("buka", "pintu"), "ms": ("buka", "pintu"),
    "sv": ("öpp", "dörr"), "da": ("åbn", "dør"), "no": ("åpn|opn", "dør"),
    "fi": ("ava", "ovi|ove"), "cs": ("otev", "dveř"), "ro": ("deschi", "u[șş]"),
    "hu": ("nyi", "ajt"),
}
FONTS = {"zh": "msyh.ttc", "ja": "YuGothM.ttc", "ko": "malgun.ttf"}
# Avoid adjacent language pairs where a literal copy is a valid translation.
ORDER = "en zh ja ko fr de es ru it pt nl pl uk tr id sv ms da fi no cs ro hu".split()
PAIRS = list(zip(ORDER, ORDER[1:] + ORDER[:1])) + [
    ("zh", "en"), ("ja", "zh"), ("ko", "zh"), ("fr", "zh"), ("ru", "zh")]


def text_key(text):
    return re.sub(r"\W", "", normalize("NFC", text).casefold())


def elapsed(start):
    return round((perf_counter() - start) * 1000, 2)


def exercise(record):
    source, target = record["source"], record["target"]
    phrase = SAMPLES[source]
    record.update(input=phrase, font=FONTS.get(source, "arial.ttf"))
    frame = Image.new("RGB", (900, 140), (22, 24, 36))
    font = ImageFont.truetype(record["font"], 36)
    ImageDraw.Draw(frame).text((48, 33), phrase, font=font, fill="white")
    pixels = np.asarray(frame)[:, :, ::-1].copy()
    start = perf_counter()
    reader = OCRService(source=source, device="cpu")
    lines = reader(pixels)
    recognized = " ".join(line.text for line in lines)
    record.update(ocr=recognized, ocr_with_load_ms=elapsed(start), ocr_backend=reader.backend)
    if not recognized:
        raise ValueError("No text recognized")
    start = perf_counter()
    # A fresh translator checks routing, tokenization and an empty cache per
    # pair. Let the previous instance release its large model before reloading.
    translator = LocalTranslator(source=source, target=target, device="cpu")
    record["translator_load_ms"] = elapsed(start)
    start = perf_counter()
    output, = translator.translate([recognized])
    record.update(output=output, translation_ms=elapsed(start), backend=translator.backend)
    first_hits = translator.cache_hits
    repeated = translator.translate([recognized])
    checks = {
        "cpu": reader.device == "cpu" and translator.device == "cpu",
        "ocr_matches_ignoring_punctuation": text_key(phrase) == text_key(recognized),
        "requested_pair": translator.pair == (source, target),
        "cache_isolated_and_reused": first_hits == 0 and translator.cache_hits == 1
                                     and translator.translated_lines == 1 and repeated == [output],
        "no_model_markers": not re.search(r"__[a-z]+__|<unk>|</?s>|▁|�", output),
        "target_script": is_source_candidate(output, target),
        "not_copy": text_key(output) != text_key(recognized),
    }
    record["checks"] = checks
    record["runtime_passed"] = all(checks.values())
    record["keyword_check"] = dict(zip(
        ("open", "door"), (bool(re.search(pattern, output, re.I)) for pattern in KEYWORDS[target])))
    record["needs_review"] = not record["runtime_passed"] or not all(record["keyword_check"].values())


def check_languages(output):
    if set(ORDER) != set(LANGUAGES) or not set(ORDER) <= OCR_SOURCES:
        raise ValueError("Language verification samples must match all selectable languages")
    dest = Path(output).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "passed": False, "device": "cpu", "languages": len(ORDER), "directions": len(PAIRS),
        "method": "Generated 900x140 subtitles, Python socket connections disabled, new model per pair",
        "scope": "Runtime and writing-system checks. Keyword matches alone do not prove translation quality.",
        "results": [],
    }
    def no_network(*args, **kwargs):
        raise RuntimeError("Network disabled during verification")

    original_connect = socket.socket.connect
    socket.socket.connect = no_network
    try:
        for source, target in PAIRS:
            row = {"source": source, "target": target, "runtime_passed": False, "needs_review": True}
            try:
                exercise(row)
            except Exception as exc:
                row["error"] = f"{type(exc).__name__}: {exc}"
            report["results"].append(row)
            if sys.stdout is not None:
                print(source, target, row.get("output", row.get("error")),
                      "review" if row["needs_review"] else "ok", flush=True)
            gc.collect()
    finally:
        socket.socket.connect = original_connect
    report["runtime_passed"] = sum(row["runtime_passed"] for row in report["results"])
    report["review"] = [f"{r['source']}->{r['target']}" for r in report["results"] if r["needs_review"]]
    report["passed"] = report["runtime_passed"] == len(PAIRS) and not report["review"]
    dest.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if sys.stdout is not None:
        print(dest, report["runtime_passed"], "/", len(PAIRS), "review", report["review"], flush=True)
    return 0 if report["passed"] else 1
