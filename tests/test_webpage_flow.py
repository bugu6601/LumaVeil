"""The first translated lines should arrive before a whole page is recognized."""
import threading
import time

import numpy as np
from PySide6.QtCore import QSettings, QRect

from linguaglass import app, pipeline
from linguaglass.devices import Inventory
from linguaglass.types import Box, CaptureRegion, OCRLine, TranslatedLine


def test_early_translation_during_long_page_and_no_duplicate_inference(monkeypatch, qt_application):
    rows = [OCRLine(f"Line {n}", Box(20, 20 + n * 40, 200, 30)) for n in range(10)]
    release = threading.Event()
    results, calls, errors = [], [], []

    class Reader:
        def __init__(self, **kwargs):
            pass

        def read_frame(self, image, progress, *, meters=None):
            assert meters == []
            meters.append(OCRLine("85%", Box(380, 30, 60, 22)))
            assert progress(rows[:4], 4, 10)
            assert release.wait(5)
            return rows

    class Capture:
        pixels = np.full((480, 600, 3), 245, dtype=np.uint8)

        def grab(self, region):
            return self.pixels

        def close(self):
            pass

    class Translator:
        def translate(self, texts):
            calls.extend(texts)
            return ["译文"] * len(texts)

    def wait_count(n):
        end = time.monotonic() + 4
        while time.monotonic() < end:
            qt_application.processEvents()
            assert not errors
            if results and sum(bool(row.text) for row in results[-1]) == n:
                return True
            time.sleep(.01)
        return False

    monkeypatch.setattr(pipeline, "OCRService", Reader)
    engine = pipeline.Pipeline(capture_factory=Capture, translator_factory=Translator)
    engine.error.connect(errors.append)
    engine.lines_ready.connect(results.append)
    try:
        engine.start(CaptureRegion(0, 0, 600, 480), 33)
        assert wait_count(4)
        assert not engine._view.views
        release.set()
        assert wait_count(10)
        assert calls == [line.text for line in rows]
        assert len(engine._view.views) == 1
        assert engine._counter_ref is engine._view.image
    finally:
        release.set()
        engine.shutdown()


def test_feedback_tracks_no_text_loading_occlusion_and_hidden_overlay(tmp_path, monkeypatch):
    prefs = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    window = app.MainWindow(inventory=Inventory(), settings=prefs, register_hotkeys=False)
    try:
        window.running = True
        window.overlay.resize(640, 480)
        window.overlay.region = Box(0, 0, 640, 480)
        window.overlay.show()
        window.on_status("实时识别中")
        assert window.state_label.text() == "等待原文"
        assert "英语" in window.notice.text() and "框选" in window.notice.text()
        box = Box(30, 40, 220, 36)
        window.on_lines([TranslatedLine("Hello world", "", box)])
        assert window.state_label.text() == "正在翻译"
        assert "已识别 1 行" in window.notice.text()
        monkeypatch.setattr(window.overlay, "panel_rect", lambda: QRect(0, 0, 640, 480))
        window.on_lines([TranslatedLine("Hello world", "你好，世界", box)])
        assert "切回网页" in window.notice.text()
        assert window.count_metric.text() == "0 / 1"
        monkeypatch.setattr(window.overlay, "panel_rect", lambda: None)
        window.refresh_labels()
        assert window.count_metric.text() == "1 / 1"
        assert window.state_label.text() == "实时翻译中"
        window.toggle_overlay()
        assert window.count_metric.text() == "0 / 1"
        assert "已隐藏" in window.state_label.text()
        window.toggle_overlay()
        assert window.count_metric.text() == "1 / 1"
    finally:
        window.close()
