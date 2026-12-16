"""Normalize RapidOCR output and restore screen coordinates."""
import re
from unicodedata import normalize

import numpy as np

from .types import Box, OCRLine


# Keep rendering, translation and scroll tracking bounded. In a viewport
# exceeding this budget, include the first and last rows as well as the body.
MAX_VISIBLE_LINES = 192


def spread_indices(count: int, limit: int) -> list[int]:
    if count <= 0 or limit <= 0:
        return []
    if count <= limit:
        return list(range(count))
    if limit == 1:
        return [count - 1]
    return [round(i * (count - 1) / (limit - 1)) for i in range(limit)]


def limit_rows(rows, limit=MAX_VISIBLE_LINES):
    """Take an evenly spaced sample of an already sorted sequence."""
    if len(rows) <= limit:
        return rows
    return [rows[i] for i in spread_indices(len(rows), limit)]


def normalize_text(text: str) -> str:
    return normalize("NFC", " ".join(str(text).split()))


def separate_icons(frame, rows):
    """Trim an isolated, solid icon misread as a square before a list item."""
    import cv2
    output = rows
    for i, row in enumerate(rows):
        if row.text[:1] not in "■□▪◼◻▣◆口▮":
            continue
        text = row.text[1:].lstrip()
        if not text or not text[0].isascii() or not text[0].isalpha():
            continue
        b = row.box
        if b.h < 10 or b.h > 190 or b.w < b.h:
            continue
        x, y = max(0, int(b.x)), max(0, int(b.y))
        tile = frame[y:int(b.bottom), x:int(min(b.right, x + 2*b.h))]
        if not tile.size:
            continue
        gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY) if tile.ndim == 3 else tile
        ink = cv2.threshold(cv2.absdiff(gray, int(np.median(gray[0]))), 35, 255, cv2.THRESH_BINARY)[1]
        _, _, stats, _ = cv2.connectedComponentsWithStats(ink)
        for left, top, w, h, area in stats[1:]:
            if (left > b.h*.45 or not .30*b.h <= w <= 1.2*b.h or
                    h < b.h*.25 or not .65*h <= w <= 1.8*h or area < w*h*.48):
                continue
            right = int(left+w)
            gap = np.flatnonzero(ink[:, right:].any(axis=0))
            if not gap.size or gap[0] < 2:
                continue
            start = x + right + int(gap[0]//2)
            if start >= b.right - 3:
                continue
            if output is rows:
                output = list(rows)
            output[i] = OCRLine(text, Box(start, b.y, b.right-start, b.h), row.confidence)
            break
    return output


_CURSOR_LABEL = re.compile(
    r"(?:TRAE(?: *CN)?|NVIDIA|AMD|Intel|Microsoft(?: Edge)?|Google(?: Chrome)?|Firefox|Steam|Discord)"
    r" *[Il1|丨]", re.I | re.ASCII)


def without_label_carets(frame, rows):
    """Remove a tall isolated cursor mistaken for the last letter of a known title.

    Work on the original pixels, before a partial OCR result can reach the
    translation queue. A matching name by itself is never sufficient.
    """
    output = rows
    for i, row in enumerate(rows):
        if (row.text[-1:] not in "Il1|丨" or len(row.text) > 24
                or not _CURSOR_LABEL.fullmatch(row.text)):
            continue
        box = row.box
        if not 12 <= box.h <= 240 or not 20 <= box.w <= 1500:
            continue
        left = max(0, int(box.x))
        tile = frame[max(0, int(box.y)):int(box.bottom), left:int(box.right)]
        if tile.size == 0:
            continue
        import cv2
        gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY) if tile.ndim == 3 else tile
        bg = int(np.median(gray[0]))
        ink = cv2.threshold(cv2.absdiff(gray, bg), 48, 255, cv2.THRESH_BINARY)[1]
        cols = np.flatnonzero(ink.any(axis=0))
        gaps = np.flatnonzero(np.diff(cols) >= 3)
        if not gaps.size:
            continue
        x, end = int(cols[gaps[-1] + 1]), int(cols[-1]) + 1
        if x < .72 * box.w or end - x > max(3, .085 * box.h):
            continue
        bar = ink[:, x:end]
        _, _, _, height = cv2.boundingRect(bar)
        body_height = cv2.boundingRect(ink[:, :x])[3]
        if (body_height < 7 or height < body_height + 2
                or cv2.countNonZero(bar) != height * (end - x)):
            continue
        if output is rows:
            output = list(rows)
        output[i] = OCRLine(row.text[:-1].rstrip(), Box(box.x, box.y, x, box.h), row.confidence)
    return output


# Select a script, not a guessed language: a Latin line can be English,
# French or German. Only the selected translation model decides its language.
_LATIN = re.compile(r"[A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ]")
_HAN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa\uff66-\uff9d]")
_HANGUL = re.compile(r"[\u1100-\u11ff\u3131-\u318e\uac00-\ud7a3]")
_CYRILLIC = re.compile(r"[А-Яа-яЁёІіЇїЄєҐґЎў]")
_LATIN_SOURCES = frozenset("en fr de es it pt nl pl tr id ms sv da no fi cs ro hu".split())
OCR_SOURCES = _LATIN_SOURCES | {"zh", "ja", "ko", "ru", "uk"}


def is_source_candidate(text: str, source: str) -> bool:
    if source in _LATIN_SOURCES:
        count = len(_LATIN.findall(text))
        return count >= 2 and sum(len(script.findall(text)) for script in
                                  (_HAN, _KANA, _HANGUL, _CYRILLIC)) < max(2, count // 3)
    if source == "zh":
        return bool(_HAN.search(text) and not _KANA.search(text))
    if source == "ja":
        # Menus such as 設定 and 保存 can consist entirely of kanji.
        return bool(_KANA.search(text) or _HAN.search(text))
    if source == "ko":
        return bool(_HANGUL.search(text))
    if source in ("ru", "uk"):
        return bool(_CYRILLIC.search(text))
    raise ValueError("不支持的原文语言")


def is_english_candidate(text: str) -> bool:
    return is_source_candidate(text, "en")


_READOUT = re.compile(r"[+−-]?\d[\d\s:.,，]*[%％]?")


def screen_candidate(text, source):
    """Allow complete mixed-language rates even when the Latin part is just B."""
    if is_source_candidate(text, source):
        return True
    if source == "en" and "秒" in text and any(c in text for c in "bBＢｂ"):
        from .dynamic import classify
        plan = classify(text, ("en", "zh"))
        return bool(plan and not plan.skip and plan.key.startswith(("rate:", "label:")))
    return False


def decode_ocr_result(result, scale: float = 1.0, source: str = "en", *,
                      meters=None, covered=None) -> list[OCRLine]:
    """Convert RapidOCR's result and restore the original physical coordinates."""
    if result is None or getattr(result, "boxes", None) is None:
        return []
    texts = getattr(result, "txts", None)
    if texts is None:
        return []
    scores = getattr(result, "scores", None)
    if scores is None:
        scores = [1.0] * len(texts)
    lines: list[OCRLine] = []
    for points, text, confidence in zip(result.boxes, texts, scores):
        text = normalize_text(text)
        confidence = float(confidence)
        if confidence < 0.60:
            continue
        accepted = screen_candidate(text, source)
        counter = not accepted and confidence >= .85 and _READOUT.fullmatch(text)
        if (not accepted and not (meters is not None and counter)
                and not (covered is not None and text and (counter or confidence >= .96))):
            continue
        points = np.asarray(points, dtype=float) / scale
        x, y = points.min(axis=0)
        right, bottom = points.max(axis=0)
        if right <= x or bottom <= y:
            continue
        row = OCRLine(text, Box(float(x), float(y), float(right - x), float(bottom - y)), confidence)
        # Pure percentages do not belong to a source language. Their boxes
        # can suppress redundant scans without taking a slot from real text.
        if accepted:
            lines.append(row)
        else:
            if counter and meters is not None:
                meters.append(row)
            if covered is not None:
                # High confidence, but deliberately not a translatable row.
                # Keep only its rectangle to avoid another crop of the same cell.
                covered.append(row.box)
    return limit_rows(sorted(lines, key=lambda line: (line.box.y, line.box.x)))
