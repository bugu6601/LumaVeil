"""Exercise the actual controls and both model workers using only in-memory frames."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from linguaglass import app, native
from linguaglass.devices import CPU
from linguaglass.diagnostics import subtitle_font
from linguaglass.types import Box, CaptureRegion


class Subtitle:
    """Use identical text after every change to detect stale cached results."""
    def __init__(self):
        frame = Image.new("RGB", (960, 250), (12, 22, 34))
        font = subtitle_font()
        ImageDraw.Draw(frame).text((40, 90), "The northern gate is locked.", font=font, fill="white")
        self.frame = np.asarray(frame)[:, :, ::-1].copy()

    def grab(self, region):
        return self.frame

    def close(self):
        pass


def wait_scan(w, qt):
    end = time.monotonic() + 30
    while not w._inventory_ready and time.monotonic() < end:
        qt.processEvents()
        time.sleep(.01)
    assert w._inventory_ready and not w.inventory.warnings, w.inventory.warnings


def verify(qt, target):
    w = app.MainWindow(auto_tune=False)
    wait_scan(w, qt)
    inventory = w.inventory
    phases = []
    w.pipeline._capture_factory = Subtitle
    w.region = CaptureRegion(0, 0, 960, 250)
    ratio = w.current_screen().devicePixelRatio()
    w.overlay.region = Box(0, 0, 960 / ratio, 250 / ratio)
    w.overlay.resize(960, 250)
    w.pages.setCurrentIndex(2)
    w.navigation.button(2).setChecked(True)
    # Do not show the overlay or capture anything from the desktop.
    stats = []
    w.pipeline.stats_ready.connect(stats.append)
    try:
        assert all(c.currentData() == "auto" for c in w.device_combos.values())
        stages = [("ocr", d) for d in inventory.ocr]
        stages += [("translate", d) for d in inventory.translate]
        stages += [("ocr", CPU), ("translate", CPU)]
        for combo in w.device_combos.values():
            combo.setCurrentIndex(combo.findData("cpu"))
        w.running = True
        screenshot = False
        for stage, device in [(None, CPU)] + stages:
            stats.clear()
            start = time.monotonic()
            if stage:
                combo = w.device_combos[stage]
                if combo.currentData() == device.key:
                    continue
                combo.setCurrentIndex(combo.findData(device.key))
            else:
                w._start_session()
            assert not w.overlay.placed and not w.pip.lines
            while (w.running and not w.overlay.placed and time.monotonic() - start < 90):
                qt.processEvents()
                time.sleep(.01)
            assert w.overlay.placed, w.notice.text()
            metrics = stats[-1]
            pair = w.selected_devices()
            for name, metric in (("ocr", w.ocr_metric), ("translate", w.translate_metric)):
                actual = pair.for_stage(name)
                assert metrics[name + "_device"] == actual.kind, metrics
                assert metrics[name + "_index"] == actual.index, metrics
                label = "CPU" if actual == CPU else "GPU"
                assert label in metric.text()
            assert not metrics["cache_hits"]
            assert w.overlay.placed[0][0].text == w.pip.lines[0].text
            assert "northern gate" in w.history.toPlainText().lower()
            phases.append({"stage_stats": metrics, "label": w.device_detail.text()})
            if not screenshot and pair.translate != CPU:
                screenshot = True
                for theme, width, height in (("light", 1180, 820), ("dark", 960, 640)):
                    w.theme_combo.setCurrentIndex(w.theme_combo.findData(theme))
                    w.resize(width, height)
                    qt.processEvents()
                    picture = w.grab().toImage().scaledToWidth(width, Qt.SmoothTransformation)
                    assert picture.save(str(target / f"devices-{theme}.png"))
        w.stop()
        expected = {}
        for name, combo in w.device_combos.items():
            choice = inventory.choices(name)
            key = choice[0].key if choice and ":session-" not in choice[0].key else "cpu"
            combo.setCurrentIndex(combo.findData(key))
            expected[name] = key
        w.settings.sync()
    finally:
        w.close()
    assert not any(t.is_alive() for t in w.pipeline._threads)
    restored = app.MainWindow(inventory=inventory)
    try:
        assert {k: c.currentData() for k, c in restored.device_combos.items()} == expected
    finally:
        restored.close()
    return phases


def main():
    native.enable_dpi_awareness()
    qt = QApplication([])
    qt.setStyle("Fusion")
    qt.setQuitOnLastWindowClosed(False)
    target = ROOT / "artifacts"
    target.mkdir(exist_ok=True)
    with TemporaryDirectory() as temp:
        def settings(*args):
            return QSettings(str(Path(temp) / "settings.ini"), QSettings.IniFormat)

        with patch.object(app, "QSettings", settings), patch.object(app.GlobalHotkeys, "start", return_value=[]):
            phases = verify(qt, target)
    result = {"passed": True, "restored": True, "phases": phases}
    (target / "device-switch.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
