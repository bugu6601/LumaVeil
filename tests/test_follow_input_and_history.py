"""No desktop capture, injected system input or user preferences."""
from types import SimpleNamespace
import threading
import time

import numpy as np
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QWidget

from linguaglass.glossary import TranslationHistory
from linguaglass.languages import DEFAULT_PAIR
from linguaglass.pipeline import Pipeline, _CaptureBuffers
from linguaglass.scroll import thumbnail
from linguaglass.types import Box, CaptureRegion, OCRLine
from linguaglass.wheel import _MOUSE, _wheel_in


def test_scratch_never_rewrites_a_delivered_thumbnail_or_preview():
    import cv2
    random = np.random.default_rng(24)
    for size in ((120, 180, 4), (120, 1920, 4), (320, 2560, 3), (120, 3840, 4), (1, 3440, 4)):
        raw = random.integers(0, 256, size, dtype=np.uint8)
        buffers = _CaptureBuffers(size)
        expected = thumbnail(raw)
        current = thumbnail(raw, buffers.gray)
        preview = buffers.preview(raw)
        reference = cv2.resize(raw, preview.shape[1::-1], interpolation=cv2.INTER_AREA)[:, :, :3]
        other = np.zeros_like(raw)
        buffers.preview(other)
        thumbnail(other, buffers.gray)
        assert np.array_equal(expected, current)
        assert cv2.norm(preview, reference, cv2.NORM_INF) <= 1


def test_mouse_packets_are_wake_hints_only():
    raw = np.zeros(17, dtype=_MOUSE)
    raw["size"] = 48
    raw["flags"] = 0x03ff
    assert not _wheel_in(raw)
    for flag in [0x400, 0x800]:
        raw["flags"][3] = flag
        assert _wheel_in(raw)
    raw["kind"][9] = 1
    assert not _wheel_in(raw)
    raw["kind"][9] = 0
    raw["size"][9] = 56
    assert not _wheel_in(raw)


def test_wheel_wakes_idle_without_moving_on_static_screen(qt_application):
    hint, closed, sampled = (threading.Event() for _ in range(3))
    scanned, calls, readings, wakes = [], [], [], []
    original = Box(40, 30, 90, 24)

    class Probe:
        handle = True

        def poll(self):
            if hint.is_set():
                hint.clear()
                wakes.append(time.monotonic())
                return True
            return False

        def close(self):
            closed.set()

    class Capture:
        def grab(self, _):
            readings.append(time.monotonic())
            if len(readings) == 2:
                sampled.set()
            return np.full((160, 300, 4), 160, np.uint8)

        def close(self):
            pass

    def recognize(frame):
        scanned.append(1)
        return [OCRLine("Welcome", original)]

    def translate(texts):
        calls.extend(texts)
        return ["欢迎"]

    pipe = Pipeline(capture_factory=Capture, ocr_factory=lambda: recognize,
                    translator_factory=lambda: SimpleNamespace(translate=translate))
    pipe._wheel_factory = Probe
    try:
        pipe.start(CaptureRegion(0, 0, 300, 160), 500)
        assert sampled.wait(3)
        hint.set()
        end = time.monotonic() + 2
        while (len(readings) < 4 or not calls) and time.monotonic() < end:
            time.sleep(.005)
        assert wakes and readings[2] - readings[1] < .11
        assert scanned == [1] and calls == ["Welcome"]
        assert pipe._detected[0].box == original
        pipe.stop()
        assert closed.wait(1)
    finally:
        pipe.shutdown()


def test_history_updates_current_value_without_damaging_selection_or_correction(qt_application):
    owner = QWidget()
    history = TranslationHistory(owner)
    key = (DEFAULT_PAIR, "label:memory", 6, 4)

    def update(n):
        entry = (f"Memory {n} GB", f"内存 {n} GB")
        history.append_live([entry], DEFAULT_PAIR, {entry: key})

    update(20)
    history.append_entry("Continue", "继续", DEFAULT_PAIR)
    for n in range(1, 130):
        update(n)
    doc = history.document()
    assert doc.blockCount() == 2
    assert doc.firstBlock().text() == "Memory 129 GB  →  内存 129 GB"
    assert doc.firstBlock().userData().term.target == "内存 129 GB"
    assert doc.lastBlock().userData().term.source == "Continue"
    history.selectAll()
    text = history.textCursor().selectedText()
    update(15)
    assert history.textCursor().selectedText() == text
    history.moveCursor(QTextCursor.End)
    update(12)
    assert doc.firstBlock().userData().term.source == "Memory 12 GB"
    history.set_recording(False)
    update(20)
    assert doc.firstBlock().userData().term.source == "Memory 12 GB"
    history.set_recording(True)
    update(14)
    assert doc.blockCount() == 3
    history.append_entries([(f"Line {i}", "译文") for i in range(history.LIMIT)], DEFAULT_PAIR)
    update(90)
    assert doc.blockCount() == history.LIMIT
    assert doc.lastBlock().userData().term.source == "Memory 90 GB"
    owner.close()
