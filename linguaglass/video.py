"""Subtitle tracking. Geometry lives in physical pixels, references never leave memory."""
from dataclasses import dataclass
from math import ceil, floor

import numpy as np

from .types import Box, OCRLine
from .ocr_decode import limit_rows
from .scroll import Viewport

SCENES = ("auto", "page", "video", "game", "custom")
BACKENDS = ("auto", "wgc", "dxgi", "mss")


@dataclass(frozen=True)
class VideoOptions:
    scene: str = "auto"
    backend: str = "auto"
    top: int = 65
    bottom: int = 100
    enhance: bool = True
    external: str = ""

    def __post_init__(self):
        if (self.scene not in SCENES or self.backend not in BACKENDS
                or self.external not in ("", "track", "audio")
                or not 0 <= self.top <= self.bottom - 5 <= 95):
            raise ValueError("请检查视频场景、采集方式和字幕范围。")

    @property
    def explicit(self):
        return self.scene in ("video", "custom")

    def band(self, width, height):
        # The old bottom-subtitles preset is already a crop.
        if self.scene == "custom":
            return int(height*self.top/100), ceil(height*self.bottom/100)
        if height <= 260 or width >= 3*height:
            return 0, height
        return round(height*(.52 if self.scene == "game" else .65)), height


class VideoGate:
    """Require repeated moving image regions. A wheel scroll takes precedence."""
    def __init__(self, options):
        self.options = options
        self.active = options.explicit
        self.votes = 0
        self.last_vote = self.last_motion = -10.
        self.coarse = None

    def update(self, sample, dy, now, wheel=False):
        if self.options.explicit or self.options.scene == "page":
            return self.active
        if self.active and now - self.last_motion > 1.25:
            self.active = False
            self.votes = 0
            self.coarse = None
        if wheel or (dy and self.options.scene != 'game'):
            self.active = False
            self.votes = 0
            self.coarse = None
        elif dy is not None and now - self.last_vote >= .046:
            import cv2
            # Compare spatially distributed changes, not a single clock or caret.
            current = cv2.resize(sample, (80, 48), interpolation=cv2.INTER_AREA)
            if self.coarse is not None:
                diff = cv2.absdiff(current, self.coarse)
                tiles = (diff > 12).reshape(6, 8, 10, 8).mean(axis=(1, 3))
                moving = tiles > .16
                active = (moving.sum() >= 6 and moving.any(axis=0).sum() >= 3
                          and moving.any(axis=1).sum() >= 2 and cv2.countNonZero(diff) > 410)
                if active and now - self.last_vote < .5:
                    self.last_motion = now
                    self.votes = min(4, self.votes+1)
                else:
                    self.votes = 0
                if self.votes >= (2 if self.options.scene == "game" else 3):
                    self.active = True
            self.coarse, self.last_vote = current, now
        return self.active


def _roi(frame, b):
    return frame[max(0, floor(b.y)):ceil(b.bottom), max(0, floor(b.x)):ceil(b.right)]


def _gray(frame):
    import cv2
    return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame


def _strokes(crop, gray, kind):
    """Compare a single colour of ink against its local outline or backdrop."""
    import cv2
    k = min(17, max(5, (gray.shape[0] // 4) | 1))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    if kind in ("white", "yellow", "bright"):
        contrast = cv2.subtract(gray, cv2.erode(gray, kernel))
        if kind == "bright":
            mask = cv2.inRange(gray, 158, 255)
            return cv2.bitwise_and(mask, cv2.inRange(contrast, 53, 255))
        if crop.ndim == 2:
            mask = cv2.inRange(gray, 214, 255)
        elif kind == "white":
            # BGR and BGRA captures are both accepted. Alpha is immaterial.
            mask = cv2.inRange(crop, (212, 212, 212, 0), (255, 255, 255, 255))
        else:
            mask = cv2.inRange(crop, (0, 178, 208, 0), (145, 255, 255, 255))
        return cv2.bitwise_and(mask, cv2.inRange(contrast, 72, 255))
    contrast = cv2.subtract(cv2.dilate(gray, kernel), gray)
    if kind == "dark":
        mask = (cv2.inRange(gray, 0, 42) if crop.ndim == 2 else
                cv2.inRange(crop, (0, 0, 0, 0), (52, 52, 52, 255)))
        return cv2.bitwise_and(mask, cv2.inRange(contrast, 84, 255))
    mask = cv2.inRange(gray, 0, 95)
    return cv2.bitwise_and(mask, cv2.inRange(contrast, 64, 255))


def _ink_mask(crop, gray):
    """Ignore texture around white, yellow or black type if enough fine strokes exist."""
    import cv2
    # A bright backdrop can surround every black letter with false white
    # edges. Prefer the opposite polarity when the backdrop is mostly bright.
    bright_backdrop = cv2.countNonZero(cv2.inRange(gray, 144, 255)) > gray.size*.5
    kinds = (("dark", "white", "yellow", "shadow", "bright") if bright_backdrop else
             ("white", "yellow", "dark", "bright", "shadow"))
    for kind in kinds:
        if kind == "yellow" and crop.ndim == 2:
            continue
        mask = _strokes(crop, gray, kind)
        count = cv2.countNonZero(mask)
        if max(8, gray.size*.023) <= count <= gray.size*.42:
            break
    return kind, mask, count


class Ink:
    """Pin the stroke positions of a recognized line, not the surrounding rectangle."""
    def __init__(self, frame, row):
        self.row = row
        crop = _roi(frame, row.box)
        self.gray = _gray(crop)
        self.kind, self.mask, self.count = _ink_mask(crop, self.gray)
        self.misses = 0
        self.first_miss = 0.
        self.challenger = None
        self.width = max(8, round(self.gray.shape[0]*.50))
        if self.gray.shape[1] > self.width*2:
            self.mass = self._sums(self.mask)
        else:
            self.mass = None

    def _sums(self, mask):
        import cv2
        cols = cv2.reduce(mask, 0, cv2.REDUCE_SUM, dtype=cv2.CV_32S).ravel()
        # Slide the window one pixel at a time so an edit at a bin boundary
        # cannot vanish between two partially changed character columns.
        cum = np.empty(len(cols)+1, dtype=np.int32)
        cum[0] = 0
        np.cumsum(cols, dtype=np.int32, out=cum[1:])
        return cum[self.width:] - cum[:-self.width]

    def matches(self, frame, *, coarse=False, near=False):
        import cv2
        crop = _roi(frame, self.row.box)
        if crop.shape[:2] != self.gray.shape:
            return False
        gray = _gray(crop)
        if cv2.norm(self.gray, gray, cv2.NORM_INF) <= 12:
            return True
        if self.count < max(8, self.gray.size*.023):
            return False
        check = _strokes(crop, gray, self.kind)
        common = cv2.bitwise_and(self.mask, check)
        kept = cv2.countNonZero(common)
        observed = cv2.countNonZero(check)
        if kept < .81*self.count or kept < .72*observed:
            return False
        if coarse:
            return not near or (kept >= .975*self.count and kept >= .91*observed)
        # A single changed word in a long caption must invalidate the old line.
        threshold = max(12, self.width*1.45)
        if self.mass is not None and max(observed, self.count)-kept > threshold:
            shared = self._sums(common)
            ink = np.maximum(self.mass, self._sums(check))
            if np.any((ink-shared > 255*threshold) & (shared < ink*.50)):
                # Compression can toggle edge pixels around the colour cutoff.
                # Only reject a local word if the actual luminance changed too.
                delta = cv2.inRange(cv2.absdiff(self.gray, gray), 56, 255)
                altered = cv2.bitwise_and(cv2.bitwise_xor(self.mask, check), delta)
                if np.any((self._sums(altered) > 255*threshold) & (shared < ink*.50)):
                    return False
        return True


@dataclass(frozen=True)
class VideoScan:
    generation: int
    image: np.ndarray
    top: int
    bottom: int
    caption: bool
    partial: bool = False
    fast: bool = False
    focus: tuple | None = None
    known: tuple = ()
    retry: bool = False
    baseline: Box | None = None


def _overlaps(a, b):
    dx = min(a.right, b.right) - max(a.x, b.x)
    dy = min(a.bottom, b.bottom) - max(a.y, b.y)
    return dx > .45*min(a.w, b.w) and dy > .52*min(a.h, b.h)


def join_caption_lines(rows, lookup=None):
    """Join a wrapped English sentence only after tracking each line separately."""
    if len(rows) < 2:
        return rows
    result = []
    i = 0
    while i < len(rows):
        a = rows[i]
        i += 1
        if i < len(rows):
            b = rows[i]
            u,v = a.box,b.box
            height = max(u.h,v.h)
            # Keep dialogue turns, short UI labels and explicit corrections separate.
            if (min(a.confidence,b.confidence) >= .84 and len(a.text.split()) >= 3
                    and len(b.text.split()) >= 2 and b.text[:1].islower()
                    and not a.text.rstrip().endswith((".","?","!",":","…","”",'"'))
                    and not a.text.startswith(("-","—","•"))
                    and max(u.w,v.w) > height*5
                    and min(u.h,v.h) >= .60*height
                    and abs((u.x+u.w/2)-(v.x+v.w/2)) < height*1.1
                    and .60*height <= v.y-u.y <= 1.42*height
                    and not (lookup and (lookup(a.text) or lookup(b.text)))):
                x = min(u.x,v.x)
                region = Box(x,u.y,max(u.right,v.right)-x,v.bottom-u.y)
                a = OCRLine(a.text+" "+b.text,region,min(a.confidence,b.confidence))
                i += 1
        result.append(a)
    return result


def motion_bounds(before, after, width, height):
    """Estimate where the picture is playing without reading a window or browser API."""
    import cv2
    delta = cv2.absdiff(before, after)
    changed = cv2.inRange(delta, 6, 255)
    joined = cv2.dilate(changed, np.ones((5,7), np.uint8))
    count,_,stats,_ = cv2.connectedComponentsWithStats(joined)
    if count <= 1:
        return None
    x,y,w,h,_ = map(int,max(stats[1:], key=lambda r:r[4]))
    gh,gw = delta.shape
    if (w < 12 or h < 7 or w/float(h) > 4.5
            or cv2.countNonZero(changed[y:y+h,x:x+w]) < 40):
        return None
    # A talking head can move much less than the entire player. Keep a margin
    # for captions, and let the unabridged pass cover static text on the page.
    mx = max(9, round(w*(.16 if w<gw*.45 else .045)))
    my = max(12,round(h*(.22 if h<gh*.45 else .065)))
    return (max(0,int((x-mx)*width/gw)),max(0,int((y-my)*height/gh)),
            min(width,ceil((x+w+mx)*width/gw)),min(height,ceil((y+h+my)*height/gh)))


class VideoViewport(Viewport):
    """Fast, separate subtitle checks. Continue sampling the rest of the picture."""
    def __init__(self, options, width, height):
        super().__init__()
        self.band = options.band(width, height)
        self.anchors = []
        self.last_read = self.last_other = self.last_check = -10.
        self.next_area = 0
        self.urgent = True
        self.frame_height = height
        self.others = [(a,b) for a,b in ((0, self.band[0]), (self.band[1], height)) if b-a >= 18]
        self.pending_areas = set(range(len(self.others)))
        self.band_hits = 0
        self.check_pending = False
        self.supplement = {}
        self.last_change = -10.
        self.last_caption = None
        self.retry_time = {}
        self.misses = {}
        self.confirm_above = options.scene == 'video'
        self.unconfirmed = {}
        self.baselines = {}
        self.focus = self.motion_ref = None
        self.motion_time = self.focus_time = -10.
        self.width = width
        self.target_motion = options.scene != "custom" and height >= 400 and width >= 720

    def adopt(self, previous, current, rows):
        if previous is None or previous.shape != current.shape:
            return
        for row in rows:
            if _roi(previous, row.box).size:
                ref = Ink(previous, row)
                if ref.matches(current):
                    self.anchors.append(ref)
        self.lines = [ref.row for ref in self.anchors]
        self.band_hits = sum(self.in_band(row) for row in self.lines)

    def watch(self, sample, frame, now, changed=True):
        if self.image is None or changed:
            import cv2
            self.last_change = now
            if self.target_motion and now-self.motion_time >= .12:
                coarse = cv2.resize(sample,(240,150),interpolation=cv2.INTER_AREA)
                if self.motion_ref is not None:
                    box = motion_bounds(self.motion_ref,coarse,self.width,self.frame_height)
                    if box:
                        self.focus,self.focus_time = box,now
                    elif now-self.focus_time >= .75:
                        self.focus = None
                self.motion_ref,self.motion_time = coarse,now
            prev = self.image
            def has_change(area):
                if prev is None or prev.shape != sample.shape:
                    return True
                a,b = area
                return cv2.norm(prev[a:b], sample[a:b], cv2.NORM_INF) != 0
            if has_change(self.band):
                self.dirty = True
            for i, area in enumerate(self.others):
                if i not in self.pending_areas and has_change(area):
                    self.pending_areas.add(i)
            self.image = sample
        self.check_pending |= changed
        if not self.anchors or now - self.last_check < .022:
            return False
        self.last_check = now
        changed, self.check_pending = self.check_pending, False
        kept = []
        for ref in self.anchors:
            if not changed and not ref.misses:
                kept.append(ref)
                continue
            ref.misses = 0 if ref.matches(frame) else ref.misses+1
            if not ref.misses:
                kept.append(ref)
                continue
            if ref.misses == 1:
                # Start recognition now, while retaining the old line briefly.
                # A single noisy frame must not turn the overlay off and on.
                ref.first_miss = now
            elapsed = now-ref.first_miss
            # Compression over a bright moving patch may obscure one letter
            # for a few frames. Retain only a strong whole-line match while
            # the urgent scan completes. A replacement can take over at once.
            if (ref.misses == 1 or elapsed < .045 or
                    (elapsed < .38 and ref.matches(frame, coarse=True, near=elapsed >= .16))):
                kept.append(ref)
                if ref.misses > 1:
                    continue
            if self.in_band(ref.row):
                self.urgent = self.dirty = True
            else:
                for i,(a,b) in enumerate(self.others):
                    if a <= ref.row.box.y+ref.row.box.h/2 < b:
                        self.pending_areas.add(i)
                        self.next_area = i
                        self.last_other = min(self.last_other, now-.55)
        if len(kept) == len(self.anchors):
            return False
        self.anchors = kept
        self.lines = [a.row for a in kept]
        self.band_hits = sum(self.in_band(row) for row in self.lines)
        return True

    def in_band(self, row):
        return self.band[0] <= row.box.y+row.box.h/2 < self.band[1]

    def _fast_job(self, top, bottom, caption, now):
        focus = self.focus
        if focus:
            l,t,r,b = focus
            start,end = max(top,t), min(bottom,b)
            if end-start >= 48:
                # A still letterbox below a moving picture can contain the
                # only dialogue. Keep the horizontal player bounds, but
                # include the rest of the priority band underneath it.
                focus = (l, start-top, r, (bottom if caption else end)-top)
            else:
                focus = None
        key = (top,bottom)
        in_picture = focus and (not caption or self.focus[3] >= top+48)
        retry = bool(self.misses.get(key,0) >= 2 and now-self.retry_time.get(key,-10.)>1.60
                     and ((caption and not self.focus) or (in_picture and
                          (caption or self.focus[3]<=self.band[0]+50))))
        if retry:
            self.retry_time[key] = now
        hint, last_seen = self.baselines.get(key, (None, -10.))
        return VideoScan(self.generation,self.image,top,bottom,caption,fast=True,
                         focus=focus,known=tuple(self.anchors),retry=retry,
                         baseline=hint if now-last_seen < 2.5 else None)

    def plan(self, now):
        if self.image is None:
            return None
        locked = any(self.in_band(line) for line in self.lines)
        # A slowly changing second line still needs a periodic opportunity.
        period = .32 if locked else .080
        # Even on a slow machine each pending area must get its turn. Compare
        # the last job's type as well as time: one long scan cannot starve its peer.
        # Inline players can lie entirely above the default caption band.
        above = self.focus and self.focus[3] <= self.band[0]+self.frame_height*.12
        due = self.pending_areas and now-self.last_other >= (.18 if above else .54)
        if (self.urgent or (self.dirty and now-self.last_read >= period)) and (
                self.last_caption is not True or not due):
            self.urgent = False
            self.last_read = now
            self.dirty = False
            self.last_caption = True
            return self._fast_job(*self.band, True, now)
        # A subtitle scan must not consume the one dirty event for a static title.
        if due:
            if self.next_area not in self.pending_areas:
                self.next_area = min(self.pending_areas)
            self.pending_areas.remove(self.next_area)
            a,b = self.others[self.next_area]
            self.next_area = (self.next_area+1) % len(self.others)
            self.last_other = now
            # Overlap both scans at the boundary to protect straddling rows.
            self.last_caption = False
            return self._fast_job(max(0, a-42),min(self.frame_height, b+42),False, now)
        # A deferred detector pass recovers dim text, menus and unusual fonts.
        # Do not run a multi-second full detector in front of fast moving captions.
        if self.supplement and now-self.last_change >= .30:
            key = next(iter(self.supplement))
            top,bottom,caption = self.supplement.pop(key)
            return VideoScan(self.generation,self.image,top,bottom,caption)
        return None

    def accept_video(self, job, rows, original, current):
        # Revalidate at native resolution even if many frames elapsed during inference.
        if job.fast:
            key = (job.top,job.bottom)
            self.supplement[key] = (job.top,job.bottom,job.caption)
            self.misses[key] = 0 if any(len(row.text)>=5 for row in rows) else self.misses.get(key,0)+1
        new = []
        # Index by vertical strip so a dense list does not hold the capture lock
        # for a quadratic set of overlap checks on unrelated rows.
        previous, accepted = {}, {}
        def strips(box):
            return range(floor(box.y/40), ceil(box.bottom/40))
        def index(table, ref):
            for k in strips(ref.row.box):
                table.setdefault(k, []).append(ref)
        def match(table, box):
            for k in strips(box):
                for ref in table.get(k, ()):
                    if _overlaps(ref.row.box, box):
                        return ref
        def add(ref):
            new.append(ref)
            index(accepted, ref)
        for prior in self.anchors:
            index(previous, prior)
        check_short = self.confirm_above and job.fast and not job.caption and job.focus
        candidates = []
        for row in rows:
            b = row.box
            row = OCRLine(row.text, Box(b.x, b.y+job.top, b.w, b.h), row.confidence)
            if (not row.text or b.h < 3 or b.w < 2 or not _roi(original, row.box).size
                    or match(accepted, row.box)):
                continue
            prior = match(previous, row.box)
            # Video compression makes a tiny final dot appear and disappear
            # between otherwise identical OCR reads. Keep the existing cache
            # key only while the same sentence is tracked in the same place.
            if (prior and len(row.text) >= 10 and ' ' in row.text and
                    (prior.row.text+"." == row.text or row.text+"." == prior.row.text)
                    and not min((prior.row.text,row.text), key=len).endswith(".")):
                row = OCRLine(prior.row.text, row.box, row.confidence)
            # Moving textures can produce isolated words above the subtitles.
            # Confirm them on the next pass. Do not delay dialogue, stationary
            # detector results, or the regular page/game recognition paths.
            if (check_short and not prior and len(row.text) < 11 and ' ' not in row.text
                    and row.box.w < (job.focus[2]-job.focus[0])*.24 and row.confidence < .975):
                candidates.append(row)
                if not any(p.text == row.text and _overlaps(p.box, row.box)
                           for p in self.unconfirmed.get(job.top, ())):
                    continue
            if (prior and prior.row.text == row.text and prior.row.box == row.box
                    and prior.matches(current)):
                prior.challenger = None
                add(prior)
                continue
            anchor = Ink(original, row)
            if original is not current and not anchor.matches(current):
                if job.caption:
                    self.dirty = True
                continue
            if prior and prior.matches(current):
                old = prior.row
                if old.text == row.text:
                    prior.challenger = None
                    add(prior)
                    continue
                # A new word may sit entirely outside the original anchor.
                grew = (row.confidence >= .85 and len(row.text) > len(old.text)
                        and row.box.w > old.box.w * 1.09)
                if not grew and prior.challenger != row.text:
                    prior.challenger = row.text
                    add(prior)
                    self.dirty = True
                    continue
            add(anchor)
        self.unconfirmed[job.top] = candidates
        if job.fast:
            lines = [a.row.box for a in new if a.row.confidence >= .89
                     and len(a.row.text) >= 6 and a.row.box.w >= 4*a.row.box.h]
            if lines:
                # The last line of a two-line caption shares the baseline of
                # the next one. Store only geometry, never a frozen image.
                self.baselines[job.top, job.bottom] = (max(lines,key=lambda b:b.bottom),
                                                      self.last_change)
        keep = [a for a in self.anchors if not match(accepted, a.row.box)]
        all_rows = sorted(new + keep, key=lambda a:(a.row.box.y, a.row.box.x))
        self.lines = limit_rows([a.row for a in all_rows])
        allowed = set(self.lines)
        self.anchors = [a for a in all_rows if a.row in allowed]
        self.band_hits = sum(self.in_band(row) for row in self.lines)
        return True
