"""Verify independent pane motion only for text missed by whole-page tracking."""
from math import ceil, floor

import numpy as np

from .types import Box, OCRLine


def stationary_ink(old, current, *, caret=False):
    """Verify an unchanged label through a theme/hover colour transition.

    Only a single affine intensity transform is allowed for the *entire*
    rectangle. A removed letter or changed number fails even on a wide line.
    A narrow isolated caret is a temporary hint, never proof for stale OCR.
    """
    import cv2
    h, w = old.shape
    # A 40px unit or abbreviation on a 3K desktop is just 6–7px
    # across in the thumbnail. Still verify every pixel after recoloring.
    if h < 8 or w < 4:
        return False
    lo, hi, _, _ = cv2.minMaxLoc(old)
    a, b, _, _ = cv2.minMaxLoc(current)
    if min(hi - lo, b - a) < 42:
        return False
    if max(abs(hi - b), abs(lo - a)) > 8:
        gain = (b - a) / (hi - lo)
        if .45 <= gain <= 2.2:
            recolored = cv2.addWeighted(old, gain, old, 0., a - gain * lo)
            if cv2.norm(recolored, current, cv2.NORM_INF) <= 9:
                return True
    if not caret or w < 12:
        return False
    change = cv2.threshold(cv2.absdiff(old, current), 12, 255, cv2.THRESH_BINARY)[1]
    x, y, width, height = cv2.boundingRect(change)
    if (not 0 < width <= 3 or height < .48 * h or cv2.countNonZero(change) != width * height
            or x > .19 * w and x + width < .81 * w):
        return False
    # The bar must be separated from the actual ink by flat background,
    # in the empty margin on at least one side of the text.
    margin = slice(0, min(w, x + width + 2)) if x < .19 * w else slice(max(0, x - 2), w)
    return any(np.ptp(image[:, margin]) <= 8 for image in (old, current))


def same_ink(old, current):
    """Allow an animated backdrop only behind a complete, fixed caption.

    Never use a few unchanged corners as a signal. Require matching
    high-contrast foreground strokes across the label in both directions.
    Small local changes (for instance a digit) are not a moving backdrop.
    """
    import cv2
    h, w = old.shape
    if h < 8 or w < 14 or cv2.norm(old, current, cv2.NORM_L1) < 14 * old.size:
        return False
    low, high, _, _ = cv2.minMaxLoc(old)
    if high - low < 100:
        return False
    for level, comparison in ((246, cv2.CMP_GE), (9, cv2.CMP_LE)):
        if (level == 246 and high < level) or (level == 9 and low > level):
            continue
        ink = cv2.compare(old, level, comparison)
        if not .018 * old.size < cv2.countNonZero(ink) < .44 * old.size:
            continue
        # Anti-aliased edges blend with the scene. Require the union of
        # strong strokes to still agree, never just their intersection.
        union = cv2.bitwise_or(ink, cv2.compare(current, level, comparison))
        if cv2.norm(old, current, cv2.NORM_INF, union) > 14:
            continue
        _, _, width, height = cv2.boundingRect(ink)
        if width < .45 * w or height < .3 * h:
            continue
        if cv2.countNonZero(cv2.absdiff(ink[:, 1:], ink[:, :-1])) >= 6 * height:
            return True
    return False


def _bounds(box, scale):
    return floor(box.x * scale), ceil(box.right * scale), floor(box.y), ceil(box.bottom)


def _search(old, new, start, axis):
    """Find one possible displacement from an intensity profile along an axis.

    A hit here never authorizes a move. The caller must verify the complete
    source rectangle, including digits and punctuation, at the destination.
    """
    import cv2
    # Keep a separate source profile. The new frame can have different ink
    # at the old position, including a different occurrence of the same label.
    source = cv2.reduce(old, axis, cv2.REDUCE_SUM, dtype=cv2.CV_32F).reshape(-1, 1)
    target = cv2.reduce(new, axis, cv2.REDUCE_SUM, dtype=cv2.CV_32F).reshape(-1, 1)
    if cv2.meanStdDev(source)[1][0, 0] < 12:
        return 0
    scores = cv2.matchTemplate(target, source, cv2.TM_CCOEFF_NORMED)
    _, score, _, (_, pos) = cv2.minMaxLoc(scores)
    delta = pos - start
    if not delta or score < .995 or abs(delta) >= len(target) * .88:
        return 0
    # Repeated icon or tool labels cannot establish their own velocity.
    scores[pos] = -1
    if cv2.minMaxLoc(scores)[1] >= score - .00001:
        return 0
    return delta


def _gray(frame):
    import cv2
    return frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)


def locate(old, new, rows, scale, frames, hints=()):
    """Follow up to four independent axis-aligned translations per frame.

    Search a bounded number of rows. Other rows only try confirmed offsets.
    Never store full-resolution frames or use a wheel delta as a measurement.
    """
    import cv2
    h, w = old.shape
    native = (frames is not None and len(frames) == 2 and
              all(isinstance(f, np.ndarray) and f.dtype == np.uint8 and
                  f.shape[:2] == (h, round(w / scale)) and
                  (f.ndim == 2 or f.ndim == 3 and f.shape[2] in (3, 4)) for f in frames))
    moves = []
    found = []
    probes = 0
    # Start in the middle rather than burning the search budget on rows
    # clipped under a newly sticky toolbar at the top of a list.
    middle = len(rows) // 2
    for row in (*rows[middle:], *rows[:middle]):
        box = row.box
        l, r, t, b = _bounds(box, scale)
        if not (0 <= t < b <= h and 0 <= l < r <= w and
                7 <= b - t <= 110 and r - l >= 9):
            continue
        patch = old[t:b, l:r]
        lo, hi, _, _ = cv2.minMaxLoc(patch)
        if hi - lo < 24:
            continue
        if cv2.norm(patch, new[t:b, l:r], cv2.NORM_INF) <= 12:
            found.append(row)
            continue
        # A scaled thumbnail loses the horizontal phase at e.g. 3px/4px.
        # Verify horizontal shifts with full-resolution *row* crops only.
        left, right = (floor(box.x), ceil(box.right)) if native else (l, r)
        width = frames[0].shape[1] if native else w

        def matches(dx, dy):
            if dy:
                if t + dy < 0 or b + dy > h:
                    return False
                return cv2.norm(patch, new[t + dy:b + dy, l:r], cv2.NORM_INF) <= 12
            if not dx or left + dx < 0 or right + dx > width:
                return False
            if native:
                a = _gray(frames[0][t:b, left:right])
                c = _gray(frames[1][t:b, left + dx:right + dx])
            else:
                a, c = patch, new[t:b, left + dx:right + dx]
            return cv2.norm(a, c, cv2.NORM_INF) <= 12

        offset = next((move for move in (*moves, *hints) if matches(*move)), None)
        if offset is None and probes < 5 and len(moves) < 4:
            probes += 1
            dy = _search(patch, new[:, l:r], t, 1)
            if dy and matches(0, dy):
                offset = 0, dy
            else:
                a = _gray(frames[0][t:b, left:right]) if native else patch
                strip = _gray(frames[1][t:b]) if native else new[t:b]
                dx = _search(a, strip, left, 0)
                if dx and matches(dx, 0):
                    offset = dx, 0
        if offset is None:
            continue
        if offset not in moves and len(moves) < 4:
            moves.append(offset)
        dx, dy = offset
        x = box.x + (dx if native else dx / scale)
        moved = Box(x, box.y + dy, box.w, box.h)
        found.append(OCRLine(row.text, moved, row.confidence))
    return found, tuple(moves)
