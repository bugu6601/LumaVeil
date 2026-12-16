"""Suppress small OCR box jitter without delaying new or moving text."""
from __future__ import annotations

from .types import Box, TranslatedLine


class AnchorTracker:
    """Keep only the previous frame's source anchors, never its translations."""

    def __init__(self, tolerance: float = 2.0):
        # Tolerance is in the same coordinate system as the OCR boxes.
        self.tolerance = tolerance
        self._anchors: list[tuple[str, Box]] = []

    def clear(self) -> None:
        self._anchors.clear()

    def update(self, lines: list[TranslatedLine]) -> list[TranslatedLine]:
        pairs = []
        for i, line in enumerate(lines):
            box = line.box
            for j, (source, anchor) in enumerate(self._anchors):
                if source != line.source:
                    continue
                # Constrain both edges as well as the dimensions. An origin
                # shift and a width change should not compound at the far edge.
                delta = (box.x - anchor.x, box.y - anchor.y,
                         box.right - anchor.right, box.bottom - anchor.bottom,
                         box.w - anchor.w, box.h - anchor.h)
                if max(map(abs, delta)) <= self.tolerance:
                    pairs.append((sum(v * v for v in delta), i, j))

        # Assign the nearest repeated labels first, regardless of OCR order.
        result = list(lines)
        assigned, used = set(), set()
        for _, i, j in sorted(pairs):
            if i in assigned or j in used:
                continue
            result[i] = TranslatedLine(lines[i].source, lines[i].text, self._anchors[j][1], lines[i].is_unit)
            assigned.add(i)
            used.add(j)

        # Compare the next sample with the displayed anchor. Even very slow
        # motion leaves the deadband eventually, and missing rows expire now.
        self._anchors = [(line.source, line.box) for line in result]
        return result
