"""Late progressive OCR on an independently updating table, using generated frames."""
import threading
import time

import cv2
import numpy as np
import pytest

from linguaglass.scroll import Viewport, displacement, thumbnail
from linguaglass.types import Box, CaptureRegion, OCRLine


NAMES = [OCRLine(f"Process {n}", Box(20, 8 + 42*n, 160, 29)) for n in range(10)]
STATUS = OCRLine("Active", Box(320, 8, 140, 29))


def table(status, background=35):
    img = np.full((430, 480), 25, np.uint8)
    img[:, 315:] = background
    for row in NAMES:
        cv2.putText(img, row.text, (row.box.x, row.box.y + 22), 0, .7, 240, 2)
    cv2.putText(img, status, (STATUS.box.x, STATUS.box.y + 22), 0, .7, 240, 2)
    return img


def test_local_change_cannot_starve_the_rest_of_a_slow_first_read():
    view = Viewport()
    view.observe(table("Active"), 480, 0, 0)
    job = view.plan(.01)
    assert view.preview(job, NAMES[:2] + [STATUS])
    for n, status in enumerate(["Idle", "Paused", "New", "Ready"], start=1):
        img = table(status, 80 if n % 2 else 35)
        view.observe(img, 480, displacement(view.image, img), .7 * n)
        assert STATUS not in view.lines
        assert view.accepts_progress(job)
        assert view.preview(job, NAMES[:2*n+2] + [STATUS])
        assert view.lines == NAMES[:2*n+2]
    assert job.generation != view.generation
    assert view.commit(job, NAMES + [STATUS])
    assert view.lines == NAMES
    # A new read still has to cover the changed cell.
    pending = view.plan(3)
    assert pending is not None and pending.top <= STATUS.box.y < pending.bottom
    ready = OCRLine("Ready", STATUS.box)
    assert view.commit(pending, NAMES + [ready])
    assert set(view.lines) == set(NAMES) | {ready}


def test_busy_column_before_first_batch_does_not_cancel_the_read():
    view = Viewport()
    view.observe(table("Active"), 480, 0, 0)
    job = view.plan(.01)
    view.observe(table("Idle", 78), 480, 0, 1)
    assert view.accepts_progress(job)
    assert view.preview(job, NAMES + [STATUS])
    assert view.lines == NAMES


@pytest.mark.parametrize("change", ["scroll", "resize", "switch"])
def test_true_navigation_still_stops_an_inflight_read(change):
    view = Viewport()
    frame = table("Active")
    view.observe(frame, 480, 0, 0)
    job = view.plan(.01)
    assert view.preview(job, NAMES[:2] + [STATUS])
    view.observe(table("Idle"), 480, 0, .1)
    if change == "scroll":
        view.observe(np.roll(frame, 15, axis=0), 480, 15, .7)
        view.observe(frame, 480, -15, .9)
    elif change == "switch":
        view.observe(255 - frame, 480, 0, .7)
    else:
        view.observe(frame[:-1], 480, 0, .7)
    assert not view.accepts_progress(job)
    assert not view.preview(job, NAMES)


def test_tiny_heatmap_label_survives_recolor_but_never_a_changed_glyph():
    width = 3072
    label = OCRLine("MB", Box(1604, 70, 42, 30))

    def image(color, word="MB"):
        pixels = np.full((256, width, 3), 26, np.uint8)
        pixels[:, 1500:1700] = color
        cv2.putText(pixels, word, (1605, 93), 0, .8, (255,)*3, 2, cv2.LINE_AA)
        return thumbnail(pixels)

    view = Viewport()
    view.observe(image(23), width, 0, 0)
    job = view.plan(0)
    view.observe(image(65), width, 0, .1)
    assert view.preview(job, [label])
    assert view.commit(job, [label])
    assert view.lines == [label]
    for n, color in enumerate((28, 57, 30, 75), start=1):
        view.observe(image(color), width, 0, .5*n)
        assert view.lines == [label]
    view.observe(image(30, "GB"), width, 0, 3.)
    assert not view.lines


def test_slow_batches_reach_all_28_rows_of_a_high_dpi_heatmap():
    width, height = 3072, 1920
    labels = []
    for n in range(28):
        y = 302 + 56*n
        labels.extend([OCRLine(f"Background {n}", Box(595, y, 235, 34)),
                       OCRLine("MB", Box(1605, y, 42, 34)),
                       OCRLine("MB/s", Box(1734, y, 65, 34)),
                       OCRLine("Mbps", Box(1885, y, 68, 34))])
    rng = np.random.default_rng(2026)

    def render():
        frame = np.full((height, width, 3), 35, np.uint8)
        for j, row in enumerate(labels):
            b = row.box
            if j % 4:
                frame[b.y-12:b.y+44, b.x-76:b.right+10] = [20, 20, rng.integers(74, 195)]
                cv2.putText(frame, str(rng.integers(20, 702)), (b.x-69, b.y+25),
                            0, .76, (255,)*3, 2, cv2.LINE_AA)
            cv2.putText(frame, row.text, (b.x, b.y+25), 0, .76, (255,)*3, 2, cv2.LINE_AA)
        return thumbnail(frame)

    view = Viewport()
    view.observe(render(), width, 0, 0)
    job = view.plan(.02)
    assert view.preview(job, labels[:8])
    for i in range(1, 25):
        frame = render()
        view.observe(frame, width, displacement(view.image, frame), .48*i)
        if i < 14:
            assert view.preview(job, labels[:8*(i+1)])
        if i == 14:
            assert view.commit(job, labels)
        assert view.lines == labels[:8*(i+1)]


def test_pipeline_finishes_first_scan_while_top_status_is_replaced(monkeypatch, qt_application):
    from linguaglass import pipeline
    from linguaglass.languages import DEFAULT_PAIR

    next_batch, finish = threading.Event(), threading.Event()
    seen, errors = [], []
    terms = {row.text: f"进程 {n}" for n, row in enumerate(NAMES)}
    terms[STATUS.text] = "运行中"

    class Reader:
        def __init__(self, **kwargs):
            pass

        def read_frame(self, image, progress, *, meters=None):
            assert progress(NAMES[:2] + [STATUS], 3, 11)
            assert next_batch.wait(5)
            assert progress(NAMES + [STATUS], 11, 11)
            # Hold the read open so the last row cannot come from a retry.
            assert finish.wait(5)
            return NAMES + [STATUS]

    class Capture:
        pixels = cv2.cvtColor(table("Active"), cv2.COLOR_GRAY2BGR)

        def grab(self, _):
            return self.pixels

        def close(self):
            pass

    def wait_for(captions):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            qt_application.processEvents()
            assert not errors
            if seen and seen[-1] == captions:
                return
            time.sleep(.005)
        pytest.fail(str(seen[-4:]))

    monkeypatch.setattr(pipeline, "OCRService", Reader)
    engine = pipeline.Pipeline(capture_factory=Capture)
    engine.error.connect(errors.append)
    engine.lines_ready.connect(lambda data: seen.append({item.text for item in data}))
    engine.set_glossary(DEFAULT_PAIR, terms)
    try:
        engine.start(CaptureRegion(0, 0, 480, 430), 33)
        wait_for({"进程 0", "进程 1", "运行中"})
        Capture.pixels = cv2.cvtColor(table("Idle"), cv2.COLOR_GRAY2BGR)
        wait_for({"进程 0", "进程 1"})
        next_batch.set()
        wait_for({terms[row.text] for row in NAMES})
        assert not engine._view.views
    finally:
        next_batch.set()
        finish.set()
        engine.shutdown()
