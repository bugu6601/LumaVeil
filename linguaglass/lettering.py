"""Shape one line per source and share its exact geometry across all views."""
from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import (QColor, QFont, QFontInfo, QFontMetricsF, QImage,
                           QLinearGradient, QPainter, QPainterPath, QPen, QTransform)

from .layout import overlaps, place_labels
from .types import Box, TranslatedLine


@dataclass
class Label:
    line: TranslatedLine
    box: Box
    path: QPainterPath
    cover: bool
    font_pixels: int | None = None


def _font(pixels):
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(max(1, int(pixels)))
    font.setWeight(QFont.Medium)
    return font


def _single_line(text):
    return " ".join(text.split())


def _position(path, box, align):
    ink = path.boundingRect()
    if ink.isEmpty():
        return None
    left = (box.w - ink.width()) / 2
    if align == "left":
        left = min(2, left)
    elif align == "right":
        left = max(box.w - ink.width() - 2, left)
    path.translate(box.x + left - ink.x(), box.y + box.h/2 - ink.center().y())
    return path


def _fit(text, box, pixels, align):
    """Fit in a single row. Ellipsize only once the minimum size is reached."""
    available = box.w - 3
    limit = min(pixels, max(1, math.floor(box.h * .84)))
    font = _font(limit)
    advance = QFontMetricsF(font).horizontalAdvance(text)
    if advance > available:
        floor = min(limit, 11)
        font = _font(max(floor, math.floor(limit * available / advance)))
        text = QFontMetricsF(font).elidedText(text, Qt.ElideRight, available)
    if not text or text == "…":
        return None
    path = QPainterPath()
    path.addText(0, 0, font, text)
    return _position(path, box, align)


class _SourceInk:
    """Measure visible strokes on the existing preview, in overlay coordinates."""
    def __init__(self, frame, region):
        self.frame, self.region = frame, region

    def height(self, box):
        if self.frame is None or self.frame.isNull():
            return None
        sx = self.frame.width() / self.region.w
        sy = self.frame.height() / self.region.h
        x = max(0, math.floor((box.x - self.region.x) * sx))
        y = max(0, math.floor((box.y - self.region.y) * sy))
        right = min(self.frame.width(), math.ceil((box.right - self.region.x) * sx))
        bottom = min(self.frame.height(), math.ceil((box.bottom - self.region.y) * sy))
        if right - x < 6 or bottom - y < 5:
            return None
        # Convert just the new OCR row, including the QImage's stride padding.
        gray = self.frame.copy(x, y, right - x, bottom - y).convertToFormat(QImage.Format_Grayscale8)
        patch = np.ndarray((gray.height(), gray.width()), np.uint8,
                           gray.constBits(), strides=(gray.bytesPerLine(), 1))
        # Horizontal contrast picks up strokes on both dark and light themes
        # while ignoring horizontal rules and gradual background gradients.
        edges = np.subtract(patch[:, 1:], patch[:, :-1], dtype=np.int16)
        np.abs(edges, out=edges)
        threshold = max(14, int(edges.max()) * .22)
        counts = (edges >= threshold).sum(axis=1, dtype=np.int32)
        # A single descending letter ("y", "g", ...) can contribute just
        # two edges even in a long sentence. Don't threshold by line length.
        rows = np.flatnonzero(counts >= 2)
        if len(rows) < 3:
            return None
        height = (int(rows[-1] - rows[0]) + 1) / sy
        if height < box.h * .20 or (len(rows) == len(counts) and counts.min() >= counts.max() * .6):
            return None
        return min(box.h, height)


@dataclass
class _Matched:
    """Keep the complete outline at a common em size, independent of monitor DPI."""
    path: QPainterPath
    scale: float
    estimated: bool
    em = 48

    @classmethod
    def make(cls, line, source):
        path = QPainterPath()
        path.addText(0, 0, _font(cls.em), _single_line(line.text))
        ink = path.boundingRect()
        # Tiny punctuation should not grow to the height of a full ideograph.
        height = source.height(line.box)
        scale = (height or line.box.h * .80) / max(ink.height(), cls.em * .55)
        return cls(path, scale, height is None)

    def measure(self, line):
        ink = self.path.boundingRect()
        return math.ceil(ink.width() * self.scale) + 6, min(line.box.h, ink.height() * self.scale + 4)

    def fit(self, box, align, cover, pixel):
        ink = self.path.boundingRect()
        if ink.isEmpty():
            return None
        # The outlined adjacent mode needs clearance for its 3 px stroke.
        pad_x, pad_y = (3 * pixel, pixel) if cover else (3, 3)
        scale = min(self.scale, (box.h - pad_y) / ink.height(), (box.w - pad_x) / ink.width())
        if self.em * scale < 5 * pixel:
            return None
        path = QTransform.fromScale(scale, scale).map(self.path)
        return _position(path, box, align)


def _alignment(line, lines):
    """Preserve menu columns. Single lines and centred subtitles stay centred."""
    box = line.box
    neighbours = [other.box for other in lines if other is not line
                  and abs(other.box.y - box.y) < box.h * 6 and not overlaps(other.box, box)]
    left = sum(abs(other.x - box.x) <= 3 for other in neighbours)
    right = sum(abs(other.right - box.right) <= 3 for other in neighbours)
    if left == right:
        return "center"
    return "left" if left > right else "right"


def shape_labels(lines, width, height, region, placement, font_size, *,
                 match_font=True, frame=None, cache=None, device_scale=1.0):
    # Thresholds are in physical pixels. OCR boxes are already in Qt logical
    # units, so only scale the minimums and padding, never the row height again.
    pixel = 1 / max(1.0, device_scale) if match_font else 1.0
    source = _SourceInk(frame, region or Box(0, 0, width, height))
    previous = cache.copy() if cache else {}
    if cache is None:
        cache = {}
    cache.clear()
    current, occurrences = {}, {}

    def matched(line):
        # Reuse a row when a partial batch arrives or it scrolls vertically.
        # Only the current viewport is retained, never previous screenshots.
        if line not in current:
            row = (line.source, line.text, line.box.x, line.box.w, line.box.h)
            index = occurrences.get(row, 0)
            occurrences[row] = index + 1
            # Repeated labels in separate rows may have different visible ink.
            key = row, index
            current[line] = cache[key] = previous.get(key) or _Matched.make(line, source)
        return current[line]

    pixels = QFontInfo(QFont("Microsoft YaHei UI", font_size)).pixelSize()
    if pixels < 1:
        # Qt can return -1 before resolving a font or on an offscreen device.
        # Qt's Windows logical coordinates are based on 96 dpi.
        pixels = max(1, round(font_size * 96 / 72))

    def measure(line):
        if match_font:
            return matched(line).measure(line)
        size = min(pixels, max(1, math.floor(line.box.h * .84)))
        metrics = QFontMetricsF(_font(size))
        return math.ceil(metrics.horizontalAdvance(_single_line(line.text))) + 6, min(line.box.h, size + 6)

    result = []
    for line, box in place_labels(lines, width, height, measure, mode=placement, region=region):
        fixed_unit = line.is_unit
        if not fixed_unit and (box.w < 7 * pixel or box.h < 7 * pixel):
            continue
        cover = overlaps(line.box, box)
        align = _alignment(line, lines) if cover else "center"
        font_pixels = None
        if match_font or fixed_unit:
            shape = matched(line)
            path = shape.fit(box, align, cover, 1 / max(1., device_scale) if fixed_unit else pixel)
            font_pixels = max(1, round(shape.em * shape.scale))
        else:
            path = _fit(_single_line(line.text), box, pixels, align)
        if path is not None:
            result.append(Label(line, box, path, cover, font_pixels))
    return result


def shift_labels(base, lines, width, height, region, placement):
    """Translate a complete layout from its original anchors, or request a fresh one.

    A measured scroll can have one moving group and stationary page controls.
    Keep pending rows in the geometry checks even though they have no outline.
    """
    original, labels = base
    if not labels or len(original) != len(lines):
        return None
    top, bottom = (max(0, region.y), min(height, region.bottom)) if region else (0, height)
    left, right = (max(0, region.x), min(width, region.right)) if region else (0, width)
    stationary, moving = [], []
    delta = None
    for old, new in zip(original, lines):
        a, b = old.box, new.box
        if (old.source != new.source or old.text != new.text
                or (a.x, a.w, a.h) != (b.x, b.w, b.h)
                or not (left <= a.x < a.right <= right and a.h > 0
                        and top <= a.y and a.bottom <= bottom
                        and top <= b.y and b.bottom <= bottom)):
            return None
        if b.y == a.y:
            stationary.append(a)
        else:
            dy = b.y - a.y
            if delta is not None and abs(dy - delta) > 1e-7:
                return None
            delta = dy
            moving.append((a, b))
    if stationary and moving:
        # A sidebar or sticky header can obstruct a neighbouring slot, split
        # a source margin or change a column's alignment. Re-evaluate those.
        if placement == "beside":
            return None
        for fixed in stationary:
            for a, b in moving:
                if overlaps(fixed, a) or overlaps(fixed, b):
                    return None
                if abs(fixed.x - a.x) <= 3 or abs(fixed.right - a.right) <= 3:
                    before, after = abs(fixed.y - a.y), abs(fixed.y - b.y)
                    if any((before < h * 6) != (after < h * 6) for h in (a.h, fixed.h)):
                        return None

    shifted = []
    for old, new in zip(original, lines):
        if not old.text.strip():
            continue
        if len(shifted) >= len(labels) or labels[len(shifted)].line is not old:
            return None
        label = labels[len(shifted)]
        dy = new.box.y - old.box.y
        box = label.box
        if placement == "beside" and (label.cover or box.y + dy < top or box.bottom + dy > bottom):
            return None
        if not dy:
            shifted.append(label)
            continue
        if label.cover:
            # Use the current source coordinates, keeping only any margin
            # shared by adjacent OCR boxes from the original placement.
            y = new.box.y + (box.y - old.box.y)
            end = new.box.bottom + (box.bottom - old.box.bottom)
            target = Box(box.x, y, box.w, end - y)
        else:
            target = Box(box.x, new.box.y + (new.box.h - box.h) / 2, box.w, box.h)
        shifted.append(Label(new, target, label.path.translated(0, target.y - box.y),
                             label.cover, label.font_pixels))
    return shifted


def _edge_samples(frame, region, box):
    width, height = frame.width(), frame.height()
    sx, sy = width / region.w, height / region.h
    top = (box.y - region.y) * sy
    bottom = (box.bottom - region.y) * sy
    ys = [min(height-1, max(0, int(y))) for y in
          (top-1, top, top+1, bottom-2, bottom-1, bottom)]
    count = min(12, max(2, round(box.w / 42)))
    xs = [min(width-1, max(0, int((box.x - region.x + 2 + i/(count-1) * (box.w-4)) * sx)))
          for i in range(count)]
    return xs, ys


def _gradient(box, colors):
    gradient = QLinearGradient(box.x, box.y, box.right, box.y)
    count = len(colors)
    brightness = 0
    for i, color in enumerate(colors):
        gradient.setColorAt(i / (count - 1), color)
        brightness += .2126 * color.red() + .7152 * color.green() + .0722 * color.blue()
    return gradient, QColor("#101317" if brightness/count > 130 else "#ffffff")


def _background(frame: QImage, region: Box, box: Box):
    """Sample opposite edges. A median rejects isolated strokes and highlights."""
    if frame.isNull():
        return QColor("#17202b"), QColor("#ffffff")
    xs, ys = _edge_samples(frame, region, box)
    colors = [sorted((frame.pixelColor(x, y) for y in ys), key=QColor.lightness)[2] for x in xs]
    return _gradient(box, colors)


def _backgrounds(frame, region, boxes):
    """Sample only the current preview's edge pixels, in one batch for dense pages."""
    if len(boxes) < 6 or frame.format() != QImage.Format_BGR888:
        for box in boxes:
            yield _background(frame, region, box)
        return
    image = np.ndarray((frame.height(), frame.width(), 3), np.uint8, frame.constBits(),
                       strides=(frame.bytesPerLine(), 3, 1))
    xs, ys, counts = [], [], []
    for box in boxes:
        columns, rows = _edge_samples(frame, region, box)
        counts.append(len(columns))
        xs.append(columns + [columns[-1]] * (12 - len(columns)))
        ys.append(rows)
    pixels = image[np.asarray(ys)[:, None, :], np.asarray(xs)[:, :, None]]
    # QColor.lightness rounds half upwards. Preserve the original edge order
    # among equally bright samples, including samples of different hues.
    b, g, r = pixels[..., 0], pixels[..., 1], pixels[..., 2]
    high = np.maximum(np.maximum(b, g), r).astype(np.uint16)
    low = np.minimum(np.minimum(b, g), r)
    median = np.argsort((high + low + 1) // 2, kind="stable")[..., 2]
    rgb = pixels[np.arange(len(boxes))[:, None], np.arange(12), median, ::-1]
    flat = (rgb == rgb[:, :1]).all(axis=(1, 2))
    for box, count, row, solid in zip(boxes, counts, rgb.tolist(), flat):
        if solid:
            red, green, blue = row[0]
            bright = .2126 * red + .7152 * green + .0722 * blue > 130
            yield QColor(red, green, blue), QColor("#101317" if bright else "#ffffff")
        else:
            yield _gradient(box, [QColor(*v) for v in row[:count]])


def paint_labels(painter: QPainter, labels, frame: QImage, region: Box):
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    stroke = QPen(QColor(5, 12, 18, 235), 3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    transform = painter.deviceTransform()
    inverse, _ = transform.inverted()
    backgrounds = _backgrounds(frame, region, [label.box for label in labels if label.cover])
    for label in labels:
        box = label.box
        rect = QRectF(box.x, box.y, box.w, box.h)
        if label.cover:
            background, ink = next(backgrounds)
            # A fractional fill would reveal the original glyphs at the edges.
            # A physical 62 px coordinate can return from fractional-DPI
            # mapping as 61.99999999999. Don't flicker one extra pixel.
            pixels = transform.mapRect(rect).adjusted(1e-7, 1e-7, -1e-7, -1e-7).toAlignedRect()
            painter.setRenderHint(QPainter.Antialiasing, False)
            painter.fillRect(inverse.mapRect(QRectF(pixels)), background)
            painter.setRenderHint(QPainter.Antialiasing)
        else:
            ink = QColor("#ffffff")
            painter.strokePath(label.path, stroke)
        painter.fillPath(label.path, ink)
    painter.restore()
