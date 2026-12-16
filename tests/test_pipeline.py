"""The important invariants: coordinate scale, stale sessions and bounded slots."""
from types import SimpleNamespace
import threading
import time

import numpy as np
import pytest
from PySide6.QtCore import QCoreApplication

from linguaglass.pipeline import Pipeline, decode_ocr_result, is_english_candidate
from linguaglass.types import Box, CaptureRegion, OCRLine


def test_coordinate_restore_and_language_filter():
    result = SimpleNamespace(
        boxes=np.array([[[10, 20], [110, 20], [110, 40], [10, 40]]] * 3),
        txts=["  Open   the door ", "打开大门", "noise"], scores=[0.95, 0.99, 0.3])
    lines = decode_ocr_result(result, scale=0.5)
    assert len(lines) == 1
    assert lines[0].text == "Open the door"
    assert lines[0].box == Box(20, 40, 200, 40)
    assert not is_english_candidate("1234")
    assert is_english_candidate("HP 100")


def test_region_rejects_empty_selection():
    with pytest.raises(ValueError):
        CaptureRegion(0, 0, 0, 10)
    assert CaptureRegion(-100, 0, 100, 50).as_mss()["left"] == -100


class FakeCapture:
    value = 0

    def grab(self, region):
        return np.full((50, 200, 4), self.value, dtype=np.uint8)

    def close(self):
        pass


def pump(app, predicate, timeout=3):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_stop_invalidates_inflight_translation_and_restart_updates_boxes():
    app = QCoreApplication.instance() or QCoreApplication([])
    entered = threading.Event()
    release = threading.Event()

    class SlowTranslator:
        def translate(self, texts):
            entered.set()
            release.wait(2)
            return ["译文" for _ in texts]

    frames = FakeCapture()

    def recognize(frame):
        x = float(frame[0, 0, 0])
        return [OCRLine("Open the door", Box(x, 0, 100, 20))]

    pipeline = Pipeline(ocr_factory=lambda: recognize,
                        translator_factory=SlowTranslator,
                        capture_factory=lambda: frames)
    received = []
    pipeline.lines_ready.connect(lambda lines: received.append(lines))
    try:
        pipeline.start(CaptureRegion(0, 0, 200, 50), 100)
        assert pump(app, entered.is_set)
        pipeline.stop()
        release.set()
        time.sleep(0.1)
        app.processEvents()
        assert received[-1] == []
        frames.value = 30
        pipeline.start(CaptureRegion(0, 0, 200, 50), 100)
        assert pump(app, lambda: bool(received[-1]) and bool(received[-1][0].text))
        assert received[-1][0].box.x == 30
        assert received[-1][0].text == "译文"
        # Mailbox keys are bounded regardless of how often workers post.
        assert len(pipeline._mailbox) <= 5
    finally:
        release.set()
        pipeline.shutdown()
    assert not any(thread.is_alive() for thread in pipeline._threads)


def test_new_ocr_does_not_receive_old_translation():
    app = QCoreApplication.instance() or QCoreApplication([])
    frames = FakeCapture()
    entered = threading.Event()
    release = threading.Event()

    class Translator:
        def translate(self, texts):
            if texts == ["Old text"]:
                entered.set()
                release.wait(2)
            return ["旧" if text == "Old text" else "新" for text in texts]

    def recognize(frame):
        text = "Old text" if frame[0, 0, 0] == 0 else "New text"
        return [OCRLine(text, Box(10, 10, 100, 20))]

    pipeline = Pipeline(ocr_factory=lambda: recognize, translator_factory=Translator,
                        capture_factory=lambda: frames)
    received = []
    pipeline.lines_ready.connect(received.append)
    try:
        pipeline.start(CaptureRegion(0, 0, 200, 50), 100)
        assert pump(app, entered.is_set)
        frames.value = 100
        assert pump(app, lambda: bool(pipeline._detected) and pipeline._detected[0].text == "New text")
        received.clear()
        release.set()
        assert pump(app, lambda: any(lines and lines[0].text == "新" for lines in received))
        assert not any(line.text == "旧" for lines in received for line in lines)
    finally:
        release.set()
        pipeline.shutdown()


def test_disappearing_text_clears_overlay_without_stopping_capture():
    app = QCoreApplication.instance() or QCoreApplication([])
    frames = FakeCapture()

    class Translator:
        def translate(self, texts):
            return ["字幕" for _ in texts]

    def recognize(frame):
        return ([OCRLine("Subtitle", Box(5, 5, 90, 20))]
                if frame[0, 0, 0] == 0 else [])

    pipeline = Pipeline(ocr_factory=lambda: recognize, translator_factory=Translator,
                        capture_factory=lambda: frames)
    received = []
    pipeline.lines_ready.connect(received.append)
    try:
        pipeline.start(CaptureRegion(0, 0, 200, 50), 100)
        assert pump(app, lambda: bool(received) and bool(received[-1]) and bool(received[-1][0].text))
        frames.value = 100
        assert pump(app, lambda: received[-1] == [])
        assert pipeline.running
    finally:
        pipeline.shutdown()


def test_pending_source_boxes_remain_available_for_collision_avoidance():
    app = QCoreApplication.instance() or QCoreApplication([])
    entered = threading.Event()
    release = threading.Event()
    pending_box = Box(10, 35, 180, 20)

    class Translator:
        def translate(self, texts):
            entered.set()
            release.wait(2)
            return ["新译文" for _ in texts]

    def recognize(frame):
        return [OCRLine("Already translated", Box(10, 5, 180, 20)),
                OCRLine("Pending translation", pending_box)]

    pipeline = Pipeline(ocr_factory=lambda: recognize, translator_factory=Translator,
                        capture_factory=FakeCapture)
    pipeline._cache["Already translated"] = "已有译文"
    received = []
    pipeline.lines_ready.connect(received.append)
    try:
        pipeline.start(CaptureRegion(0, 0, 200, 60), 100)
        assert pump(app, lambda: entered.is_set() and bool(received[-1]))
        before = {line.source: line for line in received[-1]}
        assert len(before) == 2
        assert before["Already translated"].text == "已有译文"
        assert before["Pending translation"].text == ""
        assert before["Pending translation"].box == pending_box
        release.set()
        assert pump(app, lambda: any(line.text == "新译文" for line in received[-1]))
        after = {line.source: line for line in received[-1]}
        assert after["Pending translation"].box == pending_box
    finally:
        release.set()
        pipeline.shutdown()
