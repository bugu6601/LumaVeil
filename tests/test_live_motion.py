"""Late recognition during continuous motion, without a desktop capture."""
import threading
import time

import cv2
import numpy as np
import pytest

from linguaglass.pipeline import Pipeline
from linguaglass.scroll import Viewport, displacement, thumbnail
from linguaglass.types import Box, CaptureRegion, OCRLine


H, W = 270, 600
PINNED = OCRLine("Open the door.", Box(50, 195, 210, 55))
MOVING = OCRLine("Chapter 1", Box(70, 90, 180, 40))
WORLD = np.random.default_rng(44).integers(0, 255, (H * 2, W, 3), np.uint8)


def paint(frame, row):
    box = row.box
    frame[box.y:box.bottom, box.x:box.right] = 0
    cv2.putText(frame, row.text, (box.x + 10, box.bottom - 10),
                cv2.FONT_HERSHEY_SIMPLEX, .68, (255, 255, 255), 2)


def image(offset=0, pinned=True):
    world = WORLD.copy()
    paint(world, MOVING)
    frame = world[offset:offset + H].copy()
    if pinned:
        paint(frame, PINNED)
    return frame


def initial():
    view = Viewport()
    view.observe(thumbnail(image()), W, 0, 0)
    return view, view.plan(0)


def test_slow_full_scan_follows_current_coordinates_until_settled():
    view, scan = initial()
    view.observe(thumbnail(image(24)), W, -24, .033)
    assert view.commit(scan, [PINNED, MOVING])
    assert view.lines[0].box.y == MOVING.box.y - 24
    assert view.lines[1] == PINNED
    for frame in range(1, 40):
        offset = frame + 24
        view.observe(thumbnail(image(offset)), W, -1, .033 * (frame + 1))
        assert view.lines[0].box.y == MOVING.box.y - offset
        assert view.lines[1] == PINNED
        assert view.plan(.033 * (frame + 1)) is None
    # Provisional lines did not mark the rest of the page as seen.
    settled = view.plan(2)
    assert settled and not settled.partial
    assert view.commit(settled, [PINNED])
    view.observe(thumbnail(image(64)), W, -1, 2.1)
    assert view.lines == [PINNED]


def test_scene_cut_can_only_restore_identical_fixed_subtitles():
    view, scan = initial()
    view.observe(thumbnail(image(10)), W, -10, .1)
    # The new scene contains the same body text at a different position.
    # No displacement estimate connects the two scenes.
    view.observe(thumbnail(image(20)), W, 0, .6)
    assert view.commit(scan, [PINNED, MOVING])
    assert view.lines == [PINNED]
    assert not view.page


def test_new_text_and_blank_patches_do_not_revive_an_old_translation():
    view, scan = initial()
    current = thumbnail(image(15))
    current[230, 100] ^= 255
    view.observe(current, W, -15, .03)
    assert not view.commit(scan, [PINNED])
    assert not view.lines
    blank = Viewport()
    blank.observe(np.zeros((H, W), np.uint8), W, 0, 0)
    old = blank.plan(0)
    blank.observe(np.zeros((H, W), np.uint8), W, -5, .1)
    assert not blank.commit(old, [MOVING])


def test_empty_moving_view_probes_at_bounded_intervals_and_recovers():
    view, scan = initial()
    view.observe(thumbnail(image(1)), W, -1, .01)
    assert not view.commit(scan, [])
    attempts = []
    for n in range(2, 180):
        now = n / 100
        view.observe(thumbnail(image(n)), W, -1, now)
        probe = view.plan(now)
        if probe:
            attempts.append(now)
            assert not probe.partial
            if len(attempts) == 1:
                assert view.commit(probe, [])
            else:
                view.observe(thumbnail(image(n + 1)), W, -1, now + .005)
                assert view.commit(probe, [PINNED])
                break
    assert len(attempts) == 2
    assert attempts[0] >= view.MOTION_RETRY and attempts[1] - attempts[0] >= view.MOTION_RETRY
    assert view.lines == [PINNED]


def test_pipeline_translates_fixed_subtitle_before_pan_stops(qt_application):
    started, release = threading.Event(), threading.Event()
    calls, results, errors = [], [], []
    frames = [image(i) for i in range(10)]
    assert displacement(thumbnail(frames[0]), thumbnail(frames[1])) == -1

    class Capture:
        def __init__(self):
            self.index = 0

        def grab(self, region):
            frame = frames[self.index]
            self.index = (self.index + 1) % len(frames)
            return frame

        def close(self):
            pass

    def recognize(frame):
        started.set()
        assert release.wait(5)
        return [PINNED]

    class Translator:
        def translate(self, texts):
            calls.extend(texts)
            return ["开门。"] * len(texts)

    def wait(predicate):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            qt_application.processEvents()
            assert not errors
            if predicate():
                return
            time.sleep(.005)
        pytest.fail("Timed out waiting for a live translation during camera motion")

    pipe = Pipeline(ocr_factory=lambda: recognize, translator_factory=Translator, capture_factory=Capture)
    pipe.lines_ready.connect(results.append)
    pipe.error.connect(errors.append)
    try:
        pipe.start(CaptureRegion(0, 0, W, H), 33, threads=4)
        wait(lambda: started.is_set() and pipe._view.generation >= 4)
        release.set()
        wait(lambda: results[-1] and results[-1][0].text == "开门。")
        assert pipe._view.moving and results[-1][0].box == PINNED.box
        assert calls == [PINNED.text]
    finally:
        release.set()
        pipe.shutdown()
