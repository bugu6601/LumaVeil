"""Reproduce PySide screen-wrapper lifetime changes in an isolated offscreen app."""
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("case", ["startup", "groups", "replace", "replace_crop"])
def test_screen_survives_disposed_windows(case):
    # Deliberately invalidating a QScreen wrapper in the main test interpreter
    # could invalidate every other test's QApplication-wide screen references.
    script = Path(__file__).resolve()
    child = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(script), case],
        cwd=script.parents[1], env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True, timeout=45, encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert child.returncode == 0, f"{case} exit {child.returncode}\n{child.stdout}\n{child.stderr}"


def _exercise(case):
    from PySide6.QtCore import QEvent, QRectF
    from PySide6.QtWidgets import QApplication, QDialog
    from shiboken6 import getCppPointer, isValid

    from linguaglass import app, displays, maintenance
    from linguaglass.devices import Inventory
    from linguaglass.types import CaptureRegion

    qt = QApplication([])
    assert qt.platformName() == "offscreen"
    qt.setQuitOnLastWindowClosed(False)
    bounds = qt.primaryScreen().geometry().getRect()
    app.MainWindow.physical_rect = lambda _: bounds
    displays.monitor_rotation = lambda _: 0
    app.set_titlebar_dark = lambda *_: True
    app.exclude_from_capture = lambda *_: True
    # No preferences, global shortcuts, physical capture, OCR or driver probe.
    prefs = SimpleNamespace(value=lambda key, default, **kw: default, contains=lambda key: False,
                            setValue=lambda *_: None, remove=lambda *_: None)
    devices = Inventory()
    if case == "startup":
        # Only stub the worker result. The real dialog, QThread, exec() and
        # delayed deletion must follow exactly the order in the application.
        check = {"name": "CPU", "status": "ok", "message": "ok"}
        maintenance._ready = lambda: None
        maintenance.inspect_machine = lambda *a, **kw: ({"passed": True, "checks": [check]}, devices)
        report, devices = maintenance.show_health()
        assert report["passed"]

    window = app.MainWindow(settings=prefs, auto_tune=False, register_hotkeys=False,
                            checked_inventory=devices)
    window.overlay.activate = Mock(return_value=True)
    window.pipeline.start = Mock()
    window.pipeline.stop = Mock(wraps=window.pipeline.stop)

    def dispose_pending():
        qt.processEvents()
        qt.sendPostedEvents(None, QEvent.DeferredDelete)
        qt.processEvents()

    try:
        window.show()
        initial = window.current_screen()
        dispose_pending()
        assert isValid(initial) and window.current_screen() is initial
        assert window.region == CaptureRegion(*bounds)
        if case == "replace_crop":
            window.accept_region(QRectF(31, 49, 320, 180))
            assert window.region == CaptureRegion(31, 49, 320, 180)
        expected = window.region
        window.start_button.click()
        assert window.running, window.notice.text()
        window.pipeline.start.assert_called_once()
        if case == "startup":
            return

        if case == "groups":
            window.edit_groups()
            editor = window.group_editor
            editor.reject()
            dispose_pending()
            assert isValid(initial)
        else:
            # Reproduce a transient widget taking ownership of the Python
            # wrapper without replacing the underlying native Qt screen.
            pointer = getCppPointer(initial)[0]
            transient = QDialog(window)
            assert transient.screen() is initial
            transient.deleteLater()
            dispose_pending()
            assert not isValid(initial)
            assert getCppPointer(qt.primaryScreen())[0] == pointer

        qt.sendEvent(window, QEvent(QEvent.ActivationChange))
        current = qt.primaryScreen()
        current.geometryChanged.emit(current.geometry())
        dispose_pending()
        assert window.running, window.notice.text()
        assert window._display.screen is qt.primaryScreen()
        assert window.region == expected and window.check_display_before_start()
        window.pipeline.stop.assert_not_called()
        window.pipeline.start.assert_called_once()
    finally:
        window.close()


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    _exercise(sys.argv[1])
