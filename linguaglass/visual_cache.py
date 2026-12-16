"""Bounded OCR reuse for one capture session. The pipeline serializes access."""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil, floor, isfinite

import numpy as np

from .types import OCRLine


@dataclass(frozen=True, slots=True, eq=False)
class _Scene:
    sample: bytes
    image: np.ndarray
    rows: tuple[OCRLine, ...]


def _sample(image):
    # A few complete scanlines are cheap to copy even on a high-DPI screen.
    # They only reject misses. A hit always compares every thumbnail pixel.
    return image[::max(1, len(image) // 24)].tobytes()


def _outside_mask(shape, rows, protected, scale):
    """Leave all pixels except the interiors of small value fields unmasked."""
    fields = set(protected)
    if not fields:
        return None
    h, w = shape
    outside = np.ones(shape, dtype=np.uint8)
    others = []
    for row in rows:
        b = row.box
        if not all(map(isfinite, (b.x, b.y, b.right, b.bottom))):
            return None
        if row in fields:
            # Width alone is resampled. Do not exempt partially covered pixels
            # or enlarge the field to make room for a changing digit count.
            x, r = ceil(b.x * scale), floor(b.right * scale)
            y, end = ceil(b.y), floor(b.bottom)
            if (0 <= x < r <= w and 0 <= y < end <= h and end - y <= 96
                    and (r - x) * (end - y) <= .08 * h * w):
                outside[y:end, x:r] = 0
                continue
        others.append(b)
    # A neighbouring label (or an overlapping OCR box) always takes priority.
    for b in others:
        outside[max(0, floor(b.y)):max(0, ceil(b.bottom)),
                max(0, floor(b.x * scale)):max(0, ceil(b.right * scale))] = 1
    import cv2
    covered = outside.size - cv2.countNonZero(outside)
    return outside if 0 < covered <= .25 * outside.size else None


class VisualCache:
    """Store raw OCR results, never translations or partial scan coverage."""

    RECHECK = .45

    def __init__(self):
        self._scenes: list[_Scene] = []
        self._scale = None
        self._outside = None
        self._scanned = 0.

    def _find(self, image, sample):
        for scene in self._scenes:
            if scene.sample == sample:
                import cv2
                if cv2.norm(image, scene.image, cv2.NORM_INF) == 0:
                    return scene
        return None

    def remember(self, image, rows, protected, scale, now, *, meters=()):
        """Record one full recognition. A repeat replaces its previous reading."""
        self._outside = None
        if (image is None or image.ndim != 2 or not image.size or image.dtype != np.uint8
                or not 0 < scale <= 1):
            self._scenes.clear()
            return
        if self._scenes and (self._scale != scale or image.shape != self._scenes[0].image.shape):
            self._scenes.clear()
        self._scale = scale
        sample = _sample(image)
        old = self._find(image, sample)
        if old is not None:
            self._scenes.remove(old)
        rows = tuple(rows)
        if not rows and not meters:
            return
        pixels = old.image if old is not None else image.copy()
        self._scenes.insert(0, _Scene(sample, pixels, rows))
        del self._scenes[4:]
        if meters:
            self._outside = _outside_mask(image.shape, (*rows, *meters), (*protected, *meters), scale)
        else:
            self._outside = _outside_mask(image.shape, rows, protected, scale)
        self._scanned = now

    def lookup(self, image):
        if (not self._scenes or image is None or image.shape != self._scenes[0].image.shape
                or image.dtype != np.uint8):
            return None
        scene = self._find(image, _sample(image))
        return scene.rows if scene is not None else None

    def only_counters(self, image, now):
        """Defer only changes confined to protected fields, never advance the deadline."""
        if (self._outside is None or not self._scanned <= now < self._scanned + self.RECHECK
                or image is None or image.shape != self._outside.shape or image.dtype != np.uint8):
            return False
        import cv2
        reference = self._scenes[0].image
        return (cv2.norm(image, reference, cv2.NORM_INF, mask=self._outside) == 0
                and cv2.norm(image, reference, cv2.NORM_INF) != 0)
