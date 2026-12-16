"""Recognize complete rows in bounded groups, sharing the loaded OCR models."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging
from types import SimpleNamespace

from .ocr_decode import MAX_VISIBLE_LINES, decode_ocr_result, limit_rows, spread_indices
from .types import Box, OCRLine
from .unit_columns import matches_unit


def cpu_workers(available):
    # Each ONNX CPU run is already threaded. Leave headroom for the translator,
    # capture and the foreground app instead of scheduling one task per core.
    return 3 if available >= 12 else 2 if available >= 8 else 1


def _read_wave(read, groups, pool):
    if pool is None:
        return [read(groups[0])]
    try:
        futures = [pool.submit(read, group) for group in groups]
        return [item.result() for item in futures]
    except Exception:
        # A CPU backend may reject simultaneous inference calls. Finish the
        # outstanding work before retrying, and propagate any serial error.
        pool.shutdown(wait=True, cancel_futures=True)
        logging.getLogger(__name__).warning("Retrying OCR on one worker", exc_info=True)
        return None


def read_blocks(boxes, read, progress, *, workers=1, viewport=True, grouped=False):
    """Partition *after* detection, so a row can never straddle two tiles.

    Each group consists of complete, original-position crops. Only this
    coordinator publishes results, in reading order, including on cancellation.
    """
    rows = []
    if not len(boxes):
        return rows
    # Keep the historical first-page helper budget for standalone callers.
    # Live viewports distribute the budget over the entire screen.
    limit = MAX_VISIBLE_LINES if viewport else 40
    total = len(boxes)
    if viewport:
        # A table can contain many changing percentages and other fields
        # outside the source language. Only displayed lines consume the text
        # budget. Bound the extra work even if all cells turn out to be numbers.
        selected = spread_indices(total, 2 * limit if grouped else limit)
        # Give a first look at both ends even when inference is slow or the
        # user starts scrolling before the entire page is read.
        if grouped and len(selected) > 8 and len(boxes[0]) > 1:
            # The first four distinct crops have the widest coverage.
            selected = selected[:4] + selected[-2:] + selected[4:-2]
        elif len(selected) > 8:
            selected = selected[:2] + selected[-2:] + selected[2:-2]
        boxes = [boxes[i] for i in selected]
        total = len(boxes)
    # A small synchronous batch loads the recognizer before concurrency. GPU
    # sessions run serial batches, never simultaneous DirectML calls.
    workers = max(1, min(workers, (total - 4) // 6, 4))
    done = 0
    pool = None
    try:
        while done < total:
            if done and workers > 1 and pool is None:
                pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ocr-row")
            if pool is not None:
                groups = [boxes[i:i + 6] for i in range(done, min(done + workers * 6, total), 6)]
            else:
                count = 4 if not done and total > 8 else 12
                groups = [boxes[done:done + count]]
            chunks = _read_wave(read, groups, pool)
            if chunks is None:
                workers, pool = 1, None
                continue
            for chunk in chunks:
                rows.extend(chunk)
            rows.sort(key=lambda row: (row.box.y, row.box.x))
            done += sum(map(len, groups))
            if len(rows) >= limit:
                return limit_rows(rows, limit) if grouped else rows[:limit]
            if done < total and progress is not None and progress(rows.copy(), done, total) is False:
                break
    finally:
        if pool is not None:
            pool.shutdown()
    return rows


def _cell_groups(boxes, frame, scale):
    """Share recognition of identical ink in a dense table within this frame.

    The low-resolution detector can produce >192 boxes even though only a
    fraction are distinct or useful in the requested language. Compare every
    native pixel within the ink bounds, including colour. Never infer a value
    from the column, the shape of a number, or text read on a previous frame.
    """
    if frame is None or not 48 <= len(boxes) <= 4 * MAX_VISIBLE_LINES:
        return None
    import cv2
    import numpy as np
    rects = np.asarray(boxes)
    if rects.ndim != 3 or rects.shape[1:] != (4, 2) or not np.isfinite(rects).all():
        return None
    corners = np.rint(rects / scale).astype(np.int32)
    starts, ends = corners.min(axis=1), corners.max(axis=1)
    groups = {}
    exemplars = {}
    for i, box in enumerate(boxes):
        x, y = starts[i]
        r, b = ends[i]
        key = i
        if (0 <= x < r <= frame.shape[1] and 0 <= y < b <= frame.shape[0]
                and 16 <= r - x <= 480 and 8 <= b - y <= 96):
            tile = frame[y:b, x:r]
            gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY) if tile.ndim == 3 else tile
            # Backgrounds can have faint gridlines. The threshold only finds
            # the outer bounds, never approximates pixels in the comparison.
            background = int(gray[0, gray.shape[1] // 2])
            mask = cv2.threshold(cv2.absdiff(gray, background), 20, 255, cv2.THRESH_BINARY)[1]
            left, top, w, h = cv2.boundingRect(mask)
            # Require a margin on all sides. Clipped, touching, textured,
            # tiny and blank cells must be recognized independently.
            if (left and top and left + w < r - x and top + h < b - y and h >= 7 and 8 <= w <= 20 * h):
                ink = tile[top:top + h, left:left + w]
                # Keep a view of the current frame, not a copy of every crop.
                # The hash only selects a candidate, including on collision.
                signature = (w, h, hash(ink.tobytes()))
                if signature not in exemplars:
                    exemplars[signature] = ink
                    key = signature
                elif np.array_equal(exemplars[signature], ink):
                    key = signature
        groups.setdefault(key, []).append(box)
    if len(boxes) - len(groups) < max(8, len(boxes) // 8):
        # A dense live table can have a different value in every cell. In
        # that case still count only useful rows against the display budget.
        # Do not extend work on unstructured text or ordinary documents.
        if len(boxes) <= MAX_VISIBLE_LINES:
            return None
        height = max(1., np.median(ends[:, 1] - starts[:, 1]))
        bands = np.rint((starts[:, 1] + ends[:, 1]) / (2 * height))
        _, counts = np.unique(bands, return_counts=True)
        if counts[counts >= 4].sum() < .6 * len(boxes):
            return None
    return sorted(groups.values(), key=lambda group: -len(group))


def _exclude_units(boxes, units, scale, covered):
    """Skip only short cells whose trailing unit was verified on this frame."""
    import numpy as np
    points = np.asarray(boxes) / scale
    if points.ndim != 3 or points.shape[1:] != (4, 2):
        return boxes
    bands = {}
    for unit in units:
        bands.setdefault(int((unit.y + unit.h/2) // 32), []).append(unit)
    keep = []
    for box, (x, y), (r, bottom) in zip(boxes, points.min(axis=1), points.max(axis=1)):
        if any(matches_unit(x, y, r, bottom, u)
               for k in range(int(y//32), int(bottom//32)+1) for u in bands.get(k, ())):
            if covered is not None:
                covered.append(Box(float(x), float(y), float(r-x), float(bottom-y)))
        else:
            keep.append(box)
    return keep


def read_page(engine, sample, scale, source, progress, *, workers=1, viewport=False,
              meters=None, native=None, covered=None, units=()) -> list[OCRLine]:
    """Detect once, then yield cumulative partial readings in screen coordinates.

    The callback receives a fresh list and the number of *boxes* processed.
    Detection runs once across the whole image. Only CPU recognition of
    disjoint text crops can run in parallel.
    """
    previous = engine.use_rec
    try:
        detection = engine(sample, use_rec=False)
    finally:
        # RapidOCR stores per-call flags on the engine shared by future frames.
        engine.use_rec = previous
    boxes = getattr(detection, "boxes", None)
    if boxes is None or not len(boxes):
        return []
    if units:
        boxes = _exclude_units(boxes, units, scale, covered)
        if not boxes:
            return []

    groups = _cell_groups(boxes, native, scale) if viewport else None

    def recognize(batch):
        reps = [group[0] for group in batch] if groups is not None else batch
        result = engine.recognize_txt(engine.crop_text_regions(sample, reps))
        if groups is not None:
            # Reattach the original detection rectangle to *each* instance.
            # All coordinates remain in sample space until the normal decoder.
            raw = SimpleNamespace(boxes=[], txts=[], scores=[])
            for group, text, score in zip(batch, result.txts, result.scores):
                raw.boxes.extend(group)
                raw.txts.extend([text] * len(group))
                raw.scores.extend([score] * len(group))
        else:
            raw = SimpleNamespace(boxes=batch, txts=result.txts, scores=result.scores)
        # recognize_txt bypasses RapidOCR's final confidence filter. Retain
        # its threshold as well as the application's script and score checks.
        fields = [] if meters is not None else None
        rows = decode_ocr_result(raw, scale, source=source, meters=fields,
                                 covered=covered if groups is not None else None)
        if fields:
            meters.extend(row for row in fields if row.confidence >= engine.text_score)
        return [row for row in rows if row.confidence >= engine.text_score]

    return read_blocks(groups if groups is not None else boxes, recognize, progress,
                       workers=workers, viewport=viewport, grouped=groups is not None)
