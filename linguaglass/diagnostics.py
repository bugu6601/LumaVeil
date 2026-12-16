"""Offline frozen-build smoke test. Never captures a user's desktop."""
import json
from pathlib import Path
import socket
import time
import traceback


def check_start_flow(window):
    """Verify first click and foreground transitions without acquiring screen pixels."""
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtWidgets import QApplication
    from .types import CaptureRegion

    window.overlay.setAttribute(Qt.WA_DontShowOnScreen)
    starts = []
    window.pipeline.start = lambda region, **kwargs: starts.append(region)
    window.start_button.click()
    full = bool(window.running and window._full_screen and window._display
                and starts == [CaptureRegion(*window._display.physical)])
    if not full:
        return {"default_full_screen": False, "switch": False, "screen_recovery": False}
    previous = window.region
    for _ in range(2):
        QApplication.sendEvent(window, QEvent(QEvent.WindowDeactivate))
        window.on_display_change()
        QApplication.sendEvent(window, QEvent(QEvent.WindowActivate))
    switch = window.running and starts == [previous]
    # Simulate one missed display query, then let the real timer recover.
    original = window._read_display
    try:
        window._read_display = lambda: None
        window.on_display_change()
    finally:
        window._read_display = original
    until = time.monotonic() + 3.
    while window._resume_after_display and time.monotonic() < until:
        QApplication.processEvents()
        time.sleep(.01)
    recovery = window.running and starts == [previous, previous]
    window.stop()
    return {"default_full_screen": full, "switch": switch, "screen_recovery": recovery}


def check_context_flow(window):
    """Exercise the installed terms and the actual switch in the isolated test profile."""
    from .types import Box, OCRLine
    from .languages import DEFAULT_PAIR
    from .daily import DAILY

    rows = [OCRLine(text, Box(32, 20 + 30 * i, 250, 22))
            for i, text in enumerate(("Default browser", "Edge", "Open in Google Chrome"))]
    entries = window.glossary_page.entries(DEFAULT_PAIR)
    switch = window.context_switch
    if switch.isChecked() or not switch.isEnabled():
        return False
    if "daily" in window.missing_resources:
        return not DAILY and "Google Chrome" not in entries and window.pipeline._english_context is None
    off = window.pipeline._english_context.resolve(rows)
    chat = window.pipeline._english_context.resolve([
        OCRLine("FYI: Remember to save your work.", Box(20, 20, 460, 24))])
    if chat != {0: "供你参考：记得保存当前的工作内容。"}:
        return False
    switch.click()
    on = window.pipeline._english_context.resolve(rows)
    switch.click()
    return (DAILY.items() <= entries.items() and "耗时" in switch.text() and
            off == {2: "在谷歌浏览器中打开"} and on == {**off, 1: "微软 Edge 浏览器"}
            and window.pipeline._english_context.resolve(rows) == off)


def subtitle_font():
    """Find the system font even when Windows is installed on another drive."""
    from PIL import ImageFont

    for name in ("arial.ttf", "segoeui.ttf"):
        try:
            return ImageFont.truetype(name, 36)
        except OSError:
            continue
    return ImageFont.load_default(size=36)


def self_test(output):
    result = {"passed": False}
    try:
        def no_network(*args, **kwargs):
            raise RuntimeError("Self-test forbids network access")
        socket.socket.connect = no_network
        import numpy as np
        from PIL import Image, ImageDraw
        from .pipeline import OCRService
        from .translation import LocalTranslator
        picture = Image.new("RGB", (960, 220), (12, 22, 34))
        draw = ImageDraw.Draw(picture)
        font = subtitle_font()
        draw.text((40, 70), "Open the door to continue.", font=font, fill="white")
        start = time.perf_counter()
        ocr = OCRService()
        lines = ocr(np.array(picture)[:, :, ::-1].copy())
        translator = LocalTranslator()
        texts = [line.text for line in lines]
        translations = translator.translate(texts)
        result.update(texts=texts, translations=translations,
                      elapsed_ms=round((time.perf_counter()-start)*1000), network_disabled=True)
        result["passed"] = any("door" in t.lower() for t in texts) and any(
            any("\u4e00" <= c <= "\u9fff" for c in t) for t in translations)
    except Exception:
        result["error"] = traceback.format_exc()
    path = Path(output).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if result["passed"] else 1


def check_page(output, *, cpu=False, grouped=False):
    """Exercise native display selection, startup and painting with generated pixels only."""
    import numpy as np
    from PIL import Image, ImageDraw
    from PySide6.QtCore import QSettings, QTemporaryDir, Qt
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QApplication
    from .app import MainWindow
    from .native import enable_dpi_awareness

    result = {"passed": False}
    window = None
    try:
        enable_dpi_awareness()
        app = QApplication([])
        app.setStyle("Fusion")
        folder = QTemporaryDir()
        if not folder.isValid():
            raise RuntimeError("Cannot create isolated settings")
        prefs = QSettings(folder.filePath("test.ini"), QSettings.IniFormat)
        if grouped:
            from .grouping import GroupPlan
            from .cpu_runtime import available_threads
            cpu = True
            n = available_threads()
            groups = (2, 3, 1) if n >= 6 else (1,) * min(3, n)
            GroupPlan("manual", groups).save(prefs)
            result["requested_groups"] = groups
        for key, value in {"interval_ms": 33, "performance/threads": 4,
                           "performance/mode": "cpu" if cpu else "custom", "font_size": 28}.items():
            prefs.setValue(key, value)
        window = MainWindow(settings=prefs, register_hotkeys=False, auto_tune=False)
        window.overlay.setAttribute(Qt.WA_DontShowOnScreen, True)
        width, height = window.region.width, window.region.height
        result["size"] = [width, height]
        picture = Image.new("RGB", (width, height), (13, 34, 64))
        draw = ImageDraw.Draw(picture)
        draw.text((42, height // 2), "Open the door to continue.", anchor="lm",
                  font=subtitle_font(), fill="white")

        class Capture:
            image = np.zeros((height, width, 3), np.uint8)

            def grab(self, region):
                return self.image

            def close(self):
                pass

        window.pipeline._capture_factory = Capture
        stats = []
        window.pipeline.stats_ready.connect(stats.append)
        start = time.monotonic()
        window.start_button.click()
        while time.monotonic() - start < 90:
            app.processEvents()
            if not window.running:
                raise RuntimeError(window.notice.text())
            if stats and "empty_state" not in result:
                result["empty_state"] = window.state_label.text()
                Capture.image = np.asarray(picture)[:, :, ::-1].copy()
            if window.overlay.placed and stats and "translate_device" in stats[-1]:
                image = window.overlay.grab().toImage().convertToFormat(QImage.Format_RGBA8888)
                result.update(ocr=stats[-1]["ocr_device"], translation=stats[-1]["translate_device"],
                              visible=bool(np.frombuffer(image.bits(), np.uint8)[3::4].any()),
                              elapsed_ms=round((time.monotonic() - start) * 1000),
                              state=window.state_label.text(),
                              matches=any("door" in line.source.lower() and "门" in line.text
                                          for line, box in window.overlay.placed))
                result["passed"] = result["visible"] and result["matches"] and result["empty_state"] == "等待原文"
                break
            time.sleep(.008)
        if result["passed"] and grouped:
            result["subtitle_groups"] = stats[-1].get("used_groups")
            result["passed"] = result["subtitle_groups"] == groups[:1]
        if result["passed"] and width >= 2000 and height >= 1400:
            # The old 40-line cap silently dropped the bottom six rows.
            dense = Image.new("RGB", (width, height), "white")
            pen = ImageDraw.Draw(dense)
            font = subtitle_font().font_variant(size=min(36, height // 56))
            for index in range(52):
                column, row = index % 2, index // 2
                sentence = ("The northern gate is locked." if index == 51
                            else f"Chapter {index + 1:02d} of the new book.")
                pen.text((100 + column * (width // 2), round(height * (.02 + .95 * row / 25))),
                         sentence, anchor="lm", font=font, fill="#202530")
            stats.clear()
            result["passed"] = False
            started = time.monotonic()
            Capture.image = np.asarray(dense)[:, :, ::-1].copy()
            while time.monotonic() - started < 100:
                app.processEvents()
                if not window.running:
                    raise RuntimeError(window.notice.text())
                visible = window.overlay.placed
                final = next(((line, box) for line, box in visible
                              if "northern gate" in line.source.lower() and "门" in line.text
                              and box.y > window.overlay.height() * .9), None)
                if final and "footer_ms" not in result:
                    result["footer_ms"] = round((time.monotonic() - started) * 1000)
                if stats and stats[-1].get("completed_scan") and window.overlay.lines:
                    result["dense"] = {"identified": len(window.overlay.lines), "displayed": len(visible),
                                       "footer": final[0].text if final else "",
                                       "elapsed_ms": round((time.monotonic() - started) * 1000)}
                    result["passed"] = bool(final and len(visible) >= 52)
                    if grouped:
                        result["page_groups"] = max((r.get("used_groups", ()) for r in stats), key=len)
                        result["passed"] &= result["page_groups"] == groups
                    break
                time.sleep(.008)
        if not result["passed"]:
            result["notice"] = window.notice.text()
    except Exception:
        result["error"] = traceback.format_exc()
    finally:
        if window is not None:
            window.close()
    path = Path(output).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if result["passed"] else 1
