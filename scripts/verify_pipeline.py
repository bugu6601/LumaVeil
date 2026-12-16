"""Exercise the real Windows capture/OCR/local translation pipeline.

Only the program's own DemoScene client area is captured. No screenshots are
saved. The JSON report records recognized text, translated text and timings.
Run from the project root: .venv/Scripts/python.exe scripts/verify_pipeline.py
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QObject, QPoint, QTimer, Qt
from PySide6.QtWidgets import QApplication

from linguaglass.native import enable_dpi_awareness, monitor_rect
from linguaglass.pipeline import Pipeline
from linguaglass.types import CaptureRegion
from linguaglass.windows import DemoScene


def scene_region(scene: DemoScene) -> CaptureRegion:
    """Map Qt logical client coordinates to MSS physical desktop pixels."""
    screen = scene.screen()
    logical = screen.geometry()
    physical = monitor_rect(screen.name())
    if physical is None:
        raise RuntimeError("Cannot resolve native physical monitor coordinates")
    left, top, width, height = physical
    sx, sy = width / logical.width(), height / logical.height()
    origin = scene.mapToGlobal(QPoint(0, 0))
    return CaptureRegion(
        round(left + (origin.x() - logical.x()) * sx),
        round(top + (origin.y() - logical.y()) * sy),
        round(scene.width() * sx), round(scene.height() * sy),
    )


class Verification(QObject):
    def __init__(self, app: QApplication):
        super().__init__()
        self.app = app
        self.scene = DemoScene()
        self.scene.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.scene.setFixedSize(850, 480)
        available = app.primaryScreen().availableGeometry()
        self.scene.move(available.center().x() - 425, available.center().y() - 240)
        self.pipeline = Pipeline(self)
        self.device = "cuda" if "--gpu" in sys.argv else "cpu"
        self.pipeline.lines_ready.connect(self.on_lines)
        self.pipeline.stats_ready.connect(self.on_stats)
        self.pipeline.error.connect(self.fail)
        self.stage = "preparing"
        self.last_lines = []
        self.stats = {}
        self.started = time.monotonic()
        self.phase_started = self.started
        self.done = False
        self.report = {
            "timestamp": datetime.now(timezone(timedelta(hours=8))).isoformat(),
            "success": False,
            "capture_source": "Only the visible client area of our own DemoScene",
            "screenshots_saved": False,
            "phases": [],
            "checks": {},
        }
        self.scene.show()
        self.scene.raise_()
        self.scene.activateWindow()
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(lambda: self.fail("50-second end-to-end timeout"))
        self.timeout.start(50_000)
        QTimer.singleShot(700, self.begin)

    def begin(self):
        if self.done:
            return
        try:
            self.region = scene_region(self.scene)
            self.report["region_physical"] = asdict(self.region)
            self.report["qt_device_pixel_ratio"] = self.scene.devicePixelRatioF()
            self.stage = "first"
            self.phase_started = time.monotonic()
            self.pipeline.start(self.region, interval_ms=250, device=self.device)
        except Exception:
            self.fail(traceback.format_exc())

    def on_stats(self, stats):
        self.stats = dict(stats)

    def on_lines(self, lines):
        self.last_lines = list(lines)
        if self.done:
            return
        expected = {"first": "northern gate", "changed": "key near",
                    "restarted": "journey begins"}.get(self.stage)
        if expected is None:
            return
        match = next((line for line in lines if expected in line.source.lower()), None)
        if match is None or not re.search(r"[\u3400-\u9fff]", match.text):
            return
        old = {"changed": "northern gate", "restarted": "key near"}.get(self.stage)
        if old and any(old in line.source.lower() for line in lines):
            self.fail("Old scene text leaked into the new OCR result")
            return
        phase = self.stage
        self.stage = "settling"
        elapsed_ms = round((time.monotonic() - self.phase_started) * 1000, 1)
        snapshot = [asdict(line) for line in lines]
        # stats is emitted immediately after lines in the GUI mailbox.
        QTimer.singleShot(70, lambda: self.record_phase(phase, elapsed_ms, snapshot))

    def record_phase(self, phase, elapsed_ms, lines):
        if self.done:
            return
        self.report["phases"].append({"name": phase, "visible_translation_ms": elapsed_ms,
                                      "lines": lines, "pipeline_stats": dict(self.stats)})
        if any(self.stats.get(stage + "_device") != self.device for stage in ("ocr", "translate")):
            self.fail("Not running both engines on the requested device")
            return
        if phase == "first":
            self.report["checks"]["real_capture_ocr_translation"] = True
            self.scene.page = 1
            self.scene.update()
            self.phase_started = time.monotonic()
            self.stage = "changed"
        elif phase == "changed":
            self.report["checks"]["new_text_replaces_old_text"] = True
            self.stage = "paused"
            self.pipeline.stop()
            self.report["checks"]["pause_clears_immediately"] = self.last_lines == []
            if self.last_lines:
                self.fail("Pause failed to clear visible lines immediately")
                return
            QTimer.singleShot(700, self.restart)
        elif phase == "restarted":
            self.report["checks"]["restart_uses_new_scene"] = True
            self.report["success"] = True
            self.finish()

    def restart(self):
        if self.done:
            return
        self.report["checks"]["pause_rejects_inflight_results"] = self.last_lines == []
        if self.last_lines:
            self.fail("A stale result appeared after pause")
            return
        self.scene.page = 2
        self.scene.update()
        # Let the paint event complete before starting the next session.
        QTimer.singleShot(200, self.start_again)

    def start_again(self):
        if self.done:
            return
        self.stage = "restarted"
        self.phase_started = time.monotonic()
        self.pipeline.start(self.region, interval_ms=250, device=self.device)

    def fail(self, message):
        if self.done:
            return
        self.report["error"] = str(message)
        self.report["stage_at_failure"] = self.stage
        self.report["last_lines"] = [asdict(line) for line in self.last_lines]
        self.report["last_stats"] = dict(self.stats)
        self.finish()

    def finish(self):
        if self.done:
            return
        self.done = True
        self.timeout.stop()
        self.report["total_ms"] = round((time.monotonic() - self.started) * 1000, 1)
        self.pipeline.stop()
        self.scene.close()
        self.app.quit()


def main() -> int:
    enable_dpi_awareness()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    verification = Verification(app)
    try:
        app.exec()
    finally:
        verification.pipeline.shutdown()
        stopped = not any(thread.is_alive() for thread in verification.pipeline._threads)
        verification.report["checks"]["all_workers_stopped"] = stopped
        verification.report["success"] = bool(verification.report["success"] and stopped)
        filename = "pipeline-gpu.json" if verification.device == "cuda" else "pipeline-verification.json"
        report_path = ROOT / "artifacts" / filename
        report_path.parent.mkdir(exist_ok=True)
        report_path.write_text(json.dumps(verification.report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(verification.report, ensure_ascii=True, indent=2))
    return 0 if verification.report["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
