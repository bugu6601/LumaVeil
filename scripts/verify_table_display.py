"""Check actual overlay placements. Live desktop input requires explicit --live.
Only aggregate counts are printed. No screen content or settings are saved.
"""
import argparse
from collections import Counter
from pathlib import Path
import sys
from time import monotonic, sleep

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QSettings, QTemporaryDir
from PySide6.QtWidgets import QApplication
from linguaglass.native import enable_dpi_awareness
from linguaglass.app import MainWindow
from linguaglass.devices import Inventory
from linguaglass.unit_columns import unit_text
from linguaglass.ocr import OCRService
from linguaglass.translation import LocalTranslator


def run(seconds, gpu, explorer):
    enable_dpi_awareness()
    app = QApplication([])
    app.setStyle("Fusion")
    directory = QTemporaryDir()
    assert directory.isValid()
    prefs = QSettings(directory.filePath("v-test.ini"), QSettings.IniFormat)
    prefs.setValue("performance/mode", "custom" if gpu else "cpu")
    prefs.setValue("performance/threads", 4)
    window = MainWindow(settings=prefs, inventory=None if gpu else Inventory(),
                        auto_tune=False, register_hotkeys=False)
    pipe = window.pipeline
    stats, errors = [], []
    counters = Counter()
    stats_cb = lambda value: stats.append(value)
    pipe.stats_ready.connect(stats_cb)
    pipe.error.connect(lambda error: errors.append(True))
    read = OCRService.read_frame
    model = LocalTranslator.translate

    def count_reads(*args, **kwargs):
        counters["ocr"] += 1
        if kwargs.get("units"):
            counters["reused_units"] += len(kwargs["units"])
        result = read(*args, **kwargs)
        if kwargs.get("units"):
            for r in result:
                b = r.box
                if "MB" not in r.text and "Mbps" not in r.text:
                    continue
                for u in kwargs["units"]:
                    if b.y < u.y+u.h/2 < b.bottom and b.x < u.x+u.w/2 < b.right:
                        counters["reread"] += 1
                        print("repeat width / height / right gap in glyph heights",
                              tuple(round(v/u.h, 2) for v in (b.w-u.w, b.h, b.right-u.right)))
                        break
        return result

    def count_model(engine, rows):
        counters["model"] += len(rows)
        counters["model_units"] += sum("MB" in s or "Mbps" in s for s in rows)
        return model(engine, rows)

    OCRService.read_frame = count_reads
    LocalTranslator.translate = count_model
    stable = True
    peak = 0
    previous = None
    changes = 0
    masks = set()
    visible = set()
    sample_names = {f.name for f in (ROOT / "artifacts/V-普通列表测试").glob("*")} if explorer else set()
    started = monotonic()
    try:
        window.toggle()
        end = started + seconds
        tick = started
        while monotonic() < end and not errors:
            app.processEvents()
            sleep(.006)
            now = monotonic()
            if now < tick:
                continue
            tick = now + .35
            overlay = window.overlay
            placed = overlay.placed
            table = [(l, b) for l, b in placed if l.is_unit]
            keys = Counter(l.source for l, b in table)
            lower = sum(b.y > .80 * overlay.height() for l, b in table)
            counts = keys["MB"], keys["MB/秒"], keys["Mbps"]
            if explorer:
                translated = [(l.source, b) for l, b in placed if l.source in sample_names and l.text != l.source]
                masks.update(source for source, _ in translated)
                visible.update(l.source for l, _ in placed if l.source in sample_names)
                counts = tuple(sum(int(b.y * 3 / overlay.height()) == band for _, b in translated)
                               for band in range(3))
            # Exercise the complete, painted path, not raw OCR return values.
            current = (counts, lower, len(placed), len(pipe._columns.lines),
                       window.history.document().blockCount(), counters["ocr"],
                       counters["model"], counters["model_units"])
            if current != previous:
                print(round(now-started, 1), "MB,disk,net/bottom/drawn/units/history/reads/model/unit_model",
                      current, flush=True)
                previous = current
            if len(table) > peak:
                peak = len(table)
            if peak >= 12 and len(table) < peak*.7:
                changes += 1
            if any(line.text != unit_text(line.source) for line, _ in table):
                stable = False
        devices = stats[-1] if stats else {}
        print("result", "running", window.running, "visible", window.overlay.isVisible(),
              "excluded", window.overlay.excluded, "peak", peak, "drop_samples", changes,
              "last", previous, "ocr", devices.get("ocr_device"), "translation", devices.get("translate_device"),
              "unit_skips", pipe._metrics.get("unit_skips", 0), "errors", len(errors),
              "reused_units", counters["reused_units"], "reread", counters["reread"], flush=True)
        assert window.running and window.overlay.isVisible() and not errors
        assert window.overlay.excluded and stable and not counters["model_units"]
        if explorer:
            print("translated sample folders", len(masks), "last top/middle/lower", counts)
            print("unmatched fixtures", sorted(sample_names - visible))
            assert previous[2] > 0 and (not sample_names or counts[1] and counts[2])
        else:
            assert peak >= 12 and previous[1] >= 3
    finally:
        window.close()
        app.processEvents()
        OCRService.read_frame = read
        LocalTranslator.translate = model


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--gpu", action="store_true")
    parser.add_argument("--explorer", action="store_true")
    parser.add_argument("--seconds", type=int, choices=range(5, 121), default=18)
    args = parser.parse_args()
    run(args.seconds, args.gpu, args.explorer)
