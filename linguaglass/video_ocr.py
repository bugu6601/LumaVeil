"""Recover small captions without rescaling a whole monitor to the detector size."""
import cv2
import numpy as np

from .ocr_decode import screen_candidate, normalize_text
from .types import OCRLine, Box
from .video import _gray, _overlaps


def proposals(frame):
    """Find high contrast, similarly sized glyphs in a horizontal run at native scale."""
    gray = _gray(frame)
    h,w = gray.shape
    # White and yellow text with an outline or a drop shadow.
    k = max(7, min(23, (w//115)|1))
    field = cv2.erode(gray, cv2.getStructuringElement(cv2.MORPH_RECT, (k,k)))
    contrast = cv2.subtract(gray, field)
    for level, difference in ((202, 121), (151, 60)):
        mask = cv2.bitwise_and(cv2.inRange(gray, level, 255),
                              cv2.inRange(contrast, difference, 255))
        boxes = _runs(mask)
        if boxes:
            return boxes
    # Dark captions against a pale picture.
    return _runs(cv2.bitwise_and(cv2.inRange(gray,0,62),
                                cv2.inRange(cv2.subtract(cv2.dilate(gray, np.ones((k,k),np.uint8)),gray),95,255)))


def small_proposals(frame):
    """Find thin white captions even when a player was paused before startup."""
    gray = _gray(frame)
    field = cv2.erode(gray,np.ones((7,7),np.uint8))
    mask = cv2.bitwise_and(cv2.inRange(gray,145,255),
                          cv2.inRange(cv2.subtract(gray,field),95,255))
    return [b for b in _runs(mask,small=True) if b.w>=4*b.h and b.h<=29 and b.y>1]


def _runs(mask, *, small=False):
    h,w = mask.shape
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if count <= 1 or count > 16000:
        return []
    limit = 21 if small else max(40, min(142, w//16))
    valid = stats[1:][(stats[1:, 3] >= 6) & (stats[1:, 3] <= limit)
                      & (stats[1:, 2] <= (1.6 if small else 2)*stats[1:, 3]) & (stats[1:, 4] >= 11)]
    if len(valid) > 2400:
        return []
    bands = []
    for x,y,ww,hh,mass in sorted(valid.tolist(), key=lambda t:-t[3]):
        if mass < .12*ww*hh:
            continue
        for mid, size, group in bands:
            if hh >= size*.47 and abs(mid-y-hh/2) < size*.34:
                group.append((x,y,x+ww,y+hh))
                break
        else:
            if len(bands) < 88:
                bands.append((y+hh/2, hh, [(x,y,x+ww,y+hh)]))
    found = []
    for _,size,group in bands:
        group.sort()
        runs = []
        for char in group:
            if not runs or char[0]-runs[-1][-1][2] > size*1.52:
                runs.append([])
            runs[-1].append(char)
        for run in runs:
            if len(run) < 2:
                continue
            a = min(c[0] for c in run)
            b = max(c[2] for c in run)
            y = min(c[1] for c in run)
            end = max(c[3] for c in run)
            if b-a < size or end-y > 1.65*size:
                continue
            score = min(len(run),32) * size / (1 + abs((a+b)/w-1))
            pad = max(2, round((end-y)*.21))
            left, top = max(0,a-pad), max(0,y-pad)
            right = min(w,b+2*pad)
            bottom = min(h,end+pad)
            found.append((score,Box(left,top,right-left,bottom-top)))
    # Upper/lower case and ascenders can form separate groups on the same
    # baseline. Unite those fragments before the recognizer sees a partial word.
    boxes = []
    for score,b in sorted(found, key=lambda pair:-pair[0])[:32]:
        for i,(rank,old) in enumerate(boxes):
            overlap = min(old.bottom,b.bottom)-max(old.y,b.y)
            gap = max(old.x,b.x)-min(old.right,b.right)
            if (overlap >= .54*min(old.h,b.h) and max(old.h,b.h) <= 2*min(old.h,b.h)
                    and gap <= min(old.h,b.h)*.75):
                x,y = min(old.x,b.x),min(old.y,b.y)
                boxes[i] = rank,Box(x,y,max(old.right,b.right)-x,max(old.bottom,b.bottom)-y)
                break
        else:
            boxes.append((score,b))
    return [b for _,b in boxes[:6]]


def _shortlist(boxes):
    """Recognize both pieces of a centred subtitle ahead of unrelated tiny controls."""
    if len(boxes) <= 2:
        return boxes
    pairs = []
    for a in boxes:
        for b in boxes:
            if (a is b or a.y >= b.y or min(a.h,b.h) < .60*max(a.h,b.h)
                    or not .54*min(a.h,b.h) < b.y-a.y <= 1.65*max(a.h,b.h)
                    or max(a.w,b.w) < 5*max(a.h,b.h)):
                continue
            alignment = abs(a.x+a.w*.5-b.x-b.w*.5)
            if alignment < max(a.h, b.h)*1.2:
                pairs.append((a.w+b.w, a, b))
    def weight(box):
        return min(box.w,box.h*20) * min(1.,box.w/(5*box.h))
    broad = sorted((b for b in boxes if b.w>2*b.h and b.h>=12),key=weight,reverse=True)
    if pairs:
        score,a,b = max(pairs, key=lambda pair:pair[0])
        # A pair of aligned sidebar labels must not bury the actual caption.
        other = next((c for c in broad if c not in (a,b) and
                      (weight(c)>.38*score or c.w>=c.h*9)), None)
        return [a,b,other] if other else [a,b]
    return (broad or boxes)[:3]


def _localized(frame, focus, enhance):
    x,y,r,b = focus
    crop = frame[y:b,x:r]
    # A shrunken floating player may have 10-pixel strokes. Interpolate only
    # this area, then put its boxes back in the captured physical coordinates.
    scale = 2 if enhance and r-x <= 1100 and b-y <= 700 else 1
    if scale==2:
        crop = cv2.resize(crop,None,fx=2,fy=2,interpolation=cv2.INTER_CUBIC)
    return [Box(x+a.x//scale,y+a.y//scale,(a.w+scale-1)//scale,(a.h+scale-1)//scale)
            for a in proposals(crop)]


def read_caption(engine, frame, source, enhance=True, *, fast=False, focus=None,
                 known=(), original=None, top=0, retry=False, baseline=None):
    """One batched recognition pass for likely glyphs, then local contrast on misses."""
    direct = getattr(engine, "_read_crops", None)
    if not callable(direct) or min(frame.shape[:2]) < 10:
        return engine(frame)
    boxes = _localized(frame,focus,enhance) if focus else []
    if not boxes or not any(b.w>=b.h*2.5 for b in boxes):
        boxes = proposals(frame)
    if fast:
        if enhance and (not focus or not any(b.w>=4*b.h for b in boxes)):
            mini = small_proposals(frame)
            boxes = [b for b in boxes if not any(_overlaps(b,m) and
                     m.w>=b.w*.9 for m in mini[:2])] + mini[:2]
        ranked = _shortlist(boxes)
        # Don't discard one-word interjections merely because two longer
        # recommendations below the player happened to line up. Use a
        # verified subtitle's centre and baseline, then the visible focus.
        x,_,right,_ = focus or (0,0,frame.shape[1],frame.shape[0])
        middle = (x+right)*.5
        def distance(b):
            if baseline is not None:
                dx = abs(b.x+b.w*.5-baseline.x-baseline.w*.5)
                dy = abs(b.y+top+b.h*.5-baseline.y-baseline.h*.5)
                if (.48*baseline.h <= b.h <= 1.65*baseline.h and
                        dy < baseline.h*.82 and dx < baseline.h*1.75):
                    return (0,dx+dy)
            return (1,abs(b.x+b.w*.5-middle))
        short = [b for b in boxes if b.h >= 10 and 1.02*b.h <= b.w <= 4.4*b.h]
        if short:
            best = min(short,key=distance)
            rank,offset = distance(best)
            if best not in ranked and (not rank or offset < (right-x)*.16):
                ranked = [best]+ranked[:3]
        if not focus and enhance:
            # Include a small distant player in the first batch before there
            # are two frames from which to infer its position.
            extra = next((b for b in mini if b not in ranked and b.w >= 6*b.h),None)
            if extra:
                ranked.append(extra)
        boxes = ranked
    reused = []
    if fast and known and original is not None:
        fresh = []
        for box in boxes:
            for ref in known:
                old = ref.row.box
                if (abs(old.x-box.x)<=3 and abs(old.y-box.y-top)<=3 and abs(old.w-box.w)<=4
                        and abs(old.h-box.h)<=4 and not ref.challenger and ref.matches(original)):
                    reused.append(OCRLine(ref.row.text,Box(old.x,old.y-top,old.w,old.h),
                                          ref.row.confidence))
                    break
            else:
                fresh.append(box)
        boxes = fresh
    def decode(batch, adjusted):
        crops = []
        for b in batch:
            crop = frame[b.y:b.bottom,b.x:b.right]
            if not adjusted and enhance and b.h <= 22:
                crop = cv2.resize(crop,None,fx=2,fy=2,interpolation=cv2.INTER_CUBIC)
            if adjusted:
                gray = _gray(crop)
                # Retain anti-aliased edges, fade bright scenery behind strokes.
                levels = cv2.subtract(gray, cv2.erode(gray, np.ones((9,9), np.uint8)))
                gray = cv2.max(levels, cv2.subtract(gray, 155))
                gray = cv2.convertScaleAbs(gray, alpha=1.75)
                crop = cv2.cvtColor(255-gray, cv2.COLOR_GRAY2BGR)
                if b.h < 34:
                    crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
            crops.append(crop)
        output = direct(crops)
        result = []
        for box, text, score in zip(batch, output.txts, output.scores):
            text = normalize_text(text)
            if float(score) >= (.85 if len(text) >= 5 else .93) and screen_candidate(text,source):
                result.append(OCRLine(text,box,float(score)))
        return result
    rows = decode(boxes, False) if boxes else []
    if enhance and boxes:
        weak = [b for b in boxes if not any(r.box == b and r.confidence >= .94 for r in rows)]
        if fast:
            weak = [b for b in weak if b.w > 2.8*b.h or (baseline and not distance(b)[0])][:2]
        for row in decode(weak, True) if weak else []:
            if any(r.box == row.box and r.confidence >= row.confidence for r in rows):
                continue
            rows = [r for r in rows if r.box != row.box]+[row]
    if fast:
        rows += reused
        if retry and not any(len(r.text)>=5 for r in rows):
            # Recover unoutlined text or a small single line that fragmented.
            # Bound the retry by area, not by the desktop resolution.
            x,y,r,b = focus or (0,0,frame.shape[1],frame.shape[0])
            y = max(y,b-min(320,max(120,round((b-y)*.46))))
            if r-x > 1450:
                center = (x+r)//2
                x,r = center-725,center+725
            normal = [OCRLine(row.text,Box(row.box.x+x,row.box.y+y,row.box.w,row.box.h),row.confidence)
                      for row in engine(frame[y:b,x:r])]
            rows = normal+[row for row in rows if not any(_overlaps(row.box,n.box) for n in normal)]
        return sorted(rows, key=lambda r:(r.box.y, r.box.x))
    if len(boxes) >= 6:
        # Dense menus and busy scenes can exhaust the fast proposal budget.
        # Preserve small captions overlooked by the full detector as well.
        normal = engine(frame)
        rows = normal + [r for r in rows if not any(_overlaps(r.box,n.box) for n in normal)]
    elif not rows:
        rows = engine(frame)
    # A partial high-contrast proposal can contain just one word. Fall back
    # to the original detector for small, isolated candidates.
    elif max(len(r.text) for r in rows) < 4:
        normal = engine(frame)
        rows = normal + [r for r in rows if not any(_overlaps(r.box,n.box) for n in normal)]
    return sorted(rows, key=lambda r:(r.box.y, r.box.x))
