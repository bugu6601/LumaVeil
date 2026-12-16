"""Keep every translated label on the same row as its source."""
from __future__ import annotations

import math
from collections.abc import Callable

from .types import Box, TranslatedLine


def overlaps(a: Box, b: Box, gap: float = 0) -> bool:
    """Strict rectangle intersection. Touching edges do not overlap."""
    return (a.x < b.right + gap and a.right + gap > b.x
            and a.y < b.bottom + gap and a.bottom + gap > b.y)


def _valid(box: Box) -> bool:
    return all(math.isfinite(v) for v in (box.x, box.y, box.w, box.h)) and box.w > 0 and box.h > 0


def _clip(box: Box, bounds: Box) -> Box:
    x, y = max(box.x, bounds.x), max(box.y, bounds.y)
    return Box(x, y, min(box.right, bounds.right) - x, min(box.bottom, bounds.bottom) - y)


def _separate(first: Box, second: Box) -> tuple[Box, Box]:
    """Split overlapping OCR margins, without moving either row to new space."""
    if not overlaps(first, second):
        return first, second
    dx = min(first.right, second.right) - max(first.x, second.x)
    dy = min(first.bottom, second.bottom) - max(first.y, second.y)
    if dy <= min(first.h, second.h) * .35:
        if first.y > second.y:
            return _separate(second, first)[::-1]
        edge = (first.bottom + second.y) / 2
        return (Box(first.x, first.y, first.w, edge - first.y),
                Box(second.x, edge, second.w, second.bottom - edge))
    if dx <= min(first.w, second.w) * .35:
        if first.x > second.x:
            return _separate(second, first)[::-1]
        edge = (first.right + second.x) / 2
        return (Box(first.x, first.y, edge - first.x, first.h),
                Box(edge, second.y, second.right - edge, second.h))
    # Substantial overlap usually indicates duplicate OCR results.
    return first, second


def place_labels(
    lines: list[TranslatedLine], width: float, height: float,
    measure: Callable[[TranslatedLine], tuple[float, float]], gap: float = 5,
    *, mode: str = "replace", region: Box | None = None,
) -> list[tuple[TranslatedLine, Box]]:
    viewport = Box(0, 0, width, height)
    if not _valid(viewport) or (region is not None and not _valid(region)):
        return []
    bounds = _clip(region, viewport) if region else viewport
    gap = max(0.0, gap) if math.isfinite(gap) else 5.0
    originals = [line.box for line in lines if _valid(line.box)]
    rows = [(line, _clip(line.box, bounds)) for line in lines
            if _valid(line.box) and overlaps(line.box, bounds)]
    # Preserve pending source rows too, so a late translation cannot displace a neighbour.
    for i, (line, box) in enumerate(rows):
        for j in range(i):
            other, prev = rows[j]
            prev, box = _separate(prev, box)
            rows[j] = other, prev
        rows[i] = line, box

    placed: list[tuple[TranslatedLine, Box]] = []
    shown = []
    for line, cover in rows:
        if not line.text.strip() or not _valid(cover):
            continue
        if any(overlaps(cover, original) for original in shown):
            continue
        target = cover
        if mode == "beside" and not line.is_unit:
            w, h = measure(line)
            src = line.box
            y = src.y + (src.h - h) / 2
            for x in (src.right + gap, src.x - gap - w):
                candidate = Box(x, y, w, h)
                if (not _valid(candidate) or x < bounds.x or y < bounds.y
                        or candidate.right > bounds.right or candidate.bottom > bounds.bottom):
                    continue
                if any(overlaps(candidate, other) for other in originals):
                    continue
                if any(overlaps(candidate, other, 1) for _, other in placed):
                    continue
                target = candidate
                break
        if not any(overlaps(target, other) for _, other in placed):
            placed.append((line, target))
            shown.append(cover)
    return placed
