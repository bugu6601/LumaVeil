"""Small, consistent vector icons for the native utility interface.

All action icons share a 24-unit grid and a 1.7-unit stroke. They are rendered
at multiple device pixel ratios rather than relying on platform text glyphs.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import sys

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer


_PATHS = {
    "video": '<rect x="2.5" y="4.5" width="19" height="15" rx="3"/><path d="M10.5 10H7v4h3.5m6.5-4h-3.5v4H17"/>',
    "quick_text": '<path d="M4 4h16v12H9l-5 4V4Z M8 8h8m-8 4h5"/>',
    "scenes": '<path d="m12 3 10 5-10 5L2 8l10-5Zm-9 9 9 4.5 9-4.5m-18 4 9 4.5 9-4.5"/>',
    "commands": '<circle cx="10.4" cy="10.4" r="6.9"/><path d="m15.6 15.6 5.2 5.2"/>',
    "export": '<path d="M12 3v12m-5-5 5 5 5-5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"/>',
    "latest": '<path d="M12 4v12m-5-5 5 5 5-5M5 20h14"/>',
    "brand": '<path d="M7.5 15H5a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3h10a3 3 0 0 1 3 3v2"/>'
             '<path d="M9.5 8h9.2a3.3 3.3 0 0 1 3.3 3.3v5.2A3.5 3.5 0 0 1 18.5 20H12l-5 2v-11a3 3 0 0 1 2.5-3Z"/>'
             '<path d="M11.2 12.4h6.5m-6.5 3.5h4.1"/>',
    "droplet": '<path d="M12 2.2c-2.2 3-7.4 8-7.4 12.5a7.4 7.4 0 0 0 14.8 0C19.4 10.2 14.2 5.2 12 2.2Z"/>'
               '<path d="M8 14.5a4 4 0 0 0 3.8 4"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 1.8v2.4m0 15.6v2.4M1.8 12h2.4m15.6 0h2.4M4.8 4.8l1.7 1.7m11 11 1.7 1.7M4.8 19.2l1.7-1.7m11-11 1.7-1.7"/>',
    "moon": '<path d="M20.8 14.7A9.2 9.2 0 0 1 9.3 3.2a9 9 0 1 0 11.5 11.5Z"/>',
    "play": '<path d="M7 5.4c0-1.3 1-1.9 2.1-1.2l10 6.5c1 .6 1 2 0 2.6l-10 6.5C8 20.5 7 19.9 7 18.6Z" fill="currentColor" stroke-width="1.1"/>',
    "pause": '<path d="M8 5v14m8-14v14" stroke-width="3.2"/>',
    "select_region": '<path d="M8 3H5a2 2 0 0 0-2 2v3m13-5h3a2 2 0 0 1 2 2v3M3 16v3a2 2 0 0 0 2 2h3M21 16v3a2 2 0 0 1-2 2h-3M8 12h8m-4-4v8"/>',
    "full": '<path d="M8 4H4v4m12-4h4v4M4 16v4h4m8 0h4v-4M4 4l5.5 5.5M20 4l-5.5 5.5M4 20l5.5-5.5M20 20l-5.5-5.5"/>',
    "monitor": '<rect x="2.5" y="3.5" width="19" height="13" rx="2.6"/><path d="M12 16.5v4M8 20.5h8"/>',
    "pip": '<rect x="2.5" y="4" width="19" height="16" rx="3.3"/><rect x="11" y="10.4" width="7.5" height="6.6" rx="1.3"/>',
    "eye": '<path d="M2 12s3.8-6.6 10-6.6S22 12 22 12s-3.8 6.6-10 6.6S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>',
    "eye_off": '<path d="M3 3l18 18M10 5.6a9 9 0 0 1 2-.2c6.2 0 10 6.6 10 6.6s-.8 1.5-2.7 3.2M6 7.5A16 16 0 0 0 2 12s3.8 6.6 10 6.6a11 11 0 0 0 4.7-1.2M9.7 9.8a3 3 0 0 0 4.5 4.5"/>',
    "adjust": '<path d="M3 7h4m5 0h9M3 17h9m5 0h4"/><circle cx="9.5" cy="7" r="2.5"/><circle cx="14.5" cy="17" r="2.5"/>',
    "settings": '<path d="m9.4 3.8.7-1.3h3.8l.7 1.3.5 1.4 2 .9 1.6-.5 1.5.2 1.8 3.3-.9 1.2-1.1 1.2v1.3l1.1 1.1.9 1.2-1.8 3.3-1.5.2-1.7-.5-1.9 1-.5 1.3-.7 1.2h-3.8l-.7-1.2-.5-1.3-1.9-1-1.7.5-1.5-.2L2 15.1l.9-1.2L4 12.8v-1.4l-1.1-1.1L2 9.1l1.8-3.3 1.5-.2 1.6.5 2-.9Z"/><circle cx="12" cy="12" r="3.3"/>',
    "test": '<rect x="2.5" y="3.5" width="19" height="17" rx="3"/><path d="M3 8.3h18M6 6h.1m2.5 0h.1M7 12.5h10M7 16h6"/>',
    "chevron_down": '<path d="m6.5 9.3 5.5 5.5 5.5-5.5"/>',
    "clear": '<path d="M3 6.5h18M9 6.5V5a1.8 1.8 0 0 1 1.8-1.8h2.4A1.8 1.8 0 0 1 15 5v1.5M5.8 6.5l.8 12.2A2.4 2.4 0 0 0 9 21h6a2.4 2.4 0 0 0 2.4-2.3l.8-12.2M10 10v7m4-7v7"/>',
    "translation": '<path d="M3 5.5h11M8.5 3v2.5M12 6c-.8 4.6-4 7.8-9 9.8M5.6 8.8c.9 2.4 3 4.7 5.6 6.1M12 21l4.7-11.3L21.5 21m-7.7-4.4h5.8"/>',
    "glossary": '<path d="M12 6.1c-2.4-2-6-2.5-9.6-1.4v14c3.6-1.1 7.2-.6 9.6 1.4 2.4-2 6-2.5 9.6-1.4v-14c-3.6-1.1-7.2-.6-9.6 1.4Zm0 0v14M16 4.5V11l1.5-1 1.5.8V4.3"/>',
    "history": '<path d="M3 4v5h5M3.5 9a9 9 0 1 1 .2 6.6M12 7v5l3.6 2.1"/>',
    "new_session": '<path d="M11 4H6a3 3 0 0 0-3 3v11a3 3 0 0 0 3 3h11a3 3 0 0 0 3-3v-5M16.5 3.5l4 4L12 16l-5 1 1-5Z"/>',
    "sidebar": '<rect x="2.6" y="3.5" width="18.8" height="17" rx="3.2"/><path d="M9 4v16"/>',
    "arrow_right": '<path d="M4 12h16m-6-6 6 6-6 6"/>',
    "arrow_down": '<path d="M12 4v16m-6-6 6 6 6-6"/>',
    "swap": '<path d="M3 8h17l-4.5-4.5M21 16H4l4.5 4.5"/>',
    "close": '<path d="m6 6 12 12M6 18 18 6"/>',
    "check": '<path d="m5 12 4 4L19 6" stroke-width="2.4"/>',
}


def assets_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "assets"
    return Path(__file__).resolve().parent.parent / "assets"


def svg_source(name: str, color: str = "#526171", background: str = "none") -> str:
    """Return self-contained SVG; useful for repeatable asset generation."""
    if name not in _PATHS:
        raise ValueError(f"Unknown icon: {name}")
    ink = QColor(color)
    if not ink.isValid():
        raise ValueError(f"Invalid icon color: {color}")
    # Settings use segmented strokes instead of opaque fills in generated files.
    shapes = _PATHS[name].replace("currentColor", ink.name())
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" '
            f'fill="none" stroke="{ink.name()}" stroke-width="1.7" '
            f'stroke-linecap="round" stroke-linejoin="round">{shapes}</svg>')


@lru_cache(maxsize=128)
def icon(name: str, color: str = "#526171", size: int = 20) -> QIcon:
    """Call after QApplication exists. Icons remain crisp on scaled displays."""
    if not 8 <= size <= 128:
        raise ValueError("Action icon size must be between 8 and 128")
    renderer = QSvgRenderer(QByteArray(svg_source(name, color).encode("utf-8")))
    result = QIcon()
    for ratio in (1, 1.5, 2, 3):
        pixels = round(size * ratio)
        pixmap = QPixmap(pixels, pixels)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter)
        painter.end()
        pixmap.setDevicePixelRatio(ratio)
        result.addPixmap(pixmap)
    return result


def app_icon() -> QIcon:
    return QIcon(str(assets_dir() / "linguaglass.ico"))
