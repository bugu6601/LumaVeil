"""Live correction check with generated pixels, CPU models and a disposable user profile."""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch
import json
import sys

import numpy as np
from PIL import Image, ImageDraw
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from linguaglass.app import MainWindow
from linguaglass.devices import Inventory
from linguaglass.diagnostics import subtitle_font
from linguaglass.glossary import TermEditor
from linguaglass.native import enable_dpi_awareness
from linguaglass.translation import LocalTranslator


def verify(app, filename, result):
    def create():
        prefs = QSettings(filename, QSettings.IniFormat)
        prefs.setValue("performance/mode", "cpu")
        prefs.setValue("performance/threads", 2)
        window = MainWindow(settings=prefs, inventory=Inventory(), register_hotkeys=False, auto_tune=False)
        window.overlay.setAttribute(Qt.WA_DontShowOnScreen)
        window.setAttribute(Qt.WA_DontShowOnScreen)
        window.show()
        app.processEvents()
        return window

    w = create()
    calls = []
    errors = []
    try:
        assert w.region and w._full_screen
        original = w.region
        image = Image.new("RGB", (original.width, original.height), "#132842")
        ImageDraw.Draw(image).text((55, original.height // 2), "Tomb Raider", anchor="lm",
                                   font=subtitle_font(), fill="white")
        frame = np.asarray(image)[:, :, ::-1].copy()

        class Capture:
            def grab(self, rect):
                return frame

            def close(self):
                pass

        def wait_for(name, matches):
            start = monotonic()
            while monotonic() - start < 45:
                app.processEvents()
                assert not errors and w.running, (errors, w.notice.text())
                rows = [item.text for item, _ in w.overlay.placed if item.text]
                pip_rows = [item.text for item in w.pip.lines if item.text]
                if len(rows) == 1 and matches(rows[0]) and rows == pip_rows:
                    result[name] = dict(text=rows[0], model_calls=len(calls))
                    return
                sleep(.01)
            raise RuntimeError((name, rows, pip_rows, w.history.toPlainText()))

        real_translate = LocalTranslator.translate
        real_open = TermEditor.open

        def observe(self, texts):
            calls.append(list(texts))
            return real_translate(self, texts)

        def open_hidden(editor):
            editor.setAttribute(Qt.WA_DontShowOnScreen)
            real_open(editor)

        w.pipeline._capture_factory = Capture
        w.pipeline.error.connect(errors.append)
        with patch.object(LocalTranslator, "translate", observe), patch.object(TermEditor, "open", open_hidden):
            w.start_button.click()
            wait_for("builtin", lambda value: value == "古墓丽影")
            page = w.glossary_page
            assert not page.terms and not page.model.rowCount()
            row = w.history.document().lastBlock().userData().term
            page.correct(row)
            editor = page.editor
            assert editor.source_edit.isReadOnly() and editor.target_edit.text() == "古墓丽影"
            custom = "我的古墓丽影"
            editor.target_edit.setText(custom)
            editor.save_button.click()
            wait_for("corrected", lambda value: value == custom)
            assert custom in w.history.toPlainText() and not calls
            entries = page.terms.copy()
            assert page.commit({k: t for k, t in entries.items() if k != row.key})
            wait_for("deleted_reverts_to_default", lambda value: value == "古墓丽影")
            assert not page.terms and not page.model.rowCount()
            assert page.commit(entries)
            wait_for("reapplied", lambda value: value == custom)
            assert not calls
            w.start_button.click()
    finally:
        w.close()
    w = create()
    try:
        assert w.glossary_page.terms[row.key].target == custom
        result["reopened"] = True
    finally:
        w.close()


if __name__ == "__main__":
    enable_dpi_awareness()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    output = {"passed": False}
    try:
        with TemporaryDirectory() as folder:
            verify(app, str(Path(folder) / "test.ini"), output)
        output["passed"] = True
    finally:
        text = json.dumps(output, ensure_ascii=False, indent=2)
        (ROOT / "artifacts").mkdir(exist_ok=True)
        (ROOT / "artifacts/AB-glossary.json").write_text(text, "utf8")
        print(text)

