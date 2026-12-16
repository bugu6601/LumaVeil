"""Real Windows UI and CPU models, simulated foreground events and generated pixels only."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import json
import sys

import numpy as np
from mss.exception import ScreenShotError
from PIL import Image, ImageDraw
from PySide6.QtCore import QEvent, QSettings, Qt
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from linguaglass.app import MainWindow
from linguaglass.diagnostics import subtitle_font
from linguaglass.maintenance import show_health
from linguaglass.native import enable_dpi_awareness


def exercise(app, window, output):
    window.overlay.setAttribute(Qt.WA_DontShowOnScreen)
    window.setAttribute(Qt.WA_DontShowOnScreen)
    window.show()
    app.processEvents()
    app.sendPostedEvents(None, QEvent.DeferredDelete)
    app.processEvents()
    original = window.region
    assert original and window._full_screen
    output["size"] = [original.width, original.height]

    def pixels(text, color):
        img = Image.new("RGB", output["size"], color)
        if text:
            ImageDraw.Draw(img).text((55, original.height // 2), text, anchor="lm",
                                     font=subtitle_font(), fill="white")
        return np.asarray(img)[:, :, ::-1].copy()

    page = pixels("Open the door to continue.", "#132842")
    files = pixels("Find the key.", "#433334")
    blank = pixels("", "black")
    source = {"frame": page, "fail": False, "opens": 0, "frames": 0}
    errors = []

    class GeneratedCapture:
        def __init__(self):
            source["opens"] += 1

        def grab(self, rect):
            assert rect == original.as_mss()
            if source["fail"]:
                source["fail"] = False
                raise ScreenShotError("Simulated transient BitBlt failure")
            source["frames"] += 1
            return source["frame"]

        def close(self):
            pass

    window.pipeline._capture_factory = GeneratedCapture
    window.pipeline.error.connect(errors.append)

    def await_state(key, keyword):
        start = monotonic()
        while monotonic() - start < 75:
            app.processEvents()
            if errors or not (window.running or window._resume_after_display):
                raise RuntimeError(window.notice.text())
            data = [line.text for line, box in window.overlay.placed if line.text]
            if (not keyword and not data and window.running) or (keyword and any(keyword in t for t in data)):
                output[key] = {"visible": data, "frame": source["frames"], "opened": source["opens"]}
                return
            sleep(.015)
        raise RuntimeError(key + " did not settle")

    window.start_button.click()
    await_state("initial_webpage", "门")
    app.sendEvent(window, QEvent(QEvent.WindowDeactivate))
    source.update(frame=blank)
    await_state("empty_transition", "")
    source.update(frame=files, fail=True)
    await_state("file_manager", "钥匙")
    assert source["opens"] >= 2
    assert not any("门" in row for row in output["file_manager"]["visible"])
    app.sendEvent(window, QEvent(QEvent.WindowActivate))
    source.update(frame=page)
    await_state("return_to_page", "门")
    app.sendEvent(window, QEvent(QEvent.WindowDeactivate))
    source.update(frame=files)
    # Simulate a single unavailable coordinate lookup. No second notification.
    original_query = window.physical_rect
    try:
        window.physical_rect = lambda: None
        window.on_display_change()
        assert window._resume_after_display
    finally:
        window.physical_rect = original_query
    await_state("closed_page", "钥匙")
    assert window.region == original and not errors
    window.start_button.click()
    window.on_display_change()
    app.processEvents()
    assert not window.running and not window._resume_after_display
    output["manual_pause_kept"] = True
    output["passed"] = True


def main():
    enable_dpi_awareness()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    report, inventory = show_health(unattended=True)
    output = {"passed": False, "checks": len(report["checks"])}
    with TemporaryDirectory() as temp:
        prefs = QSettings(str(Path(temp) / "ui.ini"), QSettings.IniFormat)
        prefs.setValue("performance/mode", "cpu")
        prefs.setValue("performance/threads", 4)
        prefs.setValue("interval_ms", 50)
        window = MainWindow(settings=prefs, checked_inventory=inventory, auto_tune=False,
                            register_hotkeys=False)
        try:
            exercise(app, window, output)
        finally:
            window.close()
            payload = json.dumps(output, ensure_ascii=False, indent=2)
            (ROOT / "artifacts").mkdir(exist_ok=True)
            (ROOT / "artifacts/AB-window-switch.json").write_text(payload, "utf8")
            print(payload)


if __name__ == "__main__":
    main()
