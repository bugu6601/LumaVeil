"""Use generated grayscale thumbnails only. No screen access or models."""
import numpy as np
import pytest

from linguaglass.types import Box, OCRLine
from linguaglass.visual_cache import VisualCache


LABEL = OCRLine("Memory", Box(12, 20, 140, 24))
VALUE = OCRLine("18.0 GB", Box(180, 20, 132, 24))
RATE = OCRLine("3.50 GHz", Box(182, 75, 134, 26))
ROWS = [LABEL, VALUE, RATE]


def scene():
    return np.random.default_rng(70).integers(0, 256, (360, 480), np.uint8)


def test_exact_reuse_is_immutable_and_checks_unsampled_pixels():
    cache = VisualCache()
    pixels = scene()
    original = pixels.copy()
    rows = list(ROWS)
    assert cache.lookup(pixels) is None
    cache.remember(pixels, rows, [VALUE], .5, 0)
    pixels[23, 104] ^= 1
    rows.clear()
    assert cache.lookup(pixels) is None
    assert cache.lookup(original) == tuple(ROWS)
    assert cache.lookup(original.reshape(480, 360)) is None
    assert cache.lookup(original.astype(float)) is None
    assert cache.lookup(original[:, ::-1]) is None
    assert cache.lookup(np.asfortranarray(original)) == tuple(ROWS)


def test_cache_retains_four_recent_distinct_full_recognitions():
    cache = VisualCache()
    images = [np.full((50, 90), i, np.uint8) for i in range(5)]
    for i, image in enumerate(images[:4]):
        cache.remember(image, [LABEL], [], 1, i)
    cache.remember(images[0].copy(), [RATE], [], 1, 4)
    cache.remember(images[-1], [VALUE], [], 1, 5)
    assert cache.lookup(images[0]) == (RATE,)
    assert cache.lookup(images[1]) is None
    assert cache.lookup(images[2]) == cache.lookup(images[3]) == (LABEL,)
    assert cache.lookup(images[4]) == (VALUE,)
    cache.remember(images[4], [], [], 1, 6)
    assert cache.lookup(images[4]) is None
    cache.remember(images[4], [LABEL], [], .5, 7)
    assert cache.lookup(images[0]) is None
    cache.remember(scene(), ROWS, [], .5, 8)
    assert cache.lookup(images[4]) is None


def test_counter_check_never_slides_or_uses_a_different_cached_scene():
    cache = VisualCache()
    image = scene()
    updated = image.copy()
    updated[22:31, 96:104] ^= 255
    updated[80:88, 98:141] ^= 192
    assert not cache.only_counters(updated, 10)
    cache.remember(updated, ROWS, [], .5, 9)
    cache.remember(image, ROWS, [VALUE, RATE], .5, 10)
    assert cache.lookup(updated) == tuple(ROWS)
    assert not cache.only_counters(image, 10.01)
    assert not cache.only_counters(updated, 9.99)
    for offset in [0, .07, .19, .34, .449]:
        assert cache.only_counters(updated, 10 + offset)
    assert not cache.only_counters(updated, 10.45)
    assert not cache.only_counters(updated, 10.9)
    cache.remember(image, ROWS, [], .5, 11)
    assert not cache.only_counters(updated, 11.1)


@pytest.mark.parametrize("y,x", [
    (23, 70), (80, 110), (0, 0), (359, 479),
    (19, 100), (44, 100), (22, 89), (22, 156),
])
def test_unrelated_changes_of_even_one_level_force_ocr(y, x):
    image = scene()
    cache = VisualCache()
    cache.remember(image, ROWS, [VALUE], .5, 0)
    image[22, 101] ^= 255
    assert cache.only_counters(image, .01)
    image[y, x] ^= 1
    assert not cache.only_counters(image, .01)
    assert not cache.only_counters(image.reshape(480, 360), .01)
    assert not cache.only_counters(image.astype(np.float32), .01)


def test_mask_priority_and_fractional_field_edges():
    cache = VisualCache()
    pixels = scene()
    amount = OCRLine("2.0 MB", Box(200.5, 40.1, 160, 19.5))
    overlap = OCRLine("Save", Box(110, 50, 126.3, 30))
    cache.remember(pixels, [overlap, amount], [amount], .5, 0)
    for y, x, expected in [(41, 101, True), (40, 101, False), (41, 100, False),
                           (50, 118, False), (50, 119, True), (59, 119, False)]:
        changed = pixels.copy()
        changed[y, x] ^= 12
        assert cache.only_counters(changed, .1) is expected


def test_reject_unverified_or_excessive_masks_and_empty_scan():
    cache = VisualCache()
    original = scene()
    edited = original.copy()
    edited[21, 100] ^= 1
    huge = OCRLine("100%", Box(0, 0, 960, 95))
    many = [OCRLine(str(i), Box(0, i * 15, 960, 15)) for i in range(9)]
    for rows, protected in [([LABEL], [VALUE]), ([huge], [huge]), (many, many)]:
        cache.remember(original, rows, protected, .5, 1)
        assert not cache.only_counters(edited, 1.1)
    cache.remember(original, ROWS, [VALUE], .5, 1)
    assert cache.only_counters(edited, 1.1)
    cache.remember(edited, [], [], .5, 1.2)
    assert not cache.only_counters(edited, 1.3)
    assert cache.lookup(edited) is None
