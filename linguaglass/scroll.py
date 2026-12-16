"""Track visible text in physical pixels without reading application state.

Only the capture worker computes motion. The pipeline owns Viewport state under
its condition lock. OCR gets an immutable job that becomes stale on scrolling.
"""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
from math import ceil, floor
from statistics import median

import numpy as np

from .types import Box, OCRLine
from .ocr_decode import limit_rows
from .panes import locate, same_ink, stationary_ink


def thumbnail(frame, scratch=None):
    """Shrink horizontally only so even a one-pixel vertical step is exact."""
    import cv2
    # The result may be retained by the viewport. Never lend out scratch.
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY, dst=scratch if frame.shape[1] > 480 else None)
    h, w = gray.shape
    return cv2.resize(gray, (480, h), interpolation=cv2.INTER_AREA) if w > 480 else gray


def _exact_shift(old, new, diff, active):
    """Vote with distinctive scanlines, not blank lines or repeated patterns."""
    import cv2
    h = len(diff)
    # Exclude stationary sidebars and the scrollbar. Each key encodes a
    # horizontal slice of visible pixels; keys never leave this call.
    if len(active) < 8:
        return 0
    left, right = int(active[0]), int(active[-1]) + 1
    region = slice(left, right, max(1, (right - left) // 64))
    rows = np.flatnonzero(cv2.reduce(diff[:, left:right], 1, cv2.REDUCE_SUM,
                                     dtype=cv2.CV_32S).ravel() > 32)
    if len(rows) < 8:
        return 0
    # A bounded number of probes, even at 4K. A packed column checksum
    # cheaply shortlists unique rows. Check their actual bytes before accepting.
    def keys(frame):
        a = np.ascontiguousarray(frame[:, region])
        return a[:, :a.shape[1] // 4 * 4].view(np.uint32).sum(axis=1, dtype=np.uint32)

    sample = rows[::ceil(len(rows) / 64)]
    pairs = keys(old)[sample, None] == keys(new)
    keep = np.count_nonzero(pairs, axis=1) == 1
    minimum = max(6, ceil(len(sample) * .12))
    if np.count_nonzero(keep) < minimum:
        return 0
    source = sample[keep]
    shifts = np.argmax(pairs[keep], axis=1) - source
    bins = np.bincount(shifts + h)
    peak = int(np.argmax(bins))
    dy = peak - h
    if bins[peak] >= minimum and 0 < abs(dy) < .9 * h:
        y = source[shifts == dy]
        if np.count_nonzero(np.all(old[y, region] == new[y + dy, region], axis=1)) >= minimum:
            return dy
    return 0


def _blend_shift(before, after):
    """Resolve a fractional vertical shift to within one row of the estimate.

    A compositor can blend two adjacent scanlines at both capture times.
    If their weights were p and q, blending the old patch by q and the new
    patch by p must produce the same image. Solve that two-variable fit on
    a small patch, and reject changes that the model does not explain.
    """
    best = None
    a = before[1:-1].astype(np.float32)
    b = after.astype(np.float32)
    da = (a[1:] - a[:-1]).ravel()
    xx = float(da @ da)
    if xx < 25 * da.size:
        return None
    for k in (0, -1, 1):
        match = b[1 + k:len(b) - 1 + k]
        db = (match[:-1] - match[1:]).ravel()
        r = (match[:-1] - a[:-1]).ravel()
        yy, xy = float(db @ db), float(da @ db)
        det = xx * yy - xy * xy
        if det <= 1.e-5 * xx * yy:
            continue
        e, f = float(da @ r), float(db @ r)
        q, p = (e * yy - f * xy) / det, (f * xx - e * xy) / det
        if not (-.025 <= p <= 1.025 and -.025 <= q <= 1.025):
            continue
        error = abs(da * q + db * p - r)
        if error.max() > 6:
            continue
        residual = float(error.sum())
        candidate = (residual, k, min(1., max(0., p)), min(1., max(0., q)))
        if best is None or residual < best[0]:
            best = candidate
    return best[1:] if best is not None else None


def _smooth_shift(old, new, active):
    """Check multiple independent bands for compositor interpolation."""
    import cv2
    if len(active) < 8:
        return 0
    h = len(old)
    columns = active[np.linspace(0, len(active) - 1, 12, dtype=int)]
    source, target = [np.ascontiguousarray(a[:, columns]) for a in (old, new)]
    height = min(80, h // 6)
    votes = []
    for i in (2, 3, 1, 4, 0):
        y = (h - height) * i // 4
        tile = source[y:y + height]
        if cv2.norm(tile, target[y:y + height], cv2.NORM_INF) <= 6:
            continue
        scores = cv2.matchTemplate(target, tile, cv2.TM_CCOEFF_NORMED)
        _, score, _, (_, dest) = cv2.minMaxLoc(scores)
        if score < .82 or abs(dest - y) > h * .88:
            continue
        fit = _blend_shift(tile, target[dest:dest + height])
        if fit is None:
            continue
        k, p, q = fit
        dy = dest - y + k + p - q
        if abs(dy) < .025:
            continue
        for other in votes:
            if abs(dy - other) < .045:
                return (dy + other) / 2
        votes.append(dy)
    return 0


def displacement(old, new):
    """None if still, 0 for ordinary changes, signed pixels for coherent motion.

    Exact shifts are integers. Only independently verified interpolation can
    return fractional movement. Viewport keeps the integer geometry for OCR.
    """
    import cv2
    if old is None or old.shape != new.shape:
        return 0
    diff = cv2.absdiff(old, new)
    if cv2.countNonZero(diff) == 0:
        return None
    h, w = new.shape
    changes = cv2.countNonZero(cv2.threshold(diff, 12, 255, cv2.THRESH_BINARY)[1])
    if h < 90 or w < 48 or changes < 24:
        return 0
    strength = cv2.reduce(diff[:, :w - w // 50], 0, cv2.REDUCE_SUM, dtype=cv2.CV_32S)[0]
    active = np.flatnonzero(strength > 32)
    if len(active) < 8:
        return 0
    exact = _exact_shift(old, new, diff, active)
    if exact or changes > .65 * diff.size:
        return exact
    # Opposing panes or an updating counter can obscure a clean vertical
    # shift. Check the most separated columns before costly correlation.
    gaps = np.diff(active)
    split = int(gaps.argmax()) + 1
    if gaps[split - 1] > w // 12:
        for lane in (active[:split], active[split:]):
            exact = _exact_shift(old, new, diff, lane)
            if exact:
                return exact
    # Pure horizontal moves conserve almost every row's total intensity.
    # The local tracker will verify the actual horizontal shift on the ink.
    if cv2.norm(cv2.reduce(old, 1, cv2.REDUCE_SUM, dtype=cv2.CV_32F),
                cv2.reduce(new, 1, cv2.REDUCE_SUM, dtype=cv2.CV_32F),
                cv2.NORM_L1) < .02 * cv2.sumElems(diff)[0]:
        return 0
    smooth = _smooth_shift(old, new, active)
    if smooth:
        return smooth
    # A dense, independently changing video rectangle rarely has a valid
    # common shift. Do not search the whole screen for each noisy tile.
    if changes > .07 * diff.size:
        rows = cv2.reduce(diff, 1, cv2.REDUCE_MAX).ravel()
        if changes > .65 * len(active) * np.count_nonzero(rows > 12):
            return 0
    # Search several horizontal lanes independently so a sticky toolbar or
    # a stationary sidebar cannot vote against the body of the page.
    coarse = [cv2.resize(image, (48, h), interpolation=cv2.INTER_AREA)
              for image in (old, new)]
    votes = Counter()
    bands = {}
    height = max(16, min(96, h // 7))
    for x in (16, 0, 32):
        source, target = [np.ascontiguousarray(a[:, x:x + 16]) for a in coarse]
        for y in np.linspace(0, h - height, 7, dtype=int):
            tile = source[y:y + height]
            if cv2.norm(tile, target[y:y + height], cv2.NORM_INF) <= 6:
                continue
            if cv2.meanStdDev(tile)[1][0, 0] < 3:
                continue
            scores = cv2.matchTemplate(target, tile, cv2.TM_CCOEFF_NORMED)
            _, score, _, (_, dest) = cv2.minMaxLoc(scores)
            dy = dest - int(y)
            if not dy or score < .94 or abs(dy) > h * .88:
                continue
            # Check the match against the finer image. A repeating line
            # height alone must not count as a matching paragraph.
            l, r = x * w // 48, (x + 16) * w // 48
            before = old[y:y + height, l:r]
            after = new[dest:dest + height, l:r]
            if cv2.norm(before, after, cv2.NORM_L1) > 3.5 * before.size:
                continue
            votes[dy] += 1
            bands.setdefault(dy, set()).add(y)
        if votes:
            dy, count = votes.most_common(1)[0]
            if count >= 3 and len(bands[dy]) >= 3:
                return dy
    if votes:
        dy, count = votes.most_common(1)[0]
        if count >= 2:
            return dy
    return 0


@dataclass(frozen=True)
class Scan:
    generation: int
    image: np.ndarray
    top: int
    bottom: int
    partial: bool
    offset: int = 0


@dataclass(frozen=True)
class View:
    offset: int
    image: np.ndarray
    lines: tuple[OCRLine, ...]
    clipped: tuple[tuple[int, int], ...] = ()


def _moved(line, dy):
    b = line.box
    return OCRLine(line.text, Box(b.x, b.y + dy, b.w, b.h), line.confidence)


def _registration(view, image, delta, scale):
    """Calibrate against a stored reading, so rounded frame steps cannot drift."""
    import cv2
    h, w = image.shape
    probes = 0
    # Start in the visible body. A toolbar or fixed footer can cover several
    # consecutive translated rows as they cross the scrollable area's edge.
    rows = [line for line in view.lines if 0 <= line.box.y + delta
            and line.box.bottom + delta <= h]
    middle = len(rows) // 2
    for row in (*rows[middle:], *reversed(rows[:middle])):
        box = row.box
        top, end = max(0, floor(box.y)), min(h, ceil(box.bottom))
        left, right = max(0, floor(box.x * scale)), min(w, ceil(box.right * scale))
        if top + delta < 0 or end + delta > h or end - top < 8 or right - left < 8:
            continue
        x = slice(left, right, max(1, (right - left) // 48))
        a = view.image[top:end, x]
        b = image[top + delta:end + delta, x]
        if cv2.norm(a, image[top:end, x], cv2.NORM_INF) <= 6:
            continue  # pinned control
        if cv2.norm(a, b, cv2.NORM_INF) <= 6:
            return 0, 0., 0.
        fit = _blend_shift(a, b)
        if fit is not None:
            return fit
        probes += 1
        if probes == 4:
            break
    return None


def _blend(a, weight):
    import cv2
    return cv2.addWeighted(a[:-1], 1 - weight, a[1:], weight, 0) if weight else a[:-1]


def _matches(view, image, line, dy, scale, *, strict=False, fit=None, backdrop=False,
             stationary=False, caret=False):
    """Check the actual ink, including digits, before reusing an old box."""
    import cv2
    b = line.box
    h, w = image.shape
    top, end = max(0, floor(b.y)), min(h, ceil(b.bottom))
    left, right = max(0, floor(b.x * scale)), min(w, ceil(b.right * scale))
    if top + dy < 0 or end + dy > h or top >= end or left >= right:
        return False
    old = view.image[top:end, left:right]
    if strict:
        # A late first reading has no confirmed landmarks.
        low, high, _, _ = cv2.minMaxLoc(old)
        if high - low <= 12:
            return False
    if fit is not None:
        # Validate the complete patch, even for a single changed digit. A
        # fractional scroll is not permission to loosen the pixel tolerance.
        delta, p, q = fit
        if top + delta < 0 or end + delta > h or end - top < 4:
            return False
        if max(end, end + delta) < h:
            end += 1  # include the bottom row in the weighted comparison
            old = view.image[top:end, left:right]
        cur = image[top + delta:end + delta, left:right]
        return cv2.norm(_blend(old, q), _blend(cur, p), cv2.NORM_INF) <= 12
    cur = image[top + dy:end + dy, left:right]
    if cv2.norm(old, cur, cv2.NORM_INF) <= 12:
        return True
    return ((stationary and stationary_ink(old, cur, caret=caret))
            or (backdrop and same_ink(old, cur)))


def _same_box(a, b):
    x = min(a.right, b.right) - max(a.x, b.x)
    if x <= .65 * min(a.w, b.w):
        return False
    y = min(a.bottom, b.bottom) - max(a.y, b.y)
    return y > .6 * min(a.h, b.h)


def _whole_rows(view, image, delta, scale):
    """Integer scroll: crop each source once and try both exact positions first."""
    import cv2
    h, w = image.shape
    for row in view.lines:
        b = row.box
        t, e = max(0, floor(b.y)), min(h, ceil(b.bottom))
        l, r = max(0, floor(b.x * scale)), min(w, ceil(b.right * scale))
        if t >= e or l >= r:
            continue
        old = view.image[t:e, l:r]
        fixed = image[t:e, l:r]
        if cv2.norm(old, fixed, cv2.NORM_INF) <= 12:
            yield row
            continue
        target = image[t + delta:e + delta, l:r] if t + delta >= 0 and e + delta <= h else None
        if target is not None and cv2.norm(old, target, cv2.NORM_INF) <= 12:
            yield _moved(row, delta)
        elif same_ink(old, fixed):
            yield row


class Viewport:
    """Bounded recent views, relative offsets and the pending scan for one session."""

    SETTLE = .18
    MOTION_RETRY = .6

    def __init__(self):
        self.image = None
        self.generation = 0
        self._progress_floor = 0
        self._last_reset = 0
        self._provisional = None
        self._untracked_since = None
        self._followed_body = False
        self.offset = 0
        self._phase = 0.
        self._fits = {}
        self._pane_moves = ()
        self.recovery_pending = False
        self._recovery_area = None
        self._ambient = None
        self._local_read = None
        self.views = deque(maxlen=8)
        self.lines = []
        self.dirty = True
        self.moving = False
        self.page = False
        self.last_move = -float("inf")
        self.last_change = -float("inf")
        self.scale = 1.

    def _visible(self, view, *, strict=False, fit=None, backdrop=False, stationary=False):
        delta = self.offset - view.offset
        if delta and fit is None and not strict:
            yield from _whole_rows(view, self.image, delta, self.scale)
            return
        for line in view.lines:
            # A pinned element has the same pixels at its original y.
            if _matches(view, self.image, line, 0, self.scale, strict=strict, backdrop=backdrop,
                        stationary=stationary):
                yield line
            elif (delta or fit) and _matches(view, self.image, line, delta, self.scale,
                                             strict=strict, fit=fit):
                yield _moved(line, delta)

    def _project(self, *, smooth=False):
        result = []
        bands = {}
        views = list(reversed(self.views))
        if self._provisional is not None:
            views.append(self._provisional)
        self._fits = {}
        calibrated = False
        for view in views:
            strict = view is self._provisional
            fit = None
            if smooth:
                delta = self.offset - view.offset
                registration = _registration(view, self.image, delta, self.scale)
                if registration is not None:
                    k, p, q = registration
                    shift = delta + k + p - q
                    if not calibrated and not strict:
                        self.offset = view.offset + round(shift)
                        self._phase = shift - round(shift)
                        calibrated = True
                    if p or q:
                        fit = self._fits[id(view)] = (delta + k, p, q)
            for found in self._visible(view, strict=strict, fit=fit):
                # Dense pages can have hundreds of lines in each cached view.
                # Only compare overlapping height bands for duplicate boxes.
                box = found.box
                buckets = range(floor(box.y / 32), floor(box.bottom / 32) + 1)
                if any(_same_box(box, other) for k in buckets for other in bands.get(k, ())):
                    continue
                result.append(found)
                for k in buckets:
                    bands.setdefault(k, []).append(box)
        return limit_rows(sorted(result, key=lambda row: (row.box.y, row.box.x)))

    def _panes(self, old, before, projected, frames, *, fixed_only=False):
        """Recover missed rows from the preceding frame, never from a guess."""
        # The common one-pane case has no unmatched rows to find.
        if not before or (len(projected) >= len(before) and not self._pane_moves):
            self._pane_moves = ()
            return projected, False
        if fixed_only:
            fixed = set(projected)
            lost = [line for line in before if line not in fixed]
        else:
            names = {(line.text, line.box.x) for line in projected}
            lost = [line for line in before if (line.text, line.box.x) not in names]
        # Margins covered by sticky headers and rows crossing the edge are
        # common on a healthy vertical scroll. Never search for those alone.
        h = len(old)
        if not self._pane_moves and (not lost or
                self.moving and not fixed_only and
                all(line.box.bottom < h * .15 or line.box.y > h * .85 for line in lost)):
            return projected, False
        recovered, self._pane_moves = locate(old, self.image, lost, self.scale,
                                             frames, self._pane_moves)
        if not recovered or (fixed_only and not self._pane_moves):
            return projected, False
        return self._merge(projected, recovered), True

    @staticmethod
    def _merge(projected, recovered):
        found, bands = [], {}
        for line in (*projected, *recovered):
            box = line.box
            buckets = range(floor(box.y / 32), floor(box.bottom / 32) + 1)
            if any(_same_box(box, other) for k in buckets for other in bands.get(k, ())):
                continue
            found.append(line)
            for k in buckets:
                bands.setdefault(k, []).append(box)
        return limit_rows(sorted(found, key=lambda l: (l.box.y, l.box.x)))

    def _request_recovery(self, image, before):
        """Request one early OCR pass, optionally over just the affected rows."""
        import cv2
        self.recovery_pending = True
        self._recovery_area = None
        if not self.views:
            return
        # Compare with committed coverage, not just the preceding frame.
        # There may have been several changes while waiting for the worker.
        diff = cv2.absdiff(self.views[-1].image, image)
        changed = np.flatnonzero(cv2.reduce(diff, 1, cv2.REDUCE_MAX).ravel() > 12)
        if not len(changed):
            return
        margin = max(24, ceil(1.6 * max(r.box.h for r in before)))
        top = max(0, int(changed[0]) - margin)
        end = min(len(image), int(changed[-1]) + margin + 1)
        if end - top < .74 * len(image):
            self._recovery_area = top, end

    def observe(self, image, width, dy, now, *, frames=None):
        """Update immediately on the capture clock, without waiting for OCR."""
        if dy is None:
            return False
        old = self.image
        was_still = now - self.last_change >= .32
        self.last_change = now
        self.image = image
        self.scale = image.shape[1] / width
        self.dirty = True
        before = self.lines
        local_move = False
        self._recovery_area = None
        self._ambient = None
        if old is None or image.shape != old.shape:
            self.views.clear()
            self.lines = []
            self.offset = 0
            self._phase = 0.
            self._fits.clear()
            self._followed_body = False
            self._pane_moves = ()
            self._local_read = None
            self.recovery_pending = False
            self.generation += 1
            self._progress_floor = self.generation
            self._last_reset = self.generation
            self._provisional = None
            self.moving = False
            self.page = False
        elif dy:
            self._local_read = None
            self.generation += 1
            self._progress_floor = self.generation
            smooth = isinstance(dy, float) or self._phase != 0
            step = self._phase + dy
            self.offset += round(step)
            self._phase = step - round(step)
            self.moving = True
            self.page = True
            self.last_move = now
            self.recovery_pending = False
            self.lines, local_move = self._panes(old, before, self._project(smooth=smooth), frames)
        elif before or self.page or was_still:
            # Scrollbar fade, a hover or a blinking caret can arrive between
            # movement frames. Keep our landmarks for small local changes.
            import cv2
            stationary = bool(before and self.views and not self.moving and not self.recovery_pending)
            # Compare to a read anchor. Repeated sub-threshold fade steps
            # must not accumulate into a completely different word.
            latest = View(self.offset, old, tuple(before))
            if (stationary and self.views[-1].offset == self.offset
                    and self.views[-1].lines == latest.lines):
                latest = self.views[-1]
                if cv2.norm(latest.image, image, cv2.NORM_INF) <= 12:
                    # An almost black scene can turn completely blank within
                    # the noise tolerance. There is no visible ink to anchor.
                    low, high, _, _ = cv2.minMaxLoc(image)
                    if high - low > 12:
                        self._ambient = image
                    return False
            stable = [row for row in before
                      if _matches(latest, image, row, 0, self.scale, backdrop=True,
                                  stationary=not self.moving, caret=stationary)]
            if stationary and len(stable) == len(before):
                # Check the changed area on the OCR clock. A clock, video or
                # blinking caret should not start a new full-screen read.
                self._ambient = image
                return False
            if len(stable) == len(before) and not self.page and not was_still:
                return False
            self.lines, local_move = self._panes(old, before, stable, frames, fixed_only=True)
            change = cv2.absdiff(old, image)
            pixels = cv2.countNonZero(cv2.threshold(change, 12, 255, cv2.THRESH_BINARY)[1])
            local = pixels < .015 * image.size and len(stable) >= len(before) * .7
            if local_move:
                self._local_read = None
                self.generation += 1
                self._progress_floor = self.generation
                self.moving = self.page = True
                self.last_move = now
                self.recovery_pending = False
            elif self.page and local and (now - self.last_move < self.SETTLE or
                                          len(stable) == len(before)):
                self.lines = self._merge(stable, self._project(smooth=bool(self._fits)))
            elif before and len(stable) < len(before) and pixels < .35 * image.size:
                # A partial scroll may not have enough distinctive ink to
                # estimate motion. Clear wrong positions before OCR catches up.
                self._request_recovery(image, before)
                self.generation += 1
                self._last_reset = self.generation
                self._provisional = None
                self.moving = False
            elif not local:
                # On a slow first scan, counters may change even before
                # the detector returns its first batch. No landmarks have
                # moved, so let it continue and verify its results below.
                if not self.views and not self.moving and pixels < .35 * image.size:
                    return self.lines != before
                # No reliable common shift: a page jump or a scene change.
                self.generation += 1
                self._progress_floor = self.generation
                self._last_reset = self.generation
                self._provisional = None
                self.views.clear()
                self.offset = 0
                self._phase = 0.
                self._fits.clear()
                self._followed_body = False
                self.moving = False
                self.page = False
        if not self.moving:
            self._untracked_since = None
        elif dy or local_move:
            # Once known moving rows have scrolled away, a sticky header alone
            # must not starve the newly exposed body of OCR. A game subtitle
            # that has always been stationary needs no such repeated probes.
            # Usually the first few rows demonstrate motion. Cache membership
            # only when a disappearing row might have shifted all indices.
            if len(before) == len(self.lines):
                updated = self.lines != before
            else:
                previous = set(before)
                updated = any(row not in previous for row in self.lines)
            self._followed_body |= updated
            if self.lines and (updated or not self._followed_body):
                self._untracked_since = None
            elif self._untracked_since is None:
                self._untracked_since = now
        return self.lines != before

    def _unseen(self):
        """Find rows not explained by either fixed pixels or shifted content."""
        import cv2
        h, w = self.image.shape
        # Ignore the browser's moving scrollbar when determining the strip.
        edge = min(8, w // 50)
        frame = self.image[:, :w - edge]
        residual = np.full(h, 255, dtype=np.uint8)
        for view in reversed(self.views):
            delta = self.offset - view.offset
            reference = view.image[:, :w - edge]
            diff = cv2.absdiff(frame, reference)
            fit = self._fits.get(id(view))
            if (delta or fit) and abs(delta) < h:
                adjust, p, q = fit or (delta, 0., 0.)
                a, b = max(0, adjust), min(h, h + adjust)
                target, source = frame[a:b], reference[a - adjust:b - adjust]
                if fit:
                    target, source = _blend(target, p), _blend(source, q)
                    b -= 1
                shifted = cv2.absdiff(target, source)
                cv2.min(diff[a:b], shifted, dst=diff[a:b])
                # A line cut off at the previous viewport edge was deliberately
                # skipped. Revisit it when it moves fully inside the viewport.
                for top, bottom in view.clipped:
                    if 0 < top + delta and bottom + delta < h:
                        diff[top + delta:bottom + delta] = 255
            # Require a row to be explained by one view. Do not assemble a
            # new word digit by digit from unrelated previously seen screens.
            np.minimum(residual, cv2.reduce(diff, 1, cv2.REDUCE_MAX).ravel(), out=residual)
            if residual.max() <= 12:
                return None
        rows = np.flatnonzero(residual > 12)
        margin = max(24, int(1.6 * median([l.box.h for l in self.lines] or [24])))
        start, end = max(0, int(rows[0]) - margin), min(h, int(rows[-1]) + 1 + margin)
        delta = self.offset - self.views[-1].offset
        if delta < 0:
            end = h
        elif delta > 0:
            start = 0
        return start, end

    def _stationary_area(self, now):
        """Check against the last *read*, not the last video frame.

        New regions are read immediately. Limit repeated activity in the
        same small area, with a final read after the animation stops.
        """
        import cv2
        reference = self.views[-1].image
        diff = cv2.absdiff(reference, self.image)
        changed = cv2.threshold(diff, 12, 255, cv2.THRESH_BINARY)[1]
        x, y, w, h = cv2.boundingRect(changed)
        if h < 3:
            self.dirty = False
            return None
        # A status icon and a clock in opposite corners can span the entire
        # desktop. Coalesce sparse updates even if their union is wide.
        wide = w * h > .36 * self.image.size
        if wide and cv2.countNonZero(changed) > .04 * self.image.size:
            self._local_read = None
            return 0, len(self.image)
        if self._local_read is not None:
            left, top, right, bottom, when = self._local_read
            if (x >= left and x + w <= right and y >= top and y + h <= bottom
                    and now - when < .30 and now - self.last_change < .09):
                return None
        self._local_read = x - 5, y - 5, x + w + 5, y + h + 5, now
        if wide:
            return 0, len(self.image)
        margin = max(24, ceil(1.6 * max((row.box.h for row in self.lines), default=24)))
        top, end = max(0, y - margin), min(len(self.image), y + h + margin)
        return (top, end) if end - top < .74 * len(self.image) else (0, len(self.image))

    def plan(self, now):
        if not self.dirty or self.image is None:
            return None
        in_motion = self.moving and now - self.last_move < self.SETTLE
        if in_motion:
            # A game may pan continuously. Do not wait forever for a still
            # frame, but leave ordinary scrolling with known rows alone.
            if self._untracked_since is None or now - self._untracked_since < self.MOTION_RETRY:
                return None
            self._untracked_since = now
        h = self.image.shape[0]
        area = self._recovery_area or (0, h)
        if self._ambient is self.image and not in_motion and not self.recovery_pending:
            area = self._stationary_area(now)
            if area is None:
                return None
            self._ambient = None
        self.dirty = False
        self._recovery_area = None
        self.recovery_pending = False
        # Historical scroll coverage cannot replace a lost stationary line.
        if area == (0, h) and self.page and self.views and self.moving and not in_motion:
            area = self._unseen()
            if area is None:
                self.moving = False
                return None
        return Scan(self.generation, self.image, *area, area != (0, h), self.offset)

    def accepts_progress(self, job):
        """Keep a full-page read going across local edits, never navigation.

        A changing number invalidates its own position. Aborting the whole
        scan there can repeatedly strand all rows below the first batch.
        """
        return (job.generation == self.generation or
                (not job.partial and self._progress_floor <= job.generation < self.generation
                 and not self.moving and job.offset == self.offset
                 and self.image is not None and self.image.shape == job.image.shape))

    def preview(self, job, rows):
        """Expose a first batch without treating the whole screen as scanned."""
        if job.partial or self.views or not rows or not self.accepts_progress(job):
            return False
        view = View(job.offset, job.image, tuple(rows))
        visible = list(rows) if self.image is job.image else list(
            self._visible(view, strict=True, backdrop=True, stationary=True))
        if self.lines and self._provisional is None:
            visible = self._merge(self.lines, visible)
        if not visible or visible == self.lines:
            return False
        self._provisional = view
        self.lines = limit_rows(visible)
        return True

    def _recover(self, job, rows):
        """Keep only verified lines from a slow full-frame scan, never its coverage."""
        if job.partial or self.image is None or job.image.shape != self.image.shape:
            return False
        # A scene cut broke the chain of known shifts. Only fixed subtitles
        # can be recovered across it, at their original coordinates.
        offset = job.offset if job.generation >= self._last_reset else self.offset
        old = View(offset, job.image, tuple(rows))
        fresh = []
        fit = None
        if job.generation >= self._last_reset and self._phase:
            delta = self.offset - old.offset
            registration = _registration(old, self.image, delta, self.scale)
            if registration is not None:
                k, p, q = registration
                if p or q:
                    fit = (delta + k, p, q)
        for line in self._visible(old, strict=True, fit=fit, backdrop=True):
            if not any(_same_box(line.box, row.box) for row in self.lines + fresh):
                fresh.append(line)
        if not fresh:
            return False
        self.lines = limit_rows(sorted(self.lines + fresh, key=lambda row: (row.box.y, row.box.x)))
        # Keep following these rows, but do not mark unseen pixels as scanned.
        # The next settled scan must still cover any newly exposed content.
        self._provisional = View(self.offset, self.image, tuple(fresh))
        self._untracked_since = None
        return True

    def _clipped(self, job, box):
        top = box.y <= job.top + 1
        bottom = box.bottom >= job.bottom - 1
        if not (top or bottom):
            return False
        # Internal strip boundaries are context. At the physical screen edge
        # the OCR margin can touch the border even for a complete last line.
        if (top and job.top > 0) or (bottom and job.bottom < len(job.image)) or box.h < 10:
            return True
        left, right = max(0, floor(box.x * self.scale)), ceil(box.right * self.scale)
        patch = job.image[max(job.top, floor(box.y)):min(ceil(box.bottom), job.bottom), left:right]
        if not patch.size or np.ptp(patch) < 18:
            return True
        return bool((top and np.ptp(patch[0]) > 12) or (bottom and np.ptp(patch[-1]) > 12))

    def _preserve(self, job, result):
        """Prefer verified stationary ink to an OCR miss or a jittering box."""
        if not self.views or not self.lines or self.moving:
            return result
        previous = self.views[-1]
        if previous.offset != job.offset:
            return result
        by_band = {}
        for row in result:
            for band in range(floor(row.box.y / 32), floor(row.box.bottom / 32) + 1):
                by_band.setdefault(band, []).append(row)
        kept = []
        anchors = set(previous.lines)
        for old in self.lines:
            if old not in anchors:
                continue
            # A neighbouring new word may extend the reading beyond the
            # original pixels. In that case prefer the longer, fresh line.
            b = old.box
            bands = range(floor(b.y / 32), floor(b.bottom / 32) + 1)
            overlaps = [row for k in bands for row in by_band.get(k, ()) if _same_box(b, row.box)]
            if any(row.box.right > b.right + 6 or row.box.x < b.x - 6 for row in overlaps):
                continue
            # A caret plus a distant change may force a full scan. Tolerate
            # the caret on a miss, but let a genuine added letter replace it.
            if _matches(previous, self.image, old, 0, self.scale, strict=True,
                        stationary=True, backdrop=True, caret=all(row.text == old.text for row in overlaps)):
                kept.append(old)
        return self._merge(kept, result) if kept else result

    def commit(self, job, rows):
        if not self.accepts_progress(job):
            return self._recover(job, rows)
        self._provisional = None
        result = list(self.lines) if job.partial else []
        clipped = []
        # A local edit, animation or a missed direction can leave the motion
        # generation unchanged. Never publish old coordinates into changed ink.
        verify = self.image is not job.image
        reference = View(job.offset, job.image, ()) if verify else None
        missed = []
        for raw in rows:
            line = _moved(raw, job.top) if job.top else raw
            if verify and not _matches(reference, self.image, line, 0, self.scale,
                                       strict=True, backdrop=True, stationary=not self.moving):
                self.dirty = True
                if not job.partial and job.generation == self.generation:
                    missed.append(line)
                continue
            if job.partial:
                # Only consume complete lines. Padding is context for OCR,
                # not permission to translate half of the previous line.
                if self._clipped(job, line.box):
                    clipped.append((max(job.top, floor(line.box.y)),
                                    min(job.bottom, ceil(line.box.bottom))))
                    continue
                overlap = [old for old in result if _same_box(line.box, old.box)]
                if overlap:
                    # A margin caret is not proof of identical text. Accept
                    # a genuine new reading (for example a single added I).
                    if self.moving or not self.views or all(
                            line.box.right <= old.box.right + 6 and line.box.x >= old.box.x - 6
                            and (line.text == old.text or
                                 _matches(self.views[-1], job.image, old, 0, self.scale,
                                          stationary=True, backdrop=True))
                            for old in overlap):
                        continue
                for old in overlap:
                    result.remove(old)
            result.append(line)
        if missed:
            # The first OCR can finish after a list has already moved, before
            # there were any anchors. Only reuse unambiguous thumbnail matches.
            moved, shifts = locate(job.image, self.image, missed, self.scale, None)
            if shifts:
                self.lines = self._merge(result, moved)
                self._provisional = View(self.offset, self.image, tuple(self.lines))
                self.moving = self.page = True
                self._followed_body = True
                self.last_move = self.last_change
                self._untracked_since = None
                return True
        if not job.partial:
            result = self._preserve(job, result)
        self.lines = limit_rows(sorted(result, key=lambda row: (row.box.y, row.box.x)))
        self.moving = False
        if not job.partial:
            self.views.clear()
        self.views.append(View(self.offset, job.image, tuple(self.lines), tuple(clipped)))
        return True
