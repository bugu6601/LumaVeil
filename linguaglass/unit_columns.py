"""Track repeated unit glyphs, independently of the changing numbers to their left."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re

import numpy as np

from .dynamic import classify
from .types import Box, TranslatedLine

# Require a complete measurement. This never splits prose, filenames or identifiers.
_VALUE = re.compile(r"(?P<num>\d(?:[\d.,，\u202f ]{0,19}\d)?)\s*"
                    r"(?P<unit>[kKMGTPE]?i?[Bb](?:\s*(?:[/／]\s*(?:s|秒)|ps))?)")
_CAPACITY = {"": "", "k": "千", "m": "兆", "g": "吉", "t": "太", "p": "拍", "e": "艾"}


@lru_cache(maxsize=128)
def unit_text(unit):
    if not 1 <= len(unit) <= 12 or not unit[0].isalpha() or not _VALUE.fullmatch("1 " + unit):
        return ""
    if unit.endswith(("s", "秒")):
        plan = classify(unit, ("en", "zh"))
        return plan.prefix if plan and not plan.skip and not plan.parts else ""
    prefix = unit[:-1].lower()
    if prefix.endswith("i"):
        return ""
    return _CAPACITY[prefix] + ("字节" if unit[-1] == "B" else "比特")


def _gray(frame):
    import cv2
    return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame


def matches_unit(x, y, right, bottom, unit):
    """Allow OCR padding in rescaled partial scans, never a neighbouring row or a long label."""
    mid = unit.y + unit.h * .5
    return (y < mid < bottom and x < unit.x + unit.w * .5 < right
            and abs((y + bottom) * .5 - mid) <= .65 * unit.h
            and -.65 * unit.h < right - unit.right < 1.15 * unit.h
            and right - x < unit.w + 6.8 * unit.h and bottom - y < 3.3 * unit.h)


@dataclass(eq=False)
class _Column:
    unit: str
    x: int
    pixels: np.ndarray
    last: np.ndarray | None = None
    boxes: list | None = None

    def locate(self, image):
        """Normalised correlation tolerates changing heat-map colours, not new letters."""
        import cv2
        h, w = self.pixels.shape
        left = max(self.x - 2, 0)
        strip = _gray(image[:, left:self.x+w+2])
        if strip.shape[1] < w or strip.shape[0] < h:
            return []
        # The number is outside this narrow strip. Reuse its coordinates
        # without searching the column again if all pixels still match.
        if (self.last is not None and self.last.shape == strip.shape and
                cv2.norm(self.last, strip, cv2.NORM_INF) <= 8):
            return self.boxes
        self.last = strip if not np.shares_memory(strip, image) else strip.copy()
        scores = cv2.matchTemplate(strip, self.pixels, cv2.TM_CCOEFF_NORMED)
        ys = np.flatnonzero(scores.max(axis=1) >= .91)
        result = []
        for y in ys:
            y = int(y)
            if result and y - result[-1].y < h:
                continue
            x = left + int(scores[y].argmax())
            result.append(Box(x, y, w, h))
        self.boxes = result
        return result


def _sample(frame, row, match):
    """Locate the actual word gap in physical pixels. Never guess a split by character count."""
    import cv2
    box = row.box
    left, top = max(0, int(box.x)), max(0, int(box.y))
    if not (14 <= box.w <= 680 and 9 <= box.h <= 164):
        return None
    tile = _gray(frame[top:round(box.bottom), left:round(box.right)])
    if tile.size < 90:
        return None
    # Uniform panels, either theme. Exclude border strokes and separators.
    median = int(np.median(tile))
    diff = cv2.absdiff(tile, median)
    peak = int(diff.max())
    if peak < 46:
        return None
    ink = np.uint8(diff > max(30, .42 * peak))
    ink[ink.sum(axis=1) > .92 * ink.shape[1]] = 0
    ink[:, ink.sum(axis=0) > .94 * ink.shape[0]] = 0
    cols = np.flatnonzero(ink.any(axis=0))
    if len(cols) < 8:
        return None
    gaps = np.diff(cols)
    unit = re.sub(r"\s+", "", match["unit"]).replace("／", "/")
    number = match["num"]
    # A narrow decimal point also creates gaps. Prefer the wider space
    # between the number and the first unit glyph.
    proportion = sum(.5 if c in "., " else 1 for c in number)
    expected = proportion / (proportion + len(unit) + .4)
    position = ((cols[:-1] + cols[1:]) * .5 - cols[0]) / (cols[-1] - cols[0])
    distance = abs(position - expected)
    k = int((gaps - distance * tile.shape[0] * .5).argmax())
    if distance[k] > .22 or gaps[k] < 3:
        return None
    x = int(cols[k+1])
    _, y, width, height = cv2.boundingRect(ink[:, x:])
    if height < 6 or not .32 * len(unit) <= width / height <= 1.52 * len(unit):
        return None
    margin = max(1, min(4, round(height * .12)))
    x = max(x - margin, int(cols[k]) + 2)
    right = min(tile.shape[1], int(cols[-1]) + 1 + margin)
    y0, end = max(0, y-margin), min(len(tile), y+height+margin)
    return _Column(unit, left + x, tile[y0:end, x:right].copy())


class UnitColumns:
    """Small session-local templates. No numeric value is ever drawn or cached here."""

    def __init__(self):
        self.columns = []
        self.lines = []
        self._mask = None
        self._checked = 0.
        self._shape = None
        self._tried = set()
        self._matched = None

    def learn(self, frame, rows, lookup, *, first=False):
        if first:
            self._tried.clear()
        for row in rows:
            if not row.text[:1].isdigit() or not (m := _VALUE.fullmatch(row.text)):
                continue
            key = row.box, row.text
            if key in self._tried or len(self.columns) >= 10:
                continue
            self._tried.add(key)
            unit = re.sub(r"\s+", "", m["unit"]).replace("／", "/")
            if (not unit_text(unit) or (lookup and lookup(row.text))
                    or any(c.unit == unit and abs(c.x + c.pixels.shape[1] - row.box.right) < row.box.h * .65
                           for c in self.columns)):
                continue
            col = _sample(frame, row, m)
            if col is None:
                continue
            boxes = col.locate(frame)
            if len(boxes) < 3 or any(abs(c.x-col.x) < 5 and c.unit == unit for c in self.columns):
                continue
            self.columns.append(col)
            self._shape = frame.shape[:2]
            self._matched = None

    def refresh(self, frame, lookup, *, force=False):
        # Reuse a projection across incremental callbacks on one captured
        # frame. Keep a weak reference so we never pin a desktop buffer.
        if not self.columns or (not force and self._matched and self._matched() is frame):
            return False
        from weakref import ref
        self._matched = ref(frame)
        lines, active = [], []
        if self._shape == frame.shape[:2]:
            for col in self.columns:
                boxes = col.locate(frame)
                if not boxes:
                    continue
                active.append(col)
                value = (lookup and lookup(col.unit)) or unit_text(col.unit)
                lines.extend(TranslatedLine(col.unit, value, b, is_unit=True) for b in boxes)
        self.columns = active
        lines.sort(key=lambda l: (l.box.y, l.box.x))
        if lines == self.lines:
            return False
        self.lines = lines
        if not lines:
            self._mask = None
        return True

    def covers(self, row, top=0):
        b = row.box
        return any(matches_unit(b.x, b.y+top, b.right, b.bottom+top, line.box) for line in self.lines)

    def separate(self, rows, lookup, top=0):
        if not self.lines:
            return rows
        return [row for row in rows if not (self.covers(row, top) and not (lookup and lookup(row.text)))]

    def append(self, lines):
        if not self.lines:
            return lines
        # A user-corrected whole reading takes precedence over a unit.
        reserved = [row.box for row in lines if row.source[:1].isdigit()
                    and _VALUE.fullmatch(row.source)]
        if not reserved:
            return lines + self.lines
        return lines + [u for u in self.lines if not any(
            b.x < u.box.x+u.box.w*.5 < b.right and b.y < u.box.y+u.box.h*.5 < b.bottom
            for b in reserved)]

    def remember(self, image, scale, rows, meters, now):
        """A number-only change may skip OCR, but not validation of the actual unit ink."""
        if not self.lines:
            return
        mask = np.ones(image.shape, np.uint8)
        for row in [*meters, *rows]:
            b = row.box
            if not (row.text[:1].isdigit() and (row.text.endswith(("%", "％")) or _VALUE.fullmatch(row.text))
                    or re.fullmatch(r"GPU *\d+ *[-–] *(?:3D|Copy|Video (?:Decode|Encode))", row.text, re.I)):
                continue
            self._erase(mask, b, scale)
        for line in self.lines:
            self._erase(mask, line.box, scale)
        # Never ignore labels beside the numeric fields.
        for row in rows:
            if _VALUE.fullmatch(row.text) or row.text.startswith("GPU "):
                continue
            b = row.box
            mask[max(0, int(b.y)):round(b.bottom), max(0, int(b.x*scale)):round(b.right*scale)] = 1
        self._mask = mask
        self._checked = now

    @staticmethod
    def _erase(mask, b, scale):
        margin = int(b.h * .65)
        left = max(0, int((b.right - max(b.w, 5.3*b.h)) * scale))
        right = round((b.right + b.h * .7) * scale)
        mask[max(0,int(b.y)-margin):round(b.bottom)+margin, left:right] = 0

    def only_values(self, previous, sample, now):
        import cv2
        return (self._mask is not None and previous is not None and now - self._checked < 3.
                and previous.shape == sample.shape == self._mask.shape
                and cv2.norm(previous, sample, cv2.NORM_INF, mask=self._mask) <= 8)
