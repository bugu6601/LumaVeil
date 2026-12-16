"""Offscreen UI and timing checks using only generated subtitles and temporary preferences."""
from __future__ import annotations

import json
from dataclasses import replace
import os
from pathlib import Path
import re
from statistics import median
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["QT_SCALE_FACTOR"] = "1"
import numpy as np
from PIL import Image, ImageDraw
from PySide6.QtCore import QSettings
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from linguaglass import app
from linguaglass.devices import Inventory
from linguaglass.diagnostics import subtitle_font
from linguaglass.types import Box, OCRLine


ARTIFACTS = ROOT / "artifacts"
SIZE = 900, 280
SUBTITLES = {"en": "Open the door to continue.", "fr": "Ouvrez la porte pour continuer."}


class GeneratedFrames:
    """Vary the background inside the selected area without moving the sentence."""

    def __init__(self):
        self.source = "en"
        self.number = 0
        self.frames = {}
        for source, phrase in SUBTITLES.items():
            for i in range(2):
                image = Image.new("RGB", SIZE, (17 + i * 2, 28 + i * 2, 42 + i * 2))
                draw = ImageDraw.Draw(image)
                draw.text((54, SIZE[1] // 2), phrase, font=subtitle_font(),
                          fill="white", anchor="lm")
                self.frames[source, i] = np.asarray(image)[:, :, ::-1].copy()

    def grab(self, _):
        self.number += 1
        return self.frames[self.source, self.number % 2]

    def close(self):
        pass


def wait(qt, window, condition, timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qt.processEvents()
        if not window.running:
            raise RuntimeError(window.notice.text())
        if condition():
            return
        time.sleep(.004)
    raise TimeoutError((window.notice.text(), window.interval_metric.text(),
                        window.history.toPlainText()[-300:]))


def choose(combo, code):
    index = combo.findData(code)
    assert combo.isEnabled() and index >= 0
    combo.setCurrentIndex(index)
    assert combo.currentData() == code


def screenshot(qt, window, theme, page, filename):
    choose(window.theme_combo, theme)
    window.navigation.button(page).click()
    for _ in range(3):
        qt.processEvents()
    assert window.pages.currentIndex() == page
    image = window.grab().toImage()
    assert image.size().toTuple() == (1180, 820), image.size()
    assert image.save(str(ARTIFACTS / filename))


def run_cpu(qt, report):
    source = GeneratedFrames()
    window = app.MainWindow(inventory=Inventory())
    window.resize(1180, 820)
    window.pipeline._capture_factory = lambda: source
    stats = []
    window.pipeline.stats_ready.connect(stats.append)
    try:
        window.show()
        for combo in window.device_combos.values():
            choose(combo, "cpu")
        assert window.interval_combo.currentData() == 0
        assert window.language_pair == ("en", "zh")
        window.start_button.click()
        wait(qt, window, lambda: len(stats) >= 8 and window.overlay.placed)
        token = window.pipeline._session.token
        report["cpu_auto_ms"] = [s["interval_ms"] for s in stats]
        report["cpu_ocr_samples_ms"] = [s["ocr_ms"] for s in stats]
        assert all(10 <= value <= 1200 for value in report["cpu_auto_ms"])

        def check_translation(pair, cue):
            wait(qt, window, lambda: bool(window.overlay.placed) and stats
                 and stats[-1].get("translate_device") == "cpu")
            line = window.overlay.placed[0][0]
            assert window.language_pair == window.pipeline._session.pair == pair
            assert re.search(cue, line.text, re.I), line
            assert line.text == window.pip.lines[0].text
            assert line.text in window.history.toPlainText()
            assert stats[-1]["ocr_device"] == "cpu"
            report["real_translations"].append({
                "pair": pair, "source": line.source, "translation": line.text,
                "ocr": stats[-1]["ocr_backend"], "translator": stats[-1]["translate_backend"],
            })

        check_translation(("en", "zh"), "[门門]")
        for value in (500, 10, 16, 20, 25, 33, 0):
            choose(window.interval_combo, value)
            stats.clear()
            wait(qt, window, lambda: len(stats) >= 3 and
                 (stats[-1]["interval_ms"] == value if value else "自动" in window.interval_metric.text()))
            assert window.pipeline._session.token == token
            assert window.overlay.placed and "门" in window.overlay.placed[0][0].text
            report["live_interval_switches"].append({
                "selection_ms": value, "status": window.interval_metric.text(),
                "observed_targets_ms": [s["interval_ms"] for s in stats],
            })

        for pair, cue, action in [
            (("en", "fr"), "porte", lambda: choose(window.target_combo, "fr")),
            (("fr", "en"), "door", window.swap_button.click),
            (("fr", "zh"), "[门門]", lambda: choose(window.target_combo, "zh")),
        ]:
            source.source = pair[0]
            stats.clear()
            action()
            assert not window.overlay.placed and not window.pip.lines
            assert window.pipeline._session.token > token
            token = window.pipeline._session.token
            check_translation(pair, cue)

        wait(qt, window, lambda: len(stats) >= 5)
        choose(window.placement_combo, "beside")
        assert window.overlay.placed[0][1].x >= window.overlay.placed[0][0].box.right
        screenshot(qt, window, "light", 0, "languages-light.png")
        screenshot(qt, window, "dark", 2, "cadence-dark.png")
        window.settings.sync()
        window.stop()
    finally:
        window.close()
    assert all(not worker.is_alive() for worker in window.pipeline._threads)


def run_controlled_load(qt, report):
    """Measure actual worker starts with a test double, separately from CPU inference."""
    class SyntheticOCR:
        delay = .004

        def __call__(self, _):
            starts.append(time.perf_counter())
            time.sleep(self.delay)
            return [OCRLine("Test", Box(30, 40, 90, 36))]

    class SyntheticTranslator:
        def translate(self, texts):
            return ["测试" for _ in texts]

    window = app.MainWindow(inventory=Inventory())
    window.resize(1180, 820)
    starts, stats = [], []
    fake = SyntheticOCR()
    window.pipeline._ocr_factory = lambda *_: fake
    window.pipeline._translator_factory = lambda *_, **__: SyntheticTranslator()
    window.pipeline._capture_factory = GeneratedFrames
    window.pipeline.stats_ready.connect(stats.append)
    try:
        assert window.language_pair == ("fr", "zh") and window.interval_combo.currentData() == 0
        report["restored_saved_pair"] = True
        window.show()
        window.start_button.click()
        for delay in (.004, .245, .004):
            fake.delay = delay
            stats.clear()
            starts.clear()
            wait(qt, window, lambda: len(starts) >= 11 and len(stats) >= 8)
            samples = starts[-5:]
            target = stats[-1]["interval_ms"]
            observed = round(1000 * median(b - a for a, b in zip(samples, samples[1:])), 1)
            report["controlled_load"].append({
                "synthetic_ocr_delay_ms": int(delay * 1000), "target_ms": target,
                "median_measured_ocr_start_spacing_ms": observed,
            })
        fast, slow, recovered = report["controlled_load"]
        assert max(fast["target_ms"], recovered["target_ms"]) < 125
        assert slow["target_ms"] >= 245
        assert slow["median_measured_ocr_start_spacing_ms"] > max(
            fast["median_measured_ocr_start_spacing_ms"], recovered["median_measured_ocr_start_spacing_ms"])
        choose(window.interval_combo, 10)
        starts.clear()
        wait(qt, window, lambda: len(starts) >= 31)
        segments = [1000 * (b - a) for a, b in zip(starts[1:30], starts[2:31])]
        report["manual_high_rate"] = {"target_ms": 10, "synthetic_ocr_delay_ms": 4,
                                      "median_spacing_ms": round(median(segments), 2)}
        assert window.pipeline._cadence.interval_ms == 10
    finally:
        window.close()


def main():
    ARTIFACTS.mkdir(exist_ok=True)
    qt = QApplication([])
    assert qt.platformName() == "offscreen"
    # Qt's offscreen plugin does not automatically populate Windows system fonts.
    for filename in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf"):
        path = Path(os.environ["WINDIR"]) / "Fonts" / filename
        if path.is_file():
            QFontDatabase.addApplicationFont(str(path))
    assert "Microsoft YaHei UI" in QFontDatabase.families()
    qt.setStyle("Fusion")
    qt.setQuitOnLastWindowClosed(False)
    report = {"passed": False, "source": "generated in-memory subtitle frames",
              "frame_size": SIZE, "real_translations": [], "live_interval_switches": [],
              "controlled_load": []}
    try:
        with TemporaryDirectory() as tmp:
            def settings(*_):
                return QSettings(str(Path(tmp) / "local.ini"), QSettings.IniFormat)

            def activate(overlay, _):
                overlay.resize(*SIZE)
                return True

            # Model a 1:1 synthetic monitor. The offscreen plugin otherwise
            # reports an unrelated 800x800 logical desktop for our 900x280 frame.
            read_display = app.MainWindow._read_display

            def generated_display(window):
                return replace(read_display(window), logical=(0, 0, *SIZE))

            with (patch.object(app, "QSettings", settings),
                  patch.object(app.GlobalHotkeys, "start", lambda *_: []),
                  patch.object(app.MainWindow, "physical_rect", lambda *_: (0, 0, *SIZE)),
                  patch.object(app.MainWindow, "_read_display", generated_display),
                  patch.object(app.Overlay, "activate", activate),
                  patch.object(app, "exclude_from_capture", lambda *_: True),
                  patch.object(app, "set_titlebar_dark", lambda *_: True)):
                run_cpu(qt, report)
                run_controlled_load(qt, report)
        report["passed"] = True
    finally:
        data = json.dumps(report, ensure_ascii=False, indent=2)
        (ARTIFACTS / "adaptive-verification.json").write_text(data, encoding="utf-8")
        print(data)


if __name__ == "__main__":
    main()
