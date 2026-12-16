"""Full application smoke test, using only our own DemoScene as input.

No OS input is injected. No user desktop images are saved. The capture region
is set through MainWindow.accept_region and the app's normal controls are used.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
import time
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np
from PySide6.QtCore import QObject, QPoint, QRectF, QSettings, QTemporaryDir, QTimer, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from linguaglass.app import MainWindow, STYLE
from linguaglass import native
from linguaglass.devices import CPU, discover, inventory_from
from linguaglass.types import Box, TranslatedLine
from linguaglass.windows import DemoScene


def affinity(widget) -> int:
    api = native._user32()
    value = wintypes.DWORD()
    if not api.GetWindowDisplayAffinity(int(widget.winId()), ctypes.byref(value)):
        return -1
    return value.value


def transparent_for_input(widget) -> bool:
    api = native._user32()
    getter = getattr(api, "GetWindowLongPtrW", api.GetWindowLongW)
    getter.argtypes = [wintypes.HWND, ctypes.c_int]
    getter.restype = ctypes.c_ssize_t
    flags = getter(int(widget.winId()), native.GWL_EXSTYLE)
    return bool(flags & native.WS_EX_TRANSPARENT and flags & native.WS_EX_NOACTIVATE)


def own_widget_pixels(widget) -> np.ndarray:
    # QWidget.grab invokes its own paint path; it is not a desktop screenshot.
    image = widget.grab().toImage().convertToFormat(QImage.Format_RGBA8888)
    raw = np.frombuffer(image.bits(), dtype=np.uint8).reshape(image.height(), image.bytesPerLine())
    return raw[:, :image.width() * 4].reshape(image.height(), image.width(), 4).copy()


class Verification(QObject):
    def __init__(self, app, gpu):
        super().__init__()
        self.app = app
        self.started = time.monotonic()
        self.done = False
        self.received = False
        self.report = {
            "timestamp": datetime.now(timezone(timedelta(hours=8))).isoformat(),
            "success": False,
            "capture_source": "Only our own DemoScene client rectangle",
            "screenshots_saved": False,
            "checks": {},
        }
        inventory = inventory_from(discover())
        self.gpu = gpu
        self.expected_devices = {}
        self.prefs = QTemporaryDir()
        prefs = QSettings(self.prefs.filePath("test.ini"), QSettings.IniFormat)
        # Isolate settings even during construction, before any control emits a change.
        with patch("linguaglass.app.QSettings", return_value=prefs):
            self.window = MainWindow(inventory=inventory)
        for stage in ("ocr", "translate"):
            choices = inventory.choices(stage)
            self.expected_devices[stage] = choices[0] if gpu and choices else CPU
        self.report["selected_devices"] = {
            stage: device.label for stage, device in self.expected_devices.items()
        }
        self.window.pipeline.error.connect(self.fail)
        self.window.pipeline.lines_ready.connect(self.on_lines)
        self.window.show()
        self.scene = DemoScene()
        self.scene.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.scene.setFixedSize(850, 480)
        area = app.primaryScreen().availableGeometry()
        self.scene.move(area.center().x() - 425, area.center().y() - 240)
        self.scene.show()
        self.scene.raise_()
        self.scene.activateWindow()
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(lambda: self.fail("50-second application integration timeout"))
        self.timeout.start(50_000)
        QTimer.singleShot(700, self.start)

    def check(self, key, value):
        self.report["checks"][key] = bool(value)
        if not value:
            raise AssertionError(key)

    def start(self):
        if self.done:
            return
        try:
            if self.gpu and all(d == CPU for d in self.expected_devices.values()):
                raise RuntimeError("No GPU available for either stage")
            for stage, device in self.expected_devices.items():
                combo = self.window.device_combos[stage]
                choice = combo.findData(device.key)
                if choice < 0:
                    raise RuntimeError(f"Missing {stage} option for {device.label}")
                combo.setCurrentIndex(choice)
            screen = self.scene.screen()
            for index in range(self.window.screen_combo.count()):
                if self.window.screen_combo.itemData(index) == screen:
                    self.window.screen_combo.setCurrentIndex(index)
                    break
            logical = screen.geometry()
            origin = self.scene.mapToGlobal(QPoint(0, 0))
            self.scene_origin = origin - logical.topLeft()
            rect = QRectF(origin.x() - logical.x(), origin.y() - logical.y(),
                          self.scene.width(), self.scene.height())
            self.window.accept_region(rect)
            physical = native.monitor_rect(screen.name())
            sx, sy = physical[2] / logical.width(), physical[3] / logical.height()
            expected = {"left": round(physical[0] + rect.x() * sx),
                        "top": round(physical[1] + rect.y() * sy),
                        "width": round(rect.width() * sx), "height": round(rect.height() * sy)}
            self.report["region_physical"] = asdict(self.window.region)
            self.report["device_pixel_ratio"] = self.scene.devicePixelRatioF()
            self.check("region_is_exact_owned_scene", asdict(self.window.region) == expected)
            self.scene.raise_()
            if "--generated-scene" in sys.argv:
                # Exercise rendering and native window flags even when another
                # foreground application moves over the demo during model load.
                frame = own_widget_pixels(self.scene)[:, :, 2::-1].copy()

                class SceneCapture:
                    def grab(self, region):
                        return frame

                    def close(self):
                        pass

                self.window.pipeline._capture_factory = SceneCapture
                self.report["capture_source"] = "Qt rendering of our DemoScene only (no desktop capture)"
            self.window.toggle()
            self.check("main_window_started_pipeline", self.window.running and self.window.pipeline.running)
            self.check("control_capture_excluded", affinity(self.window) == 0x11)
            self.check("overlay_capture_excluded", affinity(self.window.overlay) == 0x11)
            self.check("pip_capture_excluded_before_show", affinity(self.window.pip) == 0x11)
            self.check("overlay_is_clickthrough", transparent_for_input(self.window.overlay))
        except Exception:
            self.fail(traceback.format_exc())

    def on_lines(self, lines):
        if self.done or self.received:
            return
        matching = next((line for line in lines if "northern gate" in line.source.lower()
                         and re.search(r"[\u3400-\u9fff]", line.text)), None)
        if matching is None:
            return
        self.received = True
        self.gate = matching
        self.report["first_translated_output_ms"] = round((time.monotonic() - self.started) * 1000, 1)
        self.report["translations"] = [asdict(line) for line in lines if line.text]
        QTimer.singleShot(100, self.verify_rendering)

    def verify_placement(self):
        """Switch an existing OCR result without waiting for another frame."""
        w = self.window
        combo = w.placement_combo
        initial_index = combo.currentIndex()
        saved = w.settings.value("placement")
        ratio = self.scene.devicePixelRatioF()
        raw = self.gate.box
        expected = Box(self.scene_origin.x() + raw.x / ratio,
                       self.scene_origin.y() + raw.y / ratio, raw.w / ratio, raw.h / ratio)

        def select(mode):
            index = combo.findData(mode)
            self.check(f"{mode}_control_available", index >= 0)
            combo.setCurrentIndex(index)
            self.check(f"{mode}_applied_live", w.running and w.overlay.placement == mode)
            return next((line, box) for line, box in w.overlay.placed
                        if line.source == self.gate.source and line.text == self.gate.text)

        def alpha_inside(pixels, box):
            # Ignore the one-pixel antialiasing fringe around fractional edges.
            scale = w.overlay.devicePixelRatioF()
            return pixels[round(box.y * scale) + 2:round(box.bottom * scale) - 2,
                          round(box.x * scale) + 2:round(box.right * scale) - 2, 3]

        try:
            line, cover = select("replace")
            self.check("actual_ocr_mapped_to_scene", all(
                abs(getattr(line.box, key) - getattr(expected, key)) <= 0.5
                for key in ("x", "y", "w", "h")))
            self.check("replace_exactly_covers_source", cover == line.box)
            overlay = own_widget_pixels(w.overlay)
            self.check("replace_masks_original_ink", np.mean(alpha_inside(overlay, cover) > 165) > .90)
            same, side = select("beside")
            self.check("beside_keeps_ocr_anchor", same == line)
            self.check("beside_same_row", abs((side.y + side.h / 2) - (cover.y + cover.h / 2)) < .01)
            self.check("beside_touches_source", 0 <= max(side.x - cover.right, cover.x - side.right) <= 8)
            switched = own_widget_pixels(w.overlay)
            self.check("beside_clears_source", not np.any(alpha_inside(switched, cover)))
            self.check("beside_draws_next_to_source", np.count_nonzero(alpha_inside(switched, side)) > 100)
            self.report["gate_positions_logical"] = {"replace": asdict(cover), "beside": asdict(side)}
            self.check("replace_restored_immediately", select("replace")[1] == cover)
            return overlay
        finally:
            combo.setCurrentIndex(initial_index)
            if saved is None:
                w.settings.remove("placement")
            else:
                w.settings.setValue("placement", saved)
            w.settings.sync()

    def verify_rendering(self):
        if self.done:
            return
        try:
            w = self.window
            self.check("overlay_placed_real_translations", bool(w.overlay.placed))
            self.check("history_contains_real_translation", "northern gate" in w.history.toPlainText())
            self.report["display_count"] = w.count_metric.text()
            for stage, key, widget in (("ocr", "ocr_device_active", w.ocr_metric),
                                       ("translate", "translation_device_active", w.translate_metric)):
                expected = self.expected_devices[stage]
                label = "CPU" if expected == CPU else "GPU"
                self.check(key, label in widget.text() and w.selected_devices().for_stage(stage) == expected)
            self.check("no_device_fallback", not w._fallback_notice)
            self.report["device_info"] = w.device_detail.text()
            overlay = self.verify_placement()
            self.check("overlay_background_alpha_zero", overlay[0, 0, 3] == 0)
            self.check("overlay_has_visible_ink", np.count_nonzero(overlay[:, :, 3]) > 100)
            w.pip_mode.setCurrentIndex(0)
            w.pip_enabled.setChecked(True)
            w.pip_lock.setChecked(True)
            self.check("pip_opened_via_control", w.pip.isVisible())
            self.check("pip_transparent_mode", w.pip.transparent)
            self.check("pip_locked_via_control", w.pip.locked and transparent_for_input(w.pip))
            self.check("pip_capture_excluded_after_show", affinity(w.pip) == 0x11)
            baseline_lines = list(w.pip.lines)
            baseline = own_widget_pixels(w.pip)
            self.check("pip_background_alpha_zero", baseline[0, 0, 3] == 0)
            self.check("pip_has_visible_ink", np.count_nonzero(baseline[:, :, 3]) > 100)
            self.report["pip_transparent_fraction"] = float(np.mean(baseline[:, :, 3] == 0))
            w.pip.lines = [TranslatedLine("Pending source", "", Box(10, 10, 100, 20))] + baseline_lines
            with_pending = own_widget_pixels(w.pip)
            self.check("pending_text_does_not_add_pip_rows", np.array_equal(baseline, with_pending))
            w.pip.lines = baseline_lines
            w.toggle()
            self.check("normal_toggle_stops_pipeline", not w.running and not w.pipeline.running)
            self.check("stop_clears_overlay_and_pip", not w.overlay.lines and not w.pip.lines)
            self.check("stop_hides_overlay", not w.overlay.isVisible())
            QTimer.singleShot(400, self.finish_success)
        except Exception:
            self.fail(traceback.format_exc())

    def finish_success(self):
        if self.done:
            return
        try:
            self.check("stop_rejects_late_app_results", not self.window.overlay.lines and not self.window.pip.lines)
            self.report["success"] = True
            self.finish()
        except Exception:
            self.fail(traceback.format_exc())

    def fail(self, message):
        if self.done:
            return
        self.report["error"] = str(message)
        self.report["application_notice"] = self.window.notice.text()
        self.finish()

    def finish(self):
        if self.done:
            return
        self.done = True
        self.timeout.stop()
        self.window.close()
        self.scene.close()
        self.report["checks"]["all_worker_threads_stopped"] = not any(
            thread.is_alive() for thread in self.window.pipeline._threads)
        self.report["checks"]["hotkeys_unregistered"] = not self.window.hotkeys._registered
        self.report["success"] = bool(self.report["success"] and all(self.report["checks"].values()))
        self.report["total_ms"] = round((time.monotonic() - self.started) * 1000, 1)
        self.app.quit()


def main():
    native.enable_dpi_awareness()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    gpu = "--gpu" in sys.argv
    test = Verification(app, gpu)
    app.exec()
    target = ROOT / "artifacts" / ("app-gpu.json" if gpu else "app-verification.json")
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(test.report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(test.report, ensure_ascii=True, indent=2))
    return 0 if test.report["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
