"""End-to-end SRT verification on a generated Qt display; no actual desktop input."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QFontDatabase, QImage
from PySide6.QtWidgets import QApplication

from linguaglass.app import MainWindow
from linguaglass.devices import Inventory
from linguaglass.displays import DisplayMixin


INTRO = "Open the door to continue."
OUTRO = "Close the door."


def verify():
    qt = QApplication.instance() or QApplication(["verify"])
    assert qt.platformName() == "offscreen"
    qt.setStyle("Fusion")
    for font in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf"):
        path = Path(os.getenv("WINDIR", "")) / "Fonts" / font
        if path.is_file():
            QFontDatabase.addApplicationFont(str(path))

    with (TemporaryDirectory() as temp,
          patch.object(DisplayMixin, "physical_rect", lambda w: w.current_screen().geometry().getRect()),
          patch("linguaglass.windows.make_clickthrough"),
          patch("linguaglass.windows.exclude_from_capture", return_value=True),
          patch("linguaglass.app.exclude_from_capture", return_value=True)):
        path = Path(temp) / "Example.srt"
        path.write_text(f"1\n00:00:00,000 --> 00:00:06,000\n{INTRO}\n\n"
                        f"2\n00:00:10,000 --> 00:00:15,000\n{OUTRO}\n", encoding="utf8")
        prefs = QSettings(str(Path(temp)/"test.ini"), QSettings.IniFormat)
        prefs.setValue("performance/mode", "cpu")
        prefs.setValue("performance/threads", 2)
        w = MainWindow(settings=prefs, inventory=Inventory(), auto_tune=False, register_hotkeys=False)
        attempts = []
        errors = []

        def no_capture(*_):
            attempts.append(True)
            raise RuntimeError("Unexpected frame access")

        w.pipeline._capture_factory = no_capture
        w.pipeline._ocr_factory = no_capture
        w.pipeline.error.connect(errors.append)
        w.overlay.setAttribute(Qt.WA_DontShowOnScreen, True)
        w.setAttribute(Qt.WA_DontShowOnScreen, True)

        def await_state(check, name):
            until = monotonic()+35
            while monotonic() < until:
                qt.processEvents()
                if errors or attempts:
                    raise RuntimeError(f"Unexpected pipeline state on {name} {errors} {len(attempts)}")
                if check():
                    return
                sleep(.012)
            raise RuntimeError(f"Timeout on {name} {w.notice.text()} {w.overlay.lines}")

        def ready(source, expected):
            return (len(w.overlay.placed) == 1 and w.overlay.placed[0][0].source == source
                    and expected in w.overlay.placed[0][0].text.lower())

        def pixels():
            # QImage from this test's QWidget only. Do not call any display API.
            image = w.overlay.grab().toImage().convertToFormat(QImage.Format_RGBA8888)
            alpha = np.frombuffer(image.constBits(), np.uint8).reshape(-1, 4)[:, 3]
            assert 0 < np.count_nonzero(alpha) < alpha.size * .3
            return int(np.count_nonzero(alpha))

        try:
            w.show()
            qt.processEvents()
            w.video_button.click()
            dialog = w.video_dialog
            dialog.tabs.button(1).click()
            track = dialog.track
            track.load_file(path)
            await_state(lambda: track.loaded and w.video_options.external == "track", "file import")
            assert not w.running
            track.toggle.click()
            assert w.running
            track.toggle.click()
            assert not track._timer.isActive()
            dialog.close()
            w.hide()  # Simulate switching to the player so the control panel doesn't mask the overlay.
            await_state(lambda: ready(INTRO, "门"), "first translation")
            report = {"first": w.overlay.lines[0].text, "pixels": pixels()}

            def prefetched():
                with w.pipeline._lock:
                    return bool(w.pipeline._cache.get(OUTRO))

            await_state(prefetched, "prefetch")
            report["prefetched"] = True
            track.progress.setValue(7200)
            await_state(lambda: not w.overlay.lines and not w.overlay.placed, "subtitle gap")
            track.progress.setValue(11000)
            await_state(lambda: ready(OUTRO, "门"), "seek")
            report["second"] = w.overlay.lines[0].text
            assert w.pip.lines and w.pip.lines[-1].text == report["second"]
            track.progress.setValue(500)
            await_state(lambda: ready(INTRO, "门"), "reverse seek")

            w.target_combo.setCurrentIndex(w.target_combo.findData("fr"))
            assert w.language_pair == ("en", "fr")
            await_state(lambda: ready(INTRO, "porte"), "language change while paused")
            report["french"] = w.overlay.lines[0].text
            report["french_pixels"] = pixels()
            assert track.position() == 500 and not track._timer.isActive()
            w.target_combo.setCurrentIndex(w.target_combo.findData("zh"))
            await_state(lambda: ready(INTRO, "门"), "return to Chinese")
            w.stop()
            assert not w.overlay.lines and not w.running
            track.unload()
            assert not w.video_options.external
            assert not attempts and not errors
            report.update(passed=True, capture_or_ocr_calls=len(attempts), paused_position_ms=500,
                          source="synthetic SRT", device="CPU", platform=qt.platformName())
            return report
        finally:
            w.close()
            qt.processEvents()


if __name__ == "__main__":
    print(json.dumps(verify(), ensure_ascii=False, indent=2))
