"""Synthetic grayscale pages exercise viewport coverage without any OCR models."""
import numpy as np
import pytest

from linguaglass.ocr_decode import MAX_VISIBLE_LINES
from linguaglass.scroll import Scan, Viewport
from linguaglass.types import Box, OCRLine


WIDTH = 160
STEP = 20


def page(count):
    # Distinctive ink on each line separates moving rows from fixed landmarks.
    rng = np.random.default_rng(18)
    pixels = np.full(((count + 1) * STEP, WIDTH), 235, np.uint8)
    rows = []
    for i in range(count + 1):
        y = i * STEP + 2
        pixels[y + 2:y + 14, 20:116] = rng.integers(0, 130, (12, 96), np.uint8)
        rows.append(OCRLine(f"Line {i}", Box(16, y, 104, 16)))
    return pixels, rows


@pytest.mark.parametrize("count", [41, 86, 192, 193, 271])
def test_dense_page_preview_commit_and_round_trip_include_the_footer(count):
    pixels, rows = page(count)
    view = Viewport()
    old, shifted = pixels[:-STEP], pixels[STEP:]
    view.observe(old, WIDTH, 0, 0)
    job = view.plan(0)
    assert view.preview(job, rows[:-1])
    initial = list(view.lines)
    assert len(initial) == min(count, MAX_VISIBLE_LINES)
    assert initial[0] == rows[0] and initial[-1] == rows[count - 1]
    assert all(a.box.y < b.box.y for a, b in zip(initial, initial[1:]))
    if count <= MAX_VISIBLE_LINES:
        assert initial == rows[:-1]
    assert view.commit(job, list(reversed(rows[:-1])))
    assert view.lines == initial

    view.observe(shifted, WIDTH, -STEP, 1)
    assert view.lines[-1].text == initial[-1].text
    assert view.lines[-1].box.y == initial[-1].box.y - STEP
    strip = view.plan(1.25)
    assert strip.partial and strip.top > 0 and strip.bottom == len(old)
    # OCR for the new strip includes a repeated line in the context margin.
    overlap = view.lines[-1]
    assert overlap.box.y > strip.top + 1
    tail = OCRLine(rows[-1].text, initial[-1].box)
    local = [OCRLine(line.text, Box(16, line.box.y - strip.top, 104, 16))
             for line in (overlap, tail)]
    assert view.commit(strip, local)
    assert view.lines[-1] == tail
    assert len(view.lines) == len(initial)
    assert len({line.box for line in view.lines}) == len(view.lines)

    view.observe(old, WIDTH, STEP, 2)
    assert view.plan(2.3) is None  # Reuse the first view, including its footer.
    assert view.lines == initial
    view.observe(shifted, WIDTH, -STEP, 3)
    assert view.plan(3.3) is None
    assert view.lines[-1] == tail


def test_changed_footer_pixels_are_not_restored_from_a_cached_view():
    pixels, rows = page(72)
    view = Viewport()
    view.observe(pixels[:-STEP], WIDTH, 0, 0)
    assert view.commit(view.plan(0), rows[:-1])
    view.observe(pixels[STEP:], WIDTH, -STEP, 1)
    changed = pixels[:-STEP].copy()
    changed[-14:-6, 60:75] = 250
    view.observe(changed, WIDTH, STEP, 1.1)
    assert rows[-2].text not in {line.text for line in view.lines}
    assert rows[-3] in view.lines
    strip = view.plan(1.4)
    assert strip is not None and strip.partial and strip.bottom == len(changed)


@pytest.mark.parametrize("count", [56, 259])
def test_late_scan_recovers_dense_verified_rows_across_scroll(count):
    pixels, rows = page(count)
    view = Viewport()
    view.observe(pixels[:-STEP], WIDTH, 0, 0)
    late = view.plan(0)
    view.observe(pixels[STEP:], WIDTH, -STEP, .04)
    assert view.commit(late, rows[:-1])
    assert len(view.lines) == min(count - 1, MAX_VISIBLE_LINES)
    assert view.lines[0].text == "Line 1"
    assert view.lines[-1].text == rows[count - 1].text
    assert view.lines[-1].box.y == rows[count - 1].box.y - STEP
    # A late scan still cannot claim to have read newly exposed pixels.
    assert not view.views and view.plan(.3) is not None


@pytest.mark.parametrize("top,bottom", [(0, 100), (100, 200)])
@pytest.mark.parametrize("ink_cut", [False, True])
def test_partial_scan_rejects_internal_edges_and_checks_physical_margin(top, bottom, ink_cut):
    view = Viewport()
    image = np.full((200, WIDTH), 237, np.uint8)
    # Simulate a 2:1 horizontal thumbnail. Both patches have vertical margins
    # unless the outermost physical row actually cuts through the glyphs.
    for y in (top, bottom - 18):
        image[y + 2:y + 16, 72:99] = 25
    if ink_cut:
        image[0 if top == 0 else -1, 72:99] = 25
    view.observe(image, WIDTH * 2, 0, 0)
    scan = Scan(view.generation, image, top, bottom, True)
    local = [OCRLine("Top", Box(134, 0, 78, 18)),
             OCRLine("Bottom", Box(134, bottom - top - 18, 78, 18))]
    assert view.commit(scan, local)
    expected = [] if ink_cut else [local[0] if top == 0 else OCRLine(
        "Bottom", Box(134, len(image) - 18, 78, 18))]
    assert view.lines == expected
    internal = (bottom - 18, bottom) if top == 0 else (top, top + 18)
    assert internal in view.views[-1].clipped
    assert len(view.views[-1].clipped) == (2 if ink_cut else 1)
