"""Render a synthetic menu through the real overlay, without desktop capture.

This isolates placement and rendering from OCR and translation. Source positions
and bilingual strings are fixtures. Each image is rendered using Qt's own paint
path at one device pixel per logical pixel.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import numpy as np
from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QLinearGradient, QPainter
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from linguaglass.layout import overlaps
from linguaglass.types import Box, TranslatedLine
from linguaglass.windows import Overlay


WIDTH, HEIGHT = 1000, 620


def scene(*, use_model=False):
    image = QImage(WIDTH, HEIGHT, QImage.Format_RGB32)
    painter = QPainter(image)
    gradient = QLinearGradient(0, 0, WIDTH, HEIGHT)
    gradient.setColorAt(0, QColor("#152735"))
    gradient.setColorAt(1, QColor("#385351"))
    painter.fillRect(image.rect(), gradient)
    painter.fillRect(0, 0, WIDTH, 64, QColor("#12212c"))
    painter.fillRect(0, 508, WIDTH, 112, QColor("#14262e"))
    painter.fillRect(490, 102, 1, 362, QColor("#45605f"))
    painter.fillRect(28, 155, 400, 34, QColor("#416663"))
    painter.fillRect(28, 155, 3, 34, QColor("#ffd496"))
    lines = []

    def add(source, translation, anchor, center_y, size, align="left", color="#f3f6ef"):
        font = QFont("Segoe UI")
        font.setPixelSize(size)
        metrics = QFontMetricsF(font)
        advance = metrics.horizontalAdvance(source)
        x = anchor - {"left": 0, "right": advance, "center": advance / 2}[align]
        rect = QRectF(x, center_y - (size + 5) / 2, advance, size + 5)
        painter.setPen(QColor(color))
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignVCenter | Qt.AlignLeft | Qt.TextSingleLine, source)
        lines.append(TranslatedLine(source, translation, Box(rect.x(), rect.y(), rect.width(), rect.height())))

    add("Paused", "已暂停", 8, 30, 22)
    add("Back", "返回", 992, 30, 22, "right")
    add("Game menu", "游戏菜单", 44, 110, 25, color="#ffdda4")
    for index, (original, translated) in enumerate([
        ("Resume", "继续游戏"), ("Load game", "载入游戏"), ("Save game", "保存游戏"),
        ("Inventory", "物品栏"), ("Journal", "日志"), ("World map", "世界地图"),
        ("Options", "选项"), ("Main menu", "返回主菜单"), ("Quit", "退出"),
    ]):
        add(original, translated, 44, 172 + index * 34, 20)
    add("Objectives", "任务目标", 552, 110, 25, color="#ffdda4")
    add("Find the key", "寻找钥匙", 552, 172, 20)
    add("Open the gate", "打开大门", 552, 206, 20)
    add("Progress", "进度", 552, 300, 20)
    add("Incomplete", "未完成", 970, 300, 20, "right")
    add("Difficulty", "难度", 552, 334, 20)
    add("Normal", "普通", 970, 334, 20, "right")
    add("Follow the old road until you reach the village, then ask the keeper to open the gate.",
        "沿着旧路一直走到村庄，再请守门人打开大门。", 500, 553, 22, "center")
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(13)
    painter.setFont(font)
    painter.setPen(QColor("#96afbb"))
    caption = "测试菜单   ·   本地识别与翻译" if use_model else "排版测试样例   ·   使用预设双语文本"
    painter.drawText(QRectF(0, 584, WIDTH, 24), Qt.AlignCenter, caption)
    painter.end()
    assert all(line.box.x >= 0 and line.box.right <= WIDTH for line in lines)
    return image, lines


def render(mode, dest):
    background, lines = scene()
    overlay = Overlay()
    overlay.placement = mode
    overlay.font_size = 19
    overlay.resize(WIDTH, HEIGHT)
    overlay.set_frame(background)
    count = overlay.set_lines(lines)
    layer = QImage(WIDTH, HEIGHT, QImage.Format_RGBA8888)
    layer.fill(Qt.transparent)
    overlay.render(layer, QPoint())
    placed = list(overlay.placed)
    overlay.close()
    # Source glyph descenders can sit on fractional OCR edges. Ensure none
    # shows through a partially covered pixel after in-place replacement.
    source_pixels = np.frombuffer(background.bits(), dtype=np.uint8).reshape(HEIGHT, WIDTH, 4)
    source_ink = source_pixels[:, :, 1] > 175
    painter = QPainter(background)
    painter.drawImage(0, 0, layer)
    painter.end()
    if not background.save(str(dest / f"placement-{mode}.png")):
        raise OSError("Unable to save placement preview")

    rgba = np.frombuffer(layer.bits(), dtype=np.uint8).reshape(HEIGHT, WIDTH, 4)
    alpha = rgba[:, :, 3]
    visible_text = (rgba[:, :, :3].min(axis=2) > 135) & (alpha > 180)
    allowed = np.zeros_like(alpha, dtype=bool)
    inline = []
    adjacent = []
    assert count == len(placed) == len(lines), f"{mode} dropped a menu entry"
    assert {line for line, _ in placed} == set(lines)
    for index, (line, box) in enumerate(placed):
        source = line.box
        assert 0 <= box.x < box.right <= WIDTH and 0 <= box.y < box.bottom <= HEIGHT, line
        assert all(not overlaps(box, old) for _, old in placed[:index]), f"overlap at {line.source}"
        assert all(not overlaps(box, other.box) for other in lines if other is not line and other != line)
        delta_y = abs((box.y + box.h / 2) - (source.y + source.h / 2))
        assert delta_y <= 2, f"vertical drift at {line.source}"
        if overlaps(box, source):
            inline.append(line.source)
            extent = QRectF(source.x, source.y, source.w, source.h).toAlignedRect()
            region = np.s_[extent.y():extent.y()+extent.height(), extent.x():extent.x()+extent.width()]
            assert np.all(alpha[region][source_ink[region]] >= 250), f"residual ink at {line.source}"
            ink = alpha[round(source.y + 3):round(source.bottom - 3),
                        round(source.x + 3):round(source.right - 3)]
            assert np.mean(ink > 165) > .90, f"source visible through label at {line.source}"
        else:
            adjacent.append(line.source)
            assert mode == "beside", f"detached label at {line.source}"
            assert min(abs(box.x-source.right), abs(source.x-box.right)) <= 8, line
        for extent in (box, source) if line.source in inline else (box,):
            allowed[max(0, int(extent.y)-4):int(extent.bottom)+5,
                    max(0, int(extent.x)-4):int(extent.right)+5] = True
        assert visible_text[int(box.y):int(box.bottom)+1, int(box.x):int(box.right)+1].sum() > 10, line
    assert not np.any(alpha[~allowed]), "unexpected pixels outside the text area"
    assert lines[-1].source in inline, "long dialogue must remain at the original"
    if mode == "beside":
        assert "Resume" in adjacent, "an unobstructed item should receive a nearby translation"
    return {"sources": len(lines), "inline": len(inline), "adjacent": len(adjacent),
            "transparent_fraction": round(float(np.mean(alpha == 0)), 4)}


def model_render(dest):
    """Use only the rendered English image, never the fixture translations or positions."""
    from linguaglass.pipeline import OCRService
    from linguaglass.translation import LocalTranslator
    background, _ = scene(use_model=True)
    pixels = np.frombuffer(background.bits(), dtype=np.uint8).reshape(HEIGHT, WIDTH, 4)
    rows = OCRService()(pixels[:, :, :3].copy())
    values = LocalTranslator().translate([row.text for row in rows])
    lines = [TranslatedLine(row.text, value, row.box) for row, value in zip(rows, values)]
    assert len(lines) > 10
    overlay = Overlay()
    overlay.resize(WIDTH, HEIGHT)
    overlay.set_frame(background)
    report = {}
    for mode in ("replace", "beside"):
        overlay.placement = mode
        count = overlay.set_lines(lines)
        image = background.copy()
        overlay.render(image, QPoint())
        assert image.save(str(dest / f"actual-menu-{mode}.png"))
        inline = 0
        for index, (line, box) in enumerate(overlay.placed):
            assert all(not overlaps(box, prev) for _, prev in overlay.placed[:index])
            if overlaps(line.box, box):
                inline += 1
                assert box.y >= line.box.y and box.bottom <= line.box.bottom
                assert box.x >= line.box.x and box.right <= line.box.right
            else:
                assert mode == "beside"
                assert abs(line.box.y + line.box.h/2 - box.y - box.h/2) <= .01
                assert min(abs(box.x-line.box.right), abs(line.box.x-box.right)) <= 8
        assert count == len(lines)
        report[mode] = {"recognized": len(lines), "inline": inline, "adjacent": count-inline}
    overlay.close()
    return report


def main():
    app = QApplication.instance() or QApplication([])
    dest = ROOT / "artifacts"
    dest.mkdir(exist_ok=True)
    report = {mode: render(mode, dest) for mode in ("replace", "beside")}
    if "--ocr" in sys.argv:
        report["real_model"] = model_render(dest)
    print(json.dumps(report, indent=2))
    (dest / "placement-verification.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    app.processEvents()


if __name__ == "__main__":
    main()
