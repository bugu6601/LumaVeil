"""Synthetic table fixtures. These do not open Windows apps or read the desktop."""
from collections import Counter
from types import SimpleNamespace

import numpy as np
import pytest

from linguaglass.ocr_decode import MAX_VISIBLE_LINES
from linguaglass.page_ocr import _cell_groups, read_page


class Grid:
    use_rec = True
    text_score = .75

    def __init__(self, *, scale=1., unique=False):
        rows, cols = 28, 10
        self.frame = np.zeros((rows * 30, cols * 60, 3), np.uint8)
        self.labels = {}
        self.seen = []
        boxes = []
        for y in range(rows):
            for x in range(cols):
                x0, y0 = x * 60, y * 30
                boxes.append([[x0, y0], [x0 + 50, y0], [x0 + 50, y0 + 24], [x0, y0 + 24]])
                tile = self.frame[y0:y0 + 24, x0:x0 + 50]
                tile[5:19, 5:45:3] = 255
                changed = unique and x < 6
                # Interior pixels distinguish ink with identical bounding boxes.
                # For the first numeric column even a one-level change matters.
                tile[9, 18, 2] = y if x == 7 or changed else 0
                tile[11, 18, 1] = x + 1 if changed or x >= 6 else 1
                self.labels[x0 * scale, y0 * scale] = (
                    f"{y if changed else 0}%" if x < 6 else "已完成" if x == 6 else
                    f"{y} MB" if x == 7 else "0 MB/秒" if x == 8 else "0 Mbps")
        self.boxes = np.asarray(boxes) * scale

    def __call__(self, image, *, use_rec):
        self.use_rec = use_rec
        return SimpleNamespace(boxes=self.boxes)

    def crop_text_regions(self, image, batch):
        return [self.labels[tuple(box[0])] for box in batch]

    def recognize_txt(self, crops):
        self.seen.extend(crops)
        return SimpleNamespace(txts=crops, scores=[.99] * len(crops))


@pytest.mark.parametrize("scale,workers", [(1., 1), (.5, 3)])
def test_dense_units_reach_last_row_without_repeating_identical_crops(scale, workers):
    grid = Grid(scale=scale)
    meters, ignored = [], []
    rows = read_page(grid, None, scale, "en", None, workers=workers, viewport=True,
                     native=grid.frame, meters=meters, covered=ignored)
    assert len(grid.boxes) > MAX_VISIBLE_LINES
    assert len(grid.seen) == 32
    assert Counter(grid.seen)["0 Mbps"] == Counter(grid.seen)["0 MB/秒"] == 1
    assert len(meters) == 28 * 6 and len(ignored) == 28 * 7
    assert len(rows) == 28 * 3
    for i in range(28):
        group = rows[3 * i:3 * (i + 1)]
        assert [r.text for r in group] == [f"{i} MB", "0 MB/秒", "0 Mbps"]
        assert [(r.box.x, r.box.y) for r in group] == [(420, 30*i), (480, 30*i), (540, 30*i)]


@pytest.mark.parametrize("every_cell", [False, True])
def test_non_language_fields_do_not_starve_cells_when_many_values_are_unique(every_cell):
    grid = Grid(unique=True)
    if every_cell:
        for i in range(28):
            grid.frame[i * 30 + 9, 18::60, 2] = i
    meters = []
    rows = read_page(grid, None, 1., "en", None, viewport=True, native=grid.frame, meters=meters)
    assert MAX_VISIBLE_LINES < len(grid.seen) <= 2 * MAX_VISIBLE_LINES
    assert len(meters) == 28 * 6
    assert len(rows) == 28 * 3
    assert [r.text for r in rows[-3:]] == ["27 MB", "0 MB/秒", "0 Mbps"]
    if every_cell:
        assert len(grid.seen) == len(grid.boxes)


def test_groups_span_only_one_frame_and_do_not_guess_from_a_similar_region():
    grid = Grid()
    assert len(_cell_groups(grid.boxes, grid.frame, 1.)) == 32
    # Shift only the colour of one internal pixel. Bounds and mask are unchanged.
    grid.frame[9, 558, 0] = 1
    assert len(_cell_groups(grid.boxes, grid.frame, 1.)) == 33
    assert _cell_groups(grid.boxes[:30], grid.frame, 1.) is None
    assert all(len(g) == 1 for g in _cell_groups(grid.boxes, np.zeros_like(grid.frame), 1.))
    # Touching the border is insufficient evidence of a full word.
    grid.frame[::30, ::60] = 255
    assert all(len(g) == 1 for g in _cell_groups(grid.boxes, grid.frame, 1.))


def test_repeated_cells_do_not_bypass_cancellation_or_mutate_progress_rows():
    grid = Grid()

    def stop(rows, done, total):
        assert done == 4 and total == 32
        rows.clear()
        return False

    result = read_page(grid, None, 1., "en", stop, viewport=True, native=grid.frame, workers=3)
    assert len(grid.seen) == 4 and result
    assert result[-1].box.y == 810
