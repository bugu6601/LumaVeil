"""Run generated English prompts through real OCR, CPU translation and both live views."""
from pathlib import Path
from time import monotonic, sleep
from tempfile import TemporaryDirectory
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
from linguaglass.native import enable_dpi_awareness
from linguaglass.translation import LocalTranslator


def exercise(app, folder, report):
    prefs = QSettings(str(Path(folder) / "temporary.ini"), QSettings.IniFormat)
    prefs.setValue("performance/mode", "cpu")
    prefs.setValue("performance/threads", 2)
    w = MainWindow(settings=prefs, inventory=Inventory(), register_hotkeys=False, auto_tune=False)
    w.setAttribute(Qt.WA_DontShowOnScreen)
    w.overlay.setAttribute(Qt.WA_DontShowOnScreen)
    w.show()
    app.processEvents()
    errors = []
    batches = []
    observe = LocalTranslator.translate

    def track(engine, texts):
        batches.append(list(texts))
        return observe(engine, texts)

    try:
        w.pipeline.error.connect(errors.append)
        size = w.region.width, w.region.height
        report["size"] = size
        img = Image.new("RGB", size, "#17263a")
        draw = ImageDraw.Draw(img)
        font = subtitle_font()
        for y, text in [(60, "Default browser"), (114, "Edge"), (238, "Open in Microsoft Edge"),
                        (350, "Google Chrome"), (455, "FYI: Remember to save your work."),
                        (560, "Touch grass"), (675, "Some content won't load in Google Chrome.")]:
            draw.text((70, y), text, fill="white", font=font, anchor="lm")
        pixels = np.asarray(img)[:, :, ::-1].copy()

        class Fixture:
            def grab(self, _):
                return pixels
            def close(self):
                pass

        def wait(key, valid):
            start = monotonic()
            while monotonic() - start < 40:
                app.processEvents()
                assert w.running and not errors, (w.notice.text(), errors)
                actual = {item.source: item.text for item, _ in w.overlay.placed if item.text}
                if valid(actual):
                    assert actual.items() <= {(item.source, item.text) for item in w.pip.lines}
                    report[key] = actual
                    return
                sleep(.02)
            raise RuntimeError((key, actual, w.history.toPlainText()))

        w.pipeline._capture_factory = Fixture
        with patch.object(LocalTranslator, "translate", track):
            w.start_button.click()
            wait("off", lambda d: "Edge" in d and len(d) >= 7)
            assert report["off"]["Open in Microsoft Edge"] == "在微软 Edge 浏览器中打开"
            assert report["off"]["Google Chrome"] == "谷歌浏览器"
            assert "供你参考：记得保存当前的工作内容。" in report["off"].values()
            assert "少上点网，出去走走吧" in report["off"].values()
            assert any("谷歌浏览器" in v and len(v) > 8 for v in report["off"].values())
            count = len(batches)
            for enabled in (True, False):
                w.glass_shortcut.click()
                app.processEvents()
                assert w.glass_enabled == enabled and w.glass_switch.isChecked() == enabled
                assert w.running and not errors and len(batches) == count
                assert {item.source: item.text for item, _ in w.overlay.placed if item.text} == report["off"]
                assert report["off"].items() <= {(item.source, item.text) for item in w.pip.lines}
            report["glass_live_switch"] = True
            w.context_switch.click()
            wait("on", lambda d: d.get("Edge") == "微软 Edge 浏览器")
            w.context_switch.click()
            wait("back_off", lambda d: d.get("Edge") == report["off"]["Edge"])
            assert count == len(batches), batches
            report["calls"] = batches
            report["passed"] = True
    finally:
        w.close()


if __name__ == "__main__":
    enable_dpi_awareness()
    application = QApplication([])
    application.setQuitOnLastWindowClosed(False)
    output = dict(passed=False)
    try:
        with TemporaryDirectory() as folder:
            exercise(application, folder, output)
    finally:
        path = ROOT / "artifacts/AB-daily-live.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf8")
        print(output)

