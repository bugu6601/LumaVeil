"""Exercise temporary GDI failures with generated frames only."""
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from mss.exception import ScreenShotError

from linguaglass import pipeline
from linguaglass.types import Box, CaptureRegion, OCRLine


REGION = CaptureRegion(-120, 5, 100, 60)
OTHER = CaptureRegion(40, 20, 100, 60)


def wait(app, condition, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return
        time.sleep(.005)
    pytest.fail("Timed out waiting for simulated capture")


def frame(value):
    return np.full((60, 100, 4), value, dtype=np.uint8)


class Capture:
    def __init__(self, grab):
        self.grab = grab
        self.closed = False

    def close(self):
        self.closed = True


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setattr(pipeline, "_CAPTURE_RETRY_DELAYS", (.02, .04))
    pipes = []

    def create(factory, *, translator=None):
        def recognize(image):
            value = int(image[0, 0, 0])
            # A bare frame number is intentionally exempt from translation.
            return [OCRLine(f"Page {value}", Box(5, 5, 40, 20))] if value else []

        def translate(rows):
            return [r.replace("Page ", "译") for r in rows]

        p = pipeline.Pipeline(ocr_factory=lambda: recognize,
                              translator_factory=lambda: SimpleNamespace(translate=translator or translate),
                              capture_factory=factory)
        pipes.append(p)
        state = SimpleNamespace(pipe=p, lines=[], errors=[], statuses=[])
        p.lines_ready.connect(lambda rows: state.lines.append([r.text for r in rows]))
        p.error.connect(state.errors.append)
        p.status.connect(state.statuses.append)
        p.start(REGION, 33)
        return state

    yield create
    for p in pipes:
        p.shutdown()
        assert not any(t.is_alive() for t in p._threads)


def test_switch_after_transient_grab_and_open_failures(live, qt_application):
    calls, handles, requests = [], [], []
    switch, resumed = threading.Event(), threading.Event()

    def factory():
        calls.append(1)
        if len(calls) == 2:
            raise OSError("GetWindowDC unavailable")

        def grab(request):
            requests.append(request)
            if switch.is_set() and len(calls) == 1:
                raise ScreenShotError("BitBlt failed")
            if len(calls) > 1:
                resumed.wait(3)
            return frame(len(calls))

        cap = Capture(grab)
        handles.append(cap)
        return cap

    state = live(factory)
    wait(qt_application, lambda: state.lines[-1] == ["译1"])
    switch.set()
    try:
        wait(qt_application, lambda: len(calls) == 3 and state.lines[-1] == [])
    finally:
        resumed.set()
    wait(qt_application, lambda: state.lines[-1] == ["译3"])
    assert state.pipe.running and not state.errors and len(calls) == 3
    assert handles[0].closed and not handles[1].closed
    assert all(r == REGION.as_mss() for r in requests)


def test_recovery_rejects_late_translation_and_rereads_identical_pixels(live, qt_application):
    entered, release = threading.Event(), threading.Event()
    translations, handles = [], []

    def translate(rows):
        translations.append(rows)
        if len(translations) == 1:
            entered.set()
            release.wait(3)
            return ["过期"]
        return ["新译文"]

    def factory():
        def grab(_):
            if entered.is_set() and len(handles) == 1:
                raise ScreenShotError("lost DC")
            return frame(8)
        handles.append(Capture(grab))
        return handles[-1]

    state = live(factory, translator=translate)
    try:
        wait(qt_application, lambda: len(handles) == 2 and bool(state.pipe._detected))
    finally:
        release.set()
    wait(qt_application, lambda: state.lines[-1] == ["新译文"])
    assert ["过期"] not in state.lines and not state.errors
    assert translations == [["Page 8"], ["Page 8"]]


@pytest.mark.parametrize("stage", ["open", "grab"])
def test_persistent_error_stops_at_budget(stage, qt_application, live):
    calls = []

    def error(*_):
        raise ScreenShotError("BitBlt unavailable")

    def factory():
        calls.append(1)
        if stage == "open":
            error()
        return Capture(error)

    state = live(factory)
    wait(qt_application, lambda: state.errors)
    assert len(calls) == 3 and not state.pipe.running
    assert state.errors == ["画面采集失败：BitBlt unavailable"]


@pytest.mark.parametrize("action", ["stop", "shutdown", "switch"])
def test_pausing_or_replacing_session_cancels_wait(action, qt_application, monkeypatch, live):
    monkeypatch.setattr(pipeline, "_CAPTURE_RETRY_DELAYS", (5,))
    requests = []

    def grab(region):
        requests.append(region)
        if region == REGION.as_mss():
            raise OSError("no desktop")
        return frame(9)

    state = live(lambda: Capture(grab))
    wait(qt_application, lambda: any("重新连接" in s for s in state.statuses))
    assert state.pipe.running
    if action == "switch":
        state.pipe.start(OTHER, 33)
        wait(qt_application, lambda: state.lines[-1] == ["译9"])
        assert requests[1:] and all(r == OTHER.as_mss() for r in requests[1:])
    else:
        if action == "stop":
            state.pipe.stop()
        start = time.monotonic()
        state.pipe.shutdown()
        assert time.monotonic() - start < 2
        assert not state.pipe.running and requests == [REGION.as_mss()]
    assert not state.errors


def test_processing_error_outside_grab_is_fatal(qt_application, monkeypatch, live):
    calls = []

    def fail(_):
        calls.append(1)
        raise OSError("thumbnail failure")

    monkeypatch.setattr(pipeline, "thumbnail", fail)
    state = live(lambda: Capture(lambda _: frame(2)))
    wait(qt_application, lambda: state.errors)
    assert len(calls) == 1 and not state.pipe.running
    assert state.errors == ["画面采集失败：thumbnail failure"]


def test_plain_blank_frame_does_not_consume_retry_or_stop(qt_application, live):
    value = [7]
    handles = []

    def factory():
        handles.append(Capture(lambda _: frame(value[0])))
        return handles[-1]

    state = live(factory)
    wait(qt_application, lambda: state.lines[-1] == ["译7"])
    value[0] = 0
    wait(qt_application, lambda: state.lines[-1] == [])
    value[0] = 4
    wait(qt_application, lambda: state.lines[-1] == ["译4"])
    assert state.pipe.running and not state.errors and len(handles) == 1
