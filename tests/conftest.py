import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import pytest
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QCoreApplication, QEvent


@pytest.fixture(scope="session", autouse=True)
def qt_application():
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def release_closed_windows(qt_application):
    """Don't reapply the whole app's theme to every previous offscreen window."""
    yield
    for window in qt_application.topLevelWidgets():
        if getattr(window, "_closing", False) is True:
            window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
