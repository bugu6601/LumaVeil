"""Motion timing and bounded GUI updates, using only synthetic captures."""
from threading import Event
import time

from mss.screenshot import ScreenShot
import numpy as np
import pytest
from PySide6.QtCore import QThread

from linguaglass.cadence import ActivityPulse, DetectionCadence
from linguaglass.pipeline import Pipeline, _bgr, _snapshot
from linguaglass.types import Box, CaptureRegion, OCRLine


def test_motion_cost_is_independent_of_inference_and_idle():
    timer = DetectionCadence(refresh_hz=60)
    for _ in range(6):
        timer.record_capture(4)
        timer.record_ocr(800)
        timer.record_translation(1800)
    timer.record_change(True, 0)
    timer.record_change(False, 3)
    assert timer.capture_period >= .18
    assert timer.motion_period == pytest.approx(1 / 60)
    timer.set_refresh_hz(30)
    assert timer.motion_period == pytest.approx(1 / 30)
    timer.set_refresh_hz(144)
    assert timer.motion_period == pytest.approx(1 / 90)
    for _ in range(4):
        timer.record_capture(26)
    assert timer.motion_period == pytest.approx(.039)


def test_motion_preserves_manual_interval_and_avoids_fast_poll_on_slow_devices():
    manual = DetectionCadence(500)
    for _ in range(3):
        manual.record_capture(35)
    assert manual.interval_ms == 500
    assert manual.motion_period == pytest.approx(.0525)
    assert manual.capture_period == .125
    assert DetectionCadence(10).motion_period == .01


def test_input_timestamp_is_a_bounded_hint_only():
    # Unavailable, unchanged, clock wrap-around, burst and unrelated input.
    ticks = iter([None, 4294967295, 4294967295, 0, 15, 25, 25, 40])
    pulse = ActivityPulse(lambda: next(ticks))
    assert not any(pulse.changed(t) for t in [1, 1.01, 1.02])
    assert pulse.changed(1.03)
    assert not pulse.changed(1.04) and not pulse.changed(1.12)
    assert pulse.until < 1.12
    assert not pulse.changed(1.3)
    assert pulse.changed(1.31)


def test_snapshot_lifetime_and_channel_order():
    image = np.random.default_rng(1).integers(0, 256, (30, 140, 4), np.uint8)
    raw = ScreenShot.from_size(bytearray(image.tobytes()), 140, 30)
    snapshot = _snapshot(raw)
    assert np.shares_memory(snapshot, np.asarray(raw))
    del raw
    assert np.array_equal(_bgr(snapshot[9:15]), image[9:15, :, :3])
    for channels in (3, 4):
        mutable = image[:, :, :channels].copy()
        private = _snapshot(mutable)
        mutable.fill(0)
        assert np.array_equal(private, image[:, :, :3])
        assert private.flags.c_contiguous


def test_movement_reaches_gui_without_timer_and_only_latest_frame_survives(qt_application):
    # Explicitly stall Qt while the capture worker sees several positions.
    # The application must neither queue frames nor invoke GUI callbacks here.
    h, w = 270, 360
    world = np.full((h + 60, w, 4), 241, np.uint8)
    world[145:170, 24:264, :3] = np.random.default_rng(3).integers(0, 150, (25, 240, 3), np.uint8)
    reading, calls, notices, positions, frames, errors = [], [], [], [], [], []
    ready = Event()

    class FakeCapture:
        offset = 0

        def grab(self, _):
            image = world[self.offset:self.offset + h].copy()
            image[0, 0, 0] = self.offset
            return ScreenShot.from_size(bytearray(image.tobytes()), w, h)

        def close(self):
            pass

    def ocr(image):
        reading.append(image.shape)
        return [OCRLine("River", Box(22, 143, 245, 29))]

    class Translator:
        def translate(self, texts):
            calls.extend(texts)
            return ["河流"]

    def receive(lines):
        if lines and lines[0].text:
            positions.append((lines[0].box.y, frames[-1], QThread.currentThread()))
            ready.set()

    def wait(predicate, pump=False):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            if pump:
                qt_application.processEvents()
            assert not errors
            if predicate():
                return
            time.sleep(.002)
        pytest.fail(f"Timeout: {positions!r}, {errors!r}")

    source = FakeCapture()
    pipe = Pipeline(capture_factory=lambda: source, ocr_factory=lambda: ocr, translator_factory=Translator)
    pipe.frame_ready.connect(lambda f: frames.append(int(f[0, 0, 0])))
    pipe._motion_ready.connect(lambda: notices.append(True))
    pipe.lines_ready.connect(receive)
    pipe.error.connect(errors.append)
    try:
        pipe.start(CaptureRegion(0, 0, w, h), interval_ms=500)
        wait(ready.is_set, True)
        pipe._timer.stop()
        for offset in (1, 11, 28, 16):
            source.offset = offset
            wait(lambda: pipe._view.offset == -offset)
        assert len(positions) == 1 and pipe._wake_pending
        wait(lambda: len(positions) == 2 and notices, True)
        assert positions[-1] == (127, 16, qt_application.thread())
        assert len(notices) == 1 and not pipe._wake_pending
        assert calls == ["River"] and reading == [(h, w, 3)]
        source.offset = 10
        wait(lambda: pipe._wake_pending)
        pipe.stop()
        qt_application.processEvents()
        assert len(positions) == 2
        assert not pipe._mailbox and not pipe._wake_pending
    finally:
        pipe.shutdown()
