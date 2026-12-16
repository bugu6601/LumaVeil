"""Dense pages keep footer coverage and use bounded independent line crops."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from linguaglass.ocr import OCRService, _small_text_boxes
from linguaglass.ocr_decode import MAX_VISIBLE_LINES, decode_ocr_result, limit_rows, spread_indices
from linguaglass.page_ocr import cpu_workers, read_blocks
from linguaglass.types import Box, OCRLine


def row(i):
    return OCRLine(f"Line {i}", Box(0, i * 20, 120, 18), .98)


@pytest.mark.parametrize("count", [0, 1, 41, 87, 192, 193, 1400])
def test_viewport_budget_always_includes_the_final_row(count):
    indices = spread_indices(count, MAX_VISIBLE_LINES)
    assert indices == sorted(set(indices))
    assert len(indices) == min(count, MAX_VISIBLE_LINES)
    if count:
        assert (indices[0], indices[-1]) == (0, count - 1)
    rows = [row(i) for i in range(count)]
    assert limit_rows(rows) == [rows[i] for i in indices]
    decoded = decode_ocr_result(SimpleNamespace(
        boxes=[[[0, i * 20], [120, i * 20], [120, i * 20 + 18], [0, i * 20 + 18]]
               for i in reversed(range(count))],
        txts=[line.text for line in reversed(rows)], scores=[.98] * count))
    assert decoded == limit_rows(rows)


def test_limit_with_one_slot_prefers_footer():
    assert spread_indices(500, 0) == []
    assert spread_indices(500, 1) == [499]
    assert spread_indices(499, 3) == [0, 249, 498]


@pytest.mark.parametrize("available,workers", [(1, 1), (4, 1), (8, 2), (12, 3), (64, 3)])
def test_worker_budget(available, workers):
    assert cpu_workers(available) == workers


def test_first_batch_reaches_footer_then_cpu_shares_three_workers():
    first_thread = threading.get_ident()
    barrier = threading.Barrier(3, timeout=5)
    threads = set()
    updates = []

    def recognize(indices):
        if len(indices) == 6:
            threads.add(threading.get_ident())
            barrier.wait()
        return [row(i) for i in indices]

    def progress(rows, done, total):
        assert threading.get_ident() == first_thread
        updates.append(([line.text for line in rows], done, total))

    result = read_blocks(list(range(22)), recognize, progress, workers=32)
    assert len(threads) == 3 and first_thread not in threads
    assert result == [row(i) for i in range(22)]
    assert updates == [(["Line 0", "Line 1", "Line 20", "Line 21"], 4, 22)]


def test_cancellation_stops_before_next_wave():
    groups = []

    def recognize(indices):
        groups.append(indices)
        return [row(i) for i in indices]

    read_blocks(range(80), recognize, lambda *_: False, workers=3)
    assert groups == [[0, 1, 78, 79]]


def test_unavailable_concurrency_recovers_by_reprocessing_the_wave_serially():
    first_thread = threading.get_ident()

    def recognize(indices):
        if threading.get_ident() != first_thread:
            raise RuntimeError("provider does not allow concurrent runs")
        return [row(i) for i in indices]

    result = read_blocks(range(88), recognize, None, workers=3)
    assert result == [row(i) for i in range(88)]


def test_cpu_and_gpu_viewport_calls_use_full_budget_and_preserve_coordinates():
    class Reader:
        use_rec = True
        text_score = .6

        def __call__(self, image, *, use_rec):
            return SimpleNamespace(boxes=np.array([[[0, y], [120, y], [120, y + 18], [0, y + 18]]
                                                   for y in range(0, 1000, 20)]))

        def crop_text_regions(self, image, batch):
            return [b[0, 1] // 20 for b in batch]

        def recognize_txt(self, values):
            return SimpleNamespace(txts=[f"Line {i}" for i in values], scores=[.98] * len(values))

    service = OCRService.__new__(OCRService)
    service.engine = Reader()
    service.source, service.max_side = "en", 1280
    service._read_crops = service.engine.recognize_txt
    for service.workers in (1, 3):
        frame = np.zeros((1000, 500, 3), np.uint8)
        assert service(frame) == [row(i) for i in range(50)]
        assert service.read_frame(frame, lambda *_: True) == service(frame)


def test_native_text_supplement_reaches_final_row_and_refines_oversized_box():
    try:
        font = ImageFont.truetype("arial.ttf", 22)
    except OSError:
        pytest.skip("Requires Arial for generated sample")
    page = Image.new("RGB", (2200, 1800), "white")
    pen = ImageDraw.Draw(page)
    for i in range(50):
        pen.text((48, 4 + i * 36), "Read the final page.", font=font, fill="black")
    pixels = np.asarray(page)
    boxes = _small_text_boxes(pixels, [], budget=MAX_VISIBLE_LINES)
    assert len(boxes) == 50 and boxes[-1].bottom > 1750
    b = boxes[-1]
    oversized = OCRLine("Read the final", Box(b.x, b.y - b.h / 2, b.w, b.h * 2), .9)
    service = OCRService.__new__(OCRService)
    service.source, service.device, service.workers = "en", "cpu", 2
    service._read_crops = Mock(side_effect=lambda crops: SimpleNamespace(
        txts=["Read the final page."] * len(crops), scores=[.98] * len(crops)))
    result = service._supplement(pixels, [oversized])
    assert len(result) == 50 and result[-1].box == b
    assert oversized not in result
