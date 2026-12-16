"""Render a repeatable drag on Qt's virtual display. Never sample the desktop."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import math
import os

from verify_glass_motion import (OUTPUT, SCALE, QApplication, DisplayMixin, Inventory, MainWindow,
                                 QEvent, QFontDatabase, QPoint, QPointF, QRect, QSettings, Qt,
                                 QTest, choose, closeup, hover, palette_frames, render)
from PySide6.QtGui import QMouseEvent


def sequence(window, theme):
    choose(window.theme_combo, theme)
    choose(window.motion_combo, "on")
    row = window.action_glass
    button = window.select_button
    motion = window.workspace.widget().motion
    point = button.icon_rect().center()
    anchor = button.mapTo(window, point)
    top = window.full_button.mapTo(window, QPoint())
    end = window.scenes_button.mapTo(window, window.scenes_button.rect().topRight())
    crop = QRect(top.x()-35, top.y()-29, end.x()-top.x()+70, 123)
    assert window.rect().contains(crop)
    frames = []
    clicks = []
    button.clicked.connect(lambda: clicks.append(True))

    def frame(dx=0, dy=0):
        frames.append(closeup(render(window), crop, QPointF(anchor+QPoint(dx, dy))))

    motion.reset()
    frame(0, 28)
    for j in range(6):
        frame(0, 28-5*j)
    hover(button, point)
    for j in range(12):
        with patch("linguaglass.glass_motion.monotonic", return_value=motion._started+.04*j):
            motion._step()
        frame()

    QTest.mousePress(button, Qt.LeftButton, pos=point)
    for j in range(6):
        with patch("linguaglass.glass_rows.monotonic", return_value=row.started+.04*j):
            row.advance()
        frame()
    hover(button, None)
    motion.reset()
    path = []
    for start, end in [(0, 42), (42, -37), (-37, 39)]:
        for j in range(17):
            t = (1-math.cos(math.pi*j/16))*.5
            offset = round(start+(end-start)*t)
            path.append(QPoint(offset, round(6*math.sin(math.pi*2*t))))
    for delta in path:
        pos = QPointF(point+delta)
        QApplication.sendEvent(button, QMouseEvent(QEvent.MouseMove, pos, button.mapToGlobal(pos),
                                                   Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
        assert row.active is button
        frame(delta.x(), delta.y())
    assert row.dragged
    QTest.mouseRelease(button, Qt.LeftButton, pos=point+path[-1])
    assert not clicks and not window.running
    for j in range(16):
        with patch("linguaglass.glass_rows.monotonic", return_value=row.started+.04*j):
            row.advance()
        frame(path[-1].x(), min(30, j*3))
    assert row.active is None and not row.timer.isActive()
    return palette_frames(frames)


def main():
    app = QApplication([])
    assert app.platformName() == "offscreen"
    app.setStyle("Fusion")
    for name in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf"):
        path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / name
        if path.is_file():
            QFontDatabase.addApplicationFont(str(path))
    OUTPUT.mkdir(exist_ok=True)
    with (TemporaryDirectory() as temp,
          patch.object(DisplayMixin, "physical_rect", lambda _: (0, 0, 3072, 1920)),
          patch("linguaglass.displays.monitor_rotation", return_value=0)):
        prefs = QSettings(str(Path(temp)/"test.ini"), QSettings.IniFormat)
        window = MainWindow(settings=prefs, inventory=Inventory(),
                            auto_tune=False, register_hotkeys=False)
        try:
            window.setAttribute(Qt.WA_DontShowOnScreen)
            window.resize(1150, 780)
            window.show()
            window.glass_switch.click()
            app.processEvents()
            assert window.devicePixelRatioF() == SCALE
            frames = []
            for theme in ("light", "dark"):
                items = sequence(window, theme)
                items[38].save(OUTPUT / ("AB-liquid-" + theme + ".png"))
                frames.extend(items)
            path = OUTPUT / "AB-liquid.gif"
            frames[0].save(path, save_all=True, append_images=frames[1:], duration=40,
                           disposal=1, loop=0, optimize=False)
            print(path, len(frames), frames[0].size, path.stat().st_size)
        finally:
            window.close()


if __name__ == "__main__":
    main()
