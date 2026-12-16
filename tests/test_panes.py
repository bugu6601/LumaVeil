"""Independent movement and stale-frame safety using only synthetic images."""
import cv2
import numpy as np
import pytest

from linguaglass.scroll import Viewport, displacement, thumbnail
from linguaglass.types import Box, OCRLine


W, H = 1536, 624
TOOLBAR = OCRLine("Project files", Box(16, 8, 236, 34))


def _draw(raw, line):
    x, y = line.box.x + 6, line.box.y + 23
    cv2.putText(raw, line.text, (x, y), 0, .75, (15, 15, 15), 2, cv2.LINE_AA)


def _frame(left=0, right=0, dx=0, width=W, channels=3, game=None):
    raw = np.full((H, width, channels), 238, np.uint8)
    if game is not None:
        raw[:, :width // 2] = np.random.default_rng(game).integers(
            0, 256, (H, width // 2, channels), np.uint8)
        raw[:58] = 238
    rows = [TOOLBAR]
    for i in range(8):
        y = 119 + 55 * i
        if game is None:
            rows.append(OCRLine(f"File {37123 + i}", Box(97, y + left, 320, 32)))
        rows.append(OCRLine(f"Mission {10173 + i}", Box(width // 2 + 90 + dx,
                                                            y + right, 314, 32)))
    for row in rows:
        _draw(raw, row)
    return raw, rows


def _start(raw, rows):
    view = Viewport()
    view.observe(thumbnail(raw), raw.shape[1], 0, 0)
    view.commit(view.plan(0), rows)
    return view


@pytest.mark.parametrize("global_shift", [True, False])
def test_two_panes_can_move_in_opposite_directions_without_rereading(global_shift):
    prev, rows = _frame()
    view = _start(prev, rows)
    for i, (left, right) in enumerate([(-2, 4), (-22, 14), (-41, 26), (-9, 26), (0, 0)], 1):
        frame, expected = _frame(left, right)
        image = thumbnail(frame)
        dy = displacement(view.image, image) if global_shift else 0
        assert view.observe(image, W, dy, .02 * i, frames=(prev, frame))
        assert set(view.lines) == set(expected)
        assert view.plan(.02 * i) is None
        prev = frame


@pytest.mark.parametrize("width, channels", [(1536, 3), (1919, 4), (1440, 4)])
def test_horizontal_native_pixels_do_not_round_to_thumbnail_columns(width, channels):
    prev, rows = _frame(width=width, channels=channels)
    view = _start(prev, rows)
    for i, dx in enumerate([1, 4, 19, -37, -20, 0], 1):
        frame, expected = _frame(dx=dx, width=width, channels=channels)
        image = thumbnail(frame)
        dy = displacement(view.image, image)
        assert view.observe(image, width, dy, .016 * i, frames=(prev, frame))
        assert set(view.lines) == set(expected)
        assert view.plan(.016 * i) is None
        prev = frame


def test_horizontal_scroller_beside_vertical_list_has_its_own_offset():
    prev, rows = _frame()
    view = _start(prev, rows)
    for i, (dy, dx) in enumerate([(-5, -7), (-10, 7), (-33, 11), (-29, 11), (0, 0)], 1):
        frame, expected = _frame(left=dy, dx=dx)
        image = thumbnail(frame)
        view.observe(image, W, displacement(view.image, image), .02 * i, frames=(prev, frame))
        assert set(view.lines) == set(expected)
        prev = frame


def test_moving_game_world_does_not_steer_menu_or_toolbar():
    prev, rows = _frame(game=1)
    view = _start(prev, rows)
    for i in range(1, 12):
        frame, expected = _frame(right=-i * 4, game=i + 1)
        image = thumbnail(frame)
        dy = displacement(view.image, image)
        view.observe(image, W, dy, .02 * i, frames=(prev, frame))
        assert set(view.lines) == set(expected)
        prev = frame


@pytest.mark.parametrize("pair", [None, (None, None), (np.empty((5, 5)), None)])
def test_unmatched_edit_drops_only_that_row_and_requests_a_local_read(pair):
    raw, rows = _frame()
    view = _start(raw, rows)
    old = rows[7]
    b = old.box
    raw[b.y:b.bottom, b.x:b.right] = 238
    new = OCRLine("File 42159", b)
    _draw(raw, new)
    assert view.observe(thumbnail(raw), W, 0, .04, frames=pair)
    assert set(view.lines) == set(rows) - {old}
    assert view.recovery_pending
    scan = view.plan(.04)
    assert scan.partial and 0 < scan.top < b.y < b.bottom < scan.bottom < H
    assert not view.recovery_pending
    assert view.commit(scan, [OCRLine(new.text, Box(b.x, b.y - scan.top, b.w, b.h))])
    assert set(view.lines) == set(rows) - {old} | {new}


def test_pending_scan_cannot_restore_an_old_coordinate_without_generation_change():
    raw, rows = _frame()
    view = Viewport()
    view.observe(thumbnail(raw), W, 0, 0)
    pending = view.plan(0)
    latest, shifted = _frame(right=-13)
    missing = shifted[2]
    b = missing.box
    latest[b.y:b.bottom, b.x:b.right] = 238
    view.observe(thumbnail(latest), W, 0, .02)
    assert pending.generation == view.generation
    assert view.preview(pending, rows)
    assert set(view.lines) == {row for row in rows if row.box.x < W // 2}
    view.commit(pending, rows)
    assert set(view.lines) == set(shifted) - {missing}
    assert view.plan(.1) is None
    assert view.plan(.3) is not None


def test_no_match_for_duplicated_relocated_word():
    raw = np.full((H, W, 3), 238, np.uint8)
    original = OCRLine("Open", Box(64, 180, 160, 30))
    _draw(raw, original)
    view = _start(raw, [original])
    current = np.full_like(raw, 238)
    for y in (124, 236):
        _draw(current, OCRLine("Open", Box(64, y, 160, 30)))
    assert view.observe(thumbnail(current), W, 0, .05, frames=(raw, current))
    assert not view.lines
    assert view.recovery_pending


@pytest.mark.parametrize("bright", [True, False])
def test_caption_on_animated_game_background_uses_fixed_strokes_only(bright):
    caption = OCRLine("Open the door 54.", Box(58, 211, 270, 38))

    def render(seed, text=caption.text):
        sample = np.random.default_rng(seed).integers(25, 136, (304, 443), np.uint8)
        cv2.putText(sample, text, (62, 237), 0, .84, 255, 2)
        return sample if bright else 255 - sample

    view = Viewport()
    view.observe(render(1), 443, 0, 0)
    first = view.plan(0)
    view.observe(render(2), 443, 0, .02)
    assert view.commit(first, [caption])
    for i in range(3, 22):
        view.observe(render(i), 443, 0, .02 * i)
        assert view.lines == [caption]
    view.observe(render(22, "Open the door 56."), 443, 0, .44)
    assert not view.lines
    assert not view.commit(first, [caption])


def test_single_changed_pixel_does_not_authorize_reuse():
    raw, rows = _frame()
    view = _start(raw, rows)
    image = thumbnail(raw)
    box = rows[3].box
    image[box.y + 10, int(box.x * view.scale) + 9] ^= 255
    assert view.observe(image, W, 0, .01)
    assert set(view.lines) == set(rows) - {rows[3]}


def test_edit_after_pan_settles_requests_immediate_local_repair():
    raw, rows = _frame()
    view = _start(raw, rows)
    changed, rows = _frame(left=-3, right=19)
    view.observe(thumbnail(changed), W, 0, .02, frames=(raw, changed))
    scan = view.plan(.25)
    if scan is not None:
        assert view.commit(scan, rows if not scan.partial else [])
    target = rows[3]
    b = target.box
    changed[b.y:b.bottom, b.x:b.right] = 238
    assert view.observe(thumbnail(changed), W, 0, .4)
    assert target not in view.lines and view.recovery_pending
    job = view.plan(.4)
    assert job.partial and 0 < job.top < b.y and b.bottom < job.bottom < H
