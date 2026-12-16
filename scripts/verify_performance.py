"""Exercise automatic local scoring, cancellation and saved preferences without a desktop grab."""
import contextlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["QT_SCALE_FACTOR"] = "1"
from PySide6.QtCore import QSettings
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from linguaglass import app, performance
from linguaglass.devices import CPU
from linguaglass.performance import Job
from scripts.restore_release import current_release


def wait(qt, predicate, timeout=850):
    end = time.monotonic() + timeout
    while not predicate():
        qt.processEvents()
        time.sleep(.01)
        if time.monotonic() > end:
            raise TimeoutError("Hardware verification timed out")


def snapshot(qt, window, name, width, height, index):
    window.navigation.button(index).click()
    window.resize(width, height)
    for _ in range(5):
        qt.processEvents()
    assert window.grab().save(str(ROOT / "artifacts" / (name + ".png")))
    assert window.workspace.horizontalScrollBar().maximum() == 0


def verify(qt):
    window = app.MainWindow()
    try:
        window.show()
        wait(qt, lambda: window._inventory_ready, 50)
        assert window._mode() == "auto"
        window.calibration.progress.connect(lambda msg: print(msg, flush=True))
        snapshot(qt, window, "perf-small", 780, 650, 0)
        snapshot(qt, window, "perf-settings", 1180, 820, 2)
        wait(qt, lambda: window.calibration.busy, 12)
        wait(qt, lambda: not window.calibration.busy)
        active = window.selected_devices()
        inventory = window.inventory
        timings = window.measurements.scores(window.available, window.language_pair, window._thread_count())
        tuned = window.measurements.read(Job("threads"), window.language_pair)
        assert not window.measurements.failed and tuned
        scores = {}
        for stage in ("ocr", "translate"):
            scores[stage] = {device.label: timings[stage][device.key]
                             for device in (CPU, *window.available.choices(stage))}
        combinations = [{"ocr": route.ocr.label, "translation": route.translate.label, **times}
                        for route, times in window._pair_scores.items()]
        if inventory.ocr or inventory.translate:
            assert len(combinations) >= 2 and active in window._pair_scores
            assert window._pair_scores[active][window._profile] == min(
                record[window._profile] for record in combinations)
        report = dict(threads=tuned, scores=scores, combinations=combinations, profile=window._profile,
                      chosen=[d.label for d in (active.ocr, active.translate)])
        snapshot(qt, window, "perf-final", 1180, 820, 2)
        window.theme_combo.setCurrentIndex(1)
        snapshot(qt, window, "perf-dark", 920, 680, 2)
        for key in ("gpu", "cpu", "custom", "auto"):
            if key == "gpu" and not (inventory.ocr and inventory.translate):
                continue
            window.mode_combo.setCurrentIndex(window.mode_combo.findData(key))
            devices = window.selected_devices()
            if key == "gpu":
                assert CPU not in (devices.ocr, devices.translate)
            if key == "cpu":
                assert devices.ocr == devices.translate == CPU
        window.settings.sync()
    finally:
        window.close()
    window = app.MainWindow(inventory=inventory)
    try:
        assert window.selected_devices() == active
        assert window._thread_count() == tuned["threads"]
        window.pages.setCurrentIndex(2)
        window.start_calibration()
        assert not window.calibration.busy
        before = dict(window.measurements.saved)
        window.tune_button.click()
        assert window.calibration.busy
        window.tune_button.click()
        assert not window.calibration.busy and before == window.measurements.saved
        report.update(passed=True, restored=True, cancelled=True)
    finally:
        window.close()
    return report


def main():
    qt = QApplication([])
    qt.setStyle("Fusion")
    qt.setQuitOnLastWindowClosed(False)
    for filename in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf"):
        QFontDatabase.addApplicationFont(str(Path(os.environ["WINDIR"]) / "Fonts" / filename))
    (ROOT / "artifacts").mkdir(exist_ok=True)
    packaged = "--packaged" in sys.argv
    helper = contextlib.nullcontext()
    if packaged:
        exe = current_release(ROOT) / "译幕.exe"
        helper = patch.object(performance, "sys", SimpleNamespace(
            executable=str(exe), frozen=True, platform=sys.platform))
    with tempfile.TemporaryDirectory() as tmp:
        def settings(*_):
            return QSettings(str(Path(tmp) / "perf.ini"), QSettings.IniFormat)

        with (patch.object(app, "QSettings", settings),
              patch.object(app.GlobalHotkeys, "start", lambda *_: []),
              patch.object(app.MainWindow, "physical_rect", lambda *_: (0, 0, 800, 800)), helper):
            report = verify(qt)
    report["packaged"] = packaged
    path = ROOT / "artifacts" / ("perf-packaged.json" if packaged else "perf-source.json")
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
    print(path, report["passed"])


if __name__ == "__main__":
    main()
