"""Start the native app before opening a private Chromium fixture. Never read desktop pixels."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch

import numpy as np
from PIL import Image
from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from verify_scroll import ROWS, ROOT


def render(base, width, height, pixels, rows, *, dark=False):
    paths = [Path(os.environ[key]) / app for key in ("ProgramFiles", "ProgramFiles(x86)") if key in os.environ
             for app in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe")]
    browser = next(path for path in paths if path.is_file())
    document = base / "page.html"
    palette = "background:#202124;color:#e8eaed" if dark else "background:#fff;color:#21262d"
    document.write_text(f"""<!doctype html><meta charset="utf-8"><style>
        body {{{palette};font:{pixels}px/1.65 Arial;margin:12vh auto;width:68%;}}
        </style>""" + "".join(f"<div>{line}</div>" for line in rows), encoding="utf8")
    target = base / f"page-{pixels}.png"
    subprocess.run([str(browser), "--headless", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                    "--disable-background-networking", "--disable-default-apps", "--disable-component-update",
                    "--disable-sync", "--host-resolver-rules=MAP * ~NOTFOUND", "--force-device-scale-factor=1",
                    f"--window-size={width},{height}", f"--user-data-dir={base / 'profile'}",
                    f"--screenshot={target}", document.as_uri()],
                   creationflags=subprocess.CREATE_NO_WINDOW, timeout=30, check=True, capture_output=True)
    with Image.open(target) as image:
        assert image.size == (width, height)
        return np.asarray(image.convert("RGB"))[:, :, ::-1].copy()


def verify(options, base, report):
    # The native device probe runs a child Python interpreter too.
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    sys.dont_write_bytecode = True
    sys.path.insert(0, str((options.baseline or ROOT).resolve()))
    from linguaglass import app
    app.enable_dpi_awareness()
    qt = QApplication([])
    qt.setStyle("Fusion")
    qt.setStyleSheet(app.STYLE)
    app.apply_palette(qt)
    settings = QSettings(str(base / "local.ini"), QSettings.IniFormat)
    if not options.cpu:
        current = QSettings("LinguaGlass", "LinguaGlass")
        for key in ("devices/ocr", "devices/translate", "performance/results", "performance/mode"):
            if current.contains(key):
                settings.setValue(key, current.value(key))
    else:
        settings.setValue("performance/mode", "cpu")
    for key, value in {"interval_ms": 33, "performance/threads": 4, "placement": "replace",
                       "font_size": 28, "language/source": "en", "language/target": "zh"}.items():
        settings.setValue(key, value)
    with patch.object(app, "QSettings", return_value=settings), patch.object(app.GlobalHotkeys, "start", return_value=[]):
        w = app.MainWindow(auto_tune=False)
    w.overlay.setAttribute(Qt.WA_DontShowOnScreen, True)
    width, height = w.region.width, w.region.height
    report.update(width=width, height=height, scaling=w.display_scale(), pages=[])
    errors, stats = [], []
    w.pipeline.error.connect(errors.append)
    w.pipeline.stats_ready.connect(stats.append)

    class Capture:
        image = np.full((height, width, 3), 236, np.uint8)

        def grab(self, rect):
            assert (rect["width"], rect["height"]) == (width, height)
            return self.image

        def close(self):
            pass

    w.pipeline._capture_factory = Capture

    def wait(condition, seconds):
        end = monotonic() + seconds
        while monotonic() < end:
            qt.processEvents()
            if errors or not w.running:
                raise RuntimeError(errors or w.notice.text())
            if condition():
                return True
            sleep(.008)
        return False

    try:
        pages = [(pixels, rows, render(base, width, height, pixels, rows, dark=options.dark))
                 for pixels, rows in [(24, ROWS[:1]), (32, ROWS[1:13]), (24, ROWS[13:])]]
        w.start_button.click()
        if options.early:
            assert wait(lambda: w.pipeline._frame is not None, 50), w.notice.text()
        else:
            assert wait(lambda: bool(stats), 65), w.notice.text()
            report.update(empty_state=w.state_label.text(), empty_notice=w.notice.text())
        for pixels, rows, frame in pages:
            stats.clear()
            start = monotonic()
            Capture.image = frame
            def translated():
                return [line for line, box in w.overlay.placed if any(
                    row[:10].lower() in line.source.lower() for row in rows)
                    and any("\u4e00" <= c <= "\u9fff" for c in line.text)]
            ready = wait(lambda: len(translated()) >= len(rows), 60 if options.early and not report["pages"] else 15)
            data = stats[-1] if stats else {}
            overlay = w.overlay.grab().toImage().convertToFormat(QImage.Format_RGBA8888)
            visible = np.frombuffer(overlay.bits(), np.uint8)[3::4].any()
            report["pages"].append(dict(font=pixels, expected=len(rows), chinese=len(translated()),
                                        translated=[row.text for row in translated()],
                                        ocr=data.get("ocr_device"), translation=data.get("translate_device"),
                                        state=w.state_label.text(), overlay_pixels=bool(visible),
                                        elapsed_ms=round((monotonic()-start)*1000), passed=ready and bool(visible)))
        report["passed"] = all(item["passed"] for item in report["pages"]) and (
            options.early or options.baseline is not None or report["empty_state"] == "等待原文")
    finally:
        w.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--cpu", action="store_true")
    parser.add_argument("--early", action="store_true", help="Switch to the page during engine startup")
    parser.add_argument("--dark", action="store_true")
    args = parser.parse_args()
    result = {"passed": False}
    with TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        try:
            verify(args, Path(temp), result)
        finally:
            label = ("before" if args.baseline else "after") + ("-cpu" if args.cpu else "")
            label += ("-dark" if args.dark else "") + ("-early" if args.early else "")
            (ROOT / "artifacts").mkdir(exist_ok=True)
            report = ROOT / "artifacts" / f"webpage-{label}.json"
            report.write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf8")
            print(report.read_text("utf8"))
    sys.exit(0 if result["passed"] else 1)
