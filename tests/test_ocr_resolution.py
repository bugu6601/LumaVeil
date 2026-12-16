"""High-DPI OCR regressions using generated text only."""
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pytest

from linguaglass.ocr import OCRService, _MAX_EXTRA_LINES, _small_text_boxes
from linguaglass.types import Box, OCRLine


def frame(width, height, rows, *, dark=False):
    canvas = Image.new("RGB", (width, height), (13, 34, 64) if dark else "white")
    draw = ImageDraw.Draw(canvas)
    for x, y, size, text in rows:
        try:
            font = ImageFont.truetype("arial.ttf", size)
        except OSError:
            pytest.skip("Arial is not installed")
        draw.text((x, y), text, anchor="lm", font=font, fill="white" if dark else "black")
    return np.asarray(canvas)[:, :, ::-1].copy()


@pytest.fixture(scope="module")
def cpu():
    return OCRService(device="cpu")


@pytest.mark.parametrize("width,height,size,incremental", [
    (3072, 1920, 36, False), (3840, 2160, 24, True),
])
def test_cpu_reads_isolated_full_screen_subtitle_at_original_position(
        cpu, width, height, size, incremental):
    phrase = "Open the door to continue."
    y = height // 2
    pixels = frame(width, height, [(42, y, size, phrase)], dark=True)
    lines = cpu.read_frame(pixels, lambda *_: True) if incremental else cpu(pixels)
    assert [line.text for line in lines] == [phrase]
    box = lines[0].box
    assert abs(box.x - 42) < size and box.y < y < box.bottom
    assert size / 2 < box.h < size * 2


def test_heading_does_not_hide_unrecognized_web_body_or_duplicate_existing_rows(cpu):
    pixels = frame(3072, 1920, [
        (140, 90, 64, "Visit the city"),
        (140, 188, 36, "Open the door to continue."),
        (140, 260, 28, "Follow the river to the bridge."),
        (140, 322, 24, "Welcome to the silent forest."),
    ])
    original = [OCRLine("Visit the city", Box(130, 43, 510, 100), .99),
                OCRLine("Open the door to continue.", Box(125, 162, 470, 58), .99)]
    combined = cpu._supplement(pixels, original)
    assert len(original) == 2
    assert [line.text for line in combined] == [
        "Visit the city", "Open the door to continue.",
        "Follow the river to the bridge.", "Welcome to the silent forest.",
    ]
    assert _small_text_boxes(pixels, combined) == []


def test_small_text_work_is_bounded_and_skips_small_crops_and_blank_frames():
    pixels = frame(3072, 1920, [
        (90, y, 24, "Please return to the village.") for y in range(50, 1850, 40)])
    assert len(_small_text_boxes(pixels, [])) == _MAX_EXTRA_LINES
    existing = [OCRLine("Menu", Box(1700, y * 40, 100, 24), .9) for y in range(39)]
    assert len(_small_text_boxes(pixels, existing)) == 1
    assert not _small_text_boxes(pixels[:240, :900], [])
    assert not _small_text_boxes(np.zeros_like(pixels), [])


def test_proposals_require_correct_script_and_high_confidence():
    image = frame(1920, 1080, [(90, y, 24, "Open the door.") for y in (100, 200, 300)])
    service = OCRService.__new__(OCRService)
    service.source = "en"
    service._read_crops = Mock(return_value=SimpleNamespace(
        txts=("Wrong", "打开", "Open the door."), scores=(.72, .97, .99)))
    lines = service._supplement(image, [])
    assert [line.text for line in lines] == ["Open the door."]
    assert lines[0].box.y < 300 < lines[0].box.bottom
    service._read_crops.assert_called_once()


def test_crop_failure_keeps_cpu_results_and_allows_pipeline_gpu_fallback():
    image = frame(1920, 1080, [(42, 240, 24, "Good morning.")])
    lines = [OCRLine("Menu", Box(42, 20, 135, 42), .97)]
    service = OCRService.__new__(OCRService)
    service._read_crops = Mock(side_effect=RuntimeError("backend failed"))
    service.device = "dml"
    with pytest.raises(RuntimeError, match="backend failed"):
        service._supplement(image, lines)
    service.device = "cpu"
    assert service._supplement(image, lines) == lines
    assert service._read_crops is None
