"""Build the original SVG UI icons and multi-size Windows application icon."""
from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QFont, QFontDatabase, QImage, QPainter, QColor
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication
from PIL import Image

from linguaglass.icons import _PATHS, svg_source


def render(svg: str, pixels: int) -> QImage:
    image = QImage(pixels, pixels, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    QSvgRenderer(QByteArray(svg.encode("utf-8"))).render(painter)
    painter.end()
    return image


def main():
    app = QApplication.instance() or QApplication([])
    # Windows' offscreen plugin does not enumerate system fonts on every host.
    font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "segoeui.ttf"
    if font_path.is_file():
        QFontDatabase.addApplicationFont(str(font_path))
    directory = ROOT / "assets"
    directory.mkdir(parents=True, exist_ok=True)
    source = (directory / "linguaglass.svg").read_text(encoding="utf-8")
    render(source, 256).save(str(directory / "linguaglass.png"))
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    # Render each size from the vector source; avoid scaled-down raster edges.
    frames = []
    for size in sizes:
        image = render(source, size).convertToFormat(QImage.Format_RGBA8888)
        frames.append(Image.frombytes("RGBA", (size, size), image.constBits().tobytes()))
    frames[-1].save(directory / "linguaglass.ico", format="ICO",
                    sizes=[(s, s) for s in sizes], append_images=frames[:-1])
    for name in _PATHS:
        (directory / f"{name}.svg").write_text(svg_source(name), encoding="utf-8")
    (directory / 'check-white.svg').write_text(svg_source('check', '#ffffff'), encoding='utf-8')

    (directory / 'check-dark.svg').write_text(svg_source('check', '#212121'), encoding='utf8')
    (directory / 'chevron-down-dark.svg').write_text(svg_source('chevron_down', '#dedede'), encoding='utf8')
    # This sheet is generated source art, not a captured or edited screenshot.
    sheet = QImage(720, 50 + 100 * ((len(_PATHS)+3)//4), QImage.Format_ARGB32_Premultiplied)
    sheet.fill(QColor("#f4f5f6"))
    painter = QPainter(sheet)
    painter.setFont(QFont("Segoe UI", 10))
    painter.setPen(QColor("#53606e"))
    for index, name in enumerate(_PATHS):
        x, y = 190 + (index % 4)*125, 36 + (index // 4)*100
        renderer = QSvgRenderer(QByteArray(svg_source(name).encode("utf-8")))
        renderer.render(painter, QRectF(x+36, y, 24, 24))
        painter.setFont(QFont("Segoe UI", 10))
        painter.setPen(QColor("#53606e"))
        painter.drawText(QRectF(x, y+36, 110, 30), Qt.AlignHCenter, name)
    painter.drawImage(QRectF(28, 50, 128, 128), render(source, 128))
    for index, size in enumerate((16, 24, 32)):
        painter.drawImage(QRectF(25+index*47, 220, size, size), render(source, size))
    painter.end()
    sheet.save(str(directory / "icon-sheet.png"))
    print(f"Built {len(_PATHS)} action SVGs and {len(sizes)} application icon sizes.")


if __name__ == "__main__":
    main()
