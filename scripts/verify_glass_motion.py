"""Verify that only the hovered icon changes. All inputs and display are synthetic."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

# Use a native high-DPI paint device for the close-ups, not enlarged screenshots.
SCALE = 2
STEP_MS = 40
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["QT_SCALE_FACTOR"] = str(SCALE)
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUTPUT = ROOT / "artifacts"

import numpy as np
from PIL import Image
from PySide6.QtCore import QElapsedTimer, QEvent, QPoint, QPointF, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QFontDatabase, QHoverEvent, QImage, QPainter, QPen, QPolygonF
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from linguaglass.app import MainWindow
from linguaglass.devices import Inventory
from linguaglass.displays import DisplayMixin


def choose(combo, key):
    index = combo.findData(key)
    assert index >= 0, f"Missing option {key}"
    combo.setCurrentIndex(index)
    QApplication.processEvents()
    assert combo.currentData() == key


def hover(widget, point=None):
    outside = QPointF(-1, -1)
    if point is None:
        event = QHoverEvent(QEvent.HoverLeave, outside, outside, QPointF(widget.rect().center()))
    else:
        pos = QPointF(point)
        event = QHoverEvent(QEvent.HoverMove, pos, widget.mapToGlobal(pos), outside)
    QApplication.sendEvent(widget, event)


def render(window):
    # This paints our own widget tree only. No desktop capture, OCR or clipboard.
    image = QImage(window.size() * SCALE, QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(SCALE)
    image.fill(Qt.transparent)
    window.render(image, QPoint())
    return image


def physical(box):
    return QRect(box.topLeft() * SCALE, box.size() * SCALE)


def pixels(image):
    return np.frombuffer(image.constBits(), np.uint32).reshape(image.height(), image.width())


def closeup(image, crop, position):
    detail = image.copy(physical(crop))
    # The illustrated cursor is added only after the full-window comparison.
    painter = QPainter(detail)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.translate(position - QPointF(crop.topLeft()))
    painter.setBrush(QColor("#111723"))
    painter.setPen(QPen(Qt.white, 1.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.drawPolygon(QPolygonF([QPointF(x, y) for x, y in
                         [(0, 0), (1, 15), (5, 11), (8, 17), (11, 16), (8, 10), (13, 10)]]))
    painter.end()
    rgba = detail.convertToFormat(QImage.Format_RGBA8888)
    return Image.frombytes("RGBA", (rgba.width(), rgba.height()), rgba.constBits()).convert("RGB")


def confirm_static(window, targets):
    motion = window.workspace.widget().motion
    before = render(window)
    for widget, point in targets:
        hover(widget, point)
        assert not motion.timer.isActive()
        QTest.qWait(45)
        assert render(window) == before, f"Unexpected change over {widget.objectName()}"
        hover(widget)
    assert not motion.timer.isActive() and render(window) == before


def run_icon(window, button, crop, frames, previous):
    motion = window.workspace.widget().motion
    local = button.icon_rect()
    assert button.isVisible() and not local.isEmpty()
    icon = QRect(button.mapTo(window, local.topLeft()), local.size())
    assert crop.contains(icon)
    box = physical(icon)
    name = button.accessibleName() or button.text()
    # Keep the arrow tip inside the lower corner, leaving the sweep visible.
    point = local.center() + QPoint(5, 5)
    assert local.contains(point)
    target = QPointF(button.mapTo(window, point))
    away = QPointF(-15, 4)
    still = render(window)
    if frames is not None:
        start = previous if previous is not None else target + away
        steps = 7 if previous is not None else 5
        for i in range(steps):
            t = i / steps
            position = start + (target - start) * (t*t*(3-2*t))
            frames.append(closeup(still, crop, position))
    stats = {"name": name, "box_px": list(box.getRect())}
    samples = []
    region = np.s_[box.y():box.y()+box.height(), box.x():box.x()+box.width()]
    stages = set()
    for entering in (True, False):
        clock = QElapsedTimer()
        clock.start()
        hover(button, point if entering else None)
        assert motion.timer.isActive(), f"No transition for {name}"
        due = 0
        while motion.timer.isActive():
            due += STEP_MS
            QTest.qWait(max(1, due - clock.elapsed()))
            elapsed = clock.elapsed()
            assert elapsed < 2000, f"Animation did not settle for {name}"
            image = render(window)
            changed = pixels(image) != pixels(still)
            inside = changed[region]
            outside = np.count_nonzero(changed) - np.count_nonzero(inside)
            samples.append(int(outside))
            assert outside == 0, f"{name} changed {outside} pixels outside the icon"
            if entering:
                stages.add(pixels(image)[region].tobytes())
            if frames is not None:
                offset = 0 if entering else min(1., elapsed / 155) ** 2
                frames.append(closeup(image, crop, target + away * offset))
        if entering:
            assert len(stages) >= 3 and inside.any(), f"No moving glint or held highlight for {name}"
            stats.update(idle_ms=elapsed, distinct_frames=len(stages), lit_px=int(inside.sum()))
            if button is window.commands_button:
                assert image.save(str(OUTPUT / f"AB-motion-{'dark' if window.dark_theme else 'light'}.png"))
            QTest.qWait(100)
            assert not motion.timer.isActive() and render(window) == image
            if frames is not None:
                frames.extend([frames[-1]] * 4)
        else:
            assert image == still, f"Leaving {name} did not restore the original pixels"
            stats["leave_ms"] = elapsed
    stats.update(checked_frames=len(samples), outside_px=max(samples))
    return stats, target + away


def palette_frames(frames):
    # One palette per camera angle prevents flicker in text and flat surfaces.
    # Include the moving strokes in the samples so even small light glints survive.
    base = np.asarray(frames[0])
    samples = [base.reshape(-1, 3)[::3]]
    for frame in frames[1:]:
        rgb = np.asarray(frame)
        samples.append(rgb[np.any(rgb != base, axis=2)][::3])
    palette = Image.fromarray(np.vstack(samples).reshape(-1, 1, 3)).quantize(colors=256)
    return [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]


def verify_theme(window, theme, output):
    choose(window.theme_combo, theme)
    choose(window.motion_combo, "on")
    assert window.dark_theme == (theme == "dark")
    root = window.workspace.widget()
    history = window.navigation.button(1)
    assert not history.icon_rect().contains(history.rect().center())
    confirm_static(window, [(root, QPoint(450, 150)), (window.composer, window.composer.rect().center()),
                            (history, history.rect().center())])
    quick = window.navigation.button(4)
    width, height = 270, 146
    right = window.width() - width
    panel_y = window.scenes_button.mapTo(window, QPoint()).y() - height
    shots = [
        (QRect(0, quick.mapTo(window, QPoint()).y() - 2, width, height),
         (quick, history, window.navigation.button(3))),
        (QRect(right, 0, width, height), (window.commands_button, window.pip_shortcut)),
        (QRect(right, panel_y, width, height), (window.start_button,)),
    ]
    checks = []
    for crop, buttons in shots:
        frames = [] if output is not None else None
        previous = None
        for button in buttons:
            stats, previous = run_icon(window, button, crop, frames, previous)
            checks.append(stats)
        if frames:
            output.extend(palette_frames(frames))
    hover(history, history.icon_rect().center())
    assert root.motion.timer.isActive()
    choose(window.motion_combo, "off")
    confirm_static(window, [(history, history.icon_rect().center())])
    return {"icons": checks, "background_panel_and_text_static": True, "motion_off": True}


def verify(window, gif):
    window.setAttribute(Qt.WA_DontShowOnScreen)
    window.resize(960, 620)
    window.show()
    QApplication.processEvents()
    assert window.devicePixelRatioF() == SCALE
    if not window.glass_enabled:
        window.glass_switch.click()
    QApplication.processEvents()
    report = {"platform": QApplication.platformName(), "size": [window.width(), window.height()],
              "scale": SCALE}
    frames = [] if gif else None
    for theme in ("light", "dark"):
        report[theme] = verify_theme(window, theme, frames)
    choose(window.motion_combo, "on")
    button = window.commands_button
    hover(button, button.icon_rect().center())
    assert window.workspace.widget().motion.timer.isActive()
    window.glass_switch.click()
    QApplication.processEvents()
    assert not window.glass_enabled
    confirm_static(window, [(button, button.icon_rect().center())])
    report["glass_off"] = True
    assert not window.running and window.history.document().isEmpty()
    if frames:
        path = OUTPUT / "AB-motion.gif"
        frames[0].save(path, save_all=True, append_images=frames[1:], duration=STEP_MS,
                       disposal=1, loop=0, optimize=False)
        with Image.open(path) as saved:
            assert saved.n_frames >= 80 and saved.size == frames[0].size
            report["preview"] = {"frames": saved.n_frames, "size": list(saved.size),
                                 "duration_ms": STEP_MS * len(frames), "bytes": path.stat().st_size}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-gif", action="store_true")
    args = parser.parse_args()
    app = QApplication([])
    if app.platformName() != "offscreen":
        raise RuntimeError("The offscreen Qt platform is required")
    app.setStyle("Fusion")
    for name in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf"):
        font = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / name
        if font.is_file():
            QFontDatabase.addApplicationFont(str(font))
    OUTPUT.mkdir(exist_ok=True)
    with (TemporaryDirectory() as folder,
          patch.object(DisplayMixin, "physical_rect", lambda self: (0, 0, 1920, 1080)),
          patch("linguaglass.displays.monitor_rotation", return_value=0)):
        prefs = QSettings(str(Path(folder) / "profile.ini"), QSettings.IniFormat)
        window = MainWindow(settings=prefs, inventory=Inventory(), auto_tune=False,
                            register_hotkeys=False)
        try:
            report = verify(window, not args.no_gif)
        finally:
            window.close()
            prefs.sync()
    result = json.dumps(report, ensure_ascii=False, indent=2)
    (OUTPUT / "AB-motion.json").write_text(result + "\n", encoding="utf8")
    print(result)


if __name__ == "__main__":
    main()
