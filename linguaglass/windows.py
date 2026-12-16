"""Transparent native windows. All drawing stays on the Qt GUI thread."""
from __future__ import annotations

from PySide6.QtCore import Qt, QPointF, QRectF, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QImage, QRegion
from PySide6.QtWidgets import (QApplication, QWidget, QLabel, QHBoxLayout, QVBoxLayout,
                               QGridLayout, QPushButton, QSpinBox, QCheckBox)

from .glass_controls import GlassDialog
from .option_wheel import pass_wheel_to_page
from .types import Box
from .lettering import shape_labels, shift_labels, paint_labels
from .native import exclude_from_capture, make_clickthrough


def wrapped(text, font, max_width=340):
    metrics = QFontMetricsF(font)
    result, line = [], ""
    for char in text[:500]:
        if char == "\n" or (line and metrics.horizontalAdvance(line + char) > max_width):
            result.append(line)
            line = "" if char == "\n" else char
        else:
            line += char
    if line:
        result.append(line)
    clipped = len(text) > 500 or len(result) > 8
    result = result[:8] or [""]
    if clipped:
        tail = result[-1]
        while tail and metrics.horizontalAdvance(tail + "…") > max_width:
            tail = tail[:-1]
        result[-1] = tail + "…"
    return result


def text_size(text, font, max_width=340):
    rows = wrapped(text, font, max_width)
    fm = QFontMetricsF(font)
    return max(fm.horizontalAdvance(r) for r in rows) + 8, len(rows) * fm.lineSpacing() + 6


def outlined(painter, text, box, font, color="#c7ffe2"):
    fm = QFontMetricsF(font)
    path = QPainterPath()
    for index, row in enumerate(wrapped(text, font, max(20, box.w - 8))):
        path.addText(box.x + 4, box.y + 3 + fm.ascent() + index * fm.lineSpacing(), font, row)
    painter.strokePath(path, QPen(QColor(5, 12, 18, 235), 3.3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.fillPath(path, QColor(color))


class Overlay(QWidget):
    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("译幕 · 透明译文层")
        self.font_size = 19
        self.match_font = True
        self._font_cache = {}
        self._retry_font = False
        self.placement = "replace"
        self.region = None
        self.frame = QImage()
        self.lines = []
        self.excluded = False
        self.placed = []
        self.labels = []
        self.control = None
        self._layout_key = None
        self._layout_base = None

    def activate(self, screen):
        # Reuse the overlay across displays without inheriting the previous DPI.
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.show()
        if QApplication.screenAt(self.frameGeometry().center()) != screen:
            self.hide()
            self.excluded = False
            return False
        make_clickthrough(self, True)
        self.excluded = exclude_from_capture(self)
        return self.excluded

    def set_lines(self, lines):
        previous = self._layout_key
        self.lines = list(lines)
        self.relayout()
        if self._layout_key is not previous:
            self.update()
        return len(self.placed)

    def set_frame(self, image):
        new_size = image.size() != self.frame.size()
        self.frame = image
        if self.match_font and new_size:
            self._font_cache.clear()
            self.relayout()
        elif self._retry_font:
            # Line updates can arrive just before their preview. Recheck only
            # uncertain rows once, never keep remeasuring a flat background.
            self._font_cache = {k: v for k, v in self._font_cache.items() if not v.estimated}
            self._layout_key = None
            self.relayout()
            self._retry_font = False
        if self.labels:
            self.update()

    def relayout(self):
        scale = self.devicePixelRatioF() if self.match_font else 1.0
        key = (tuple(self.lines), self.width(), self.height(), self.region, self.placement, self.font_size,
               self.match_font, scale, self.frame.size() if self.match_font else None)
        if key == self._layout_key:
            return
        shifted = None
        if self._layout_key and self._layout_key[1:] == key[1:]:
            shifted = shift_labels(self._layout_base, self.lines, self.width(), self.height(),
                                   self.region, self.placement)
        if shifted is not None:
            self.labels = shifted
        else:
            self.labels = shape_labels(self.lines, self.width(), self.height(), self.region,
                                       self.placement, self.font_size, match_font=self.match_font,
                                       frame=self.frame, cache=self._font_cache, device_scale=scale)
            # Never accumulate fractional deltas from one frame to the next.
            self._layout_base = key[0], self.labels
            self._retry_font = any(shape.estimated for shape in self._font_cache.values())
        self.placed = [(label.line, label.box) for label in self.labels]
        self._layout_key = key

    def panel_rect(self):
        if self.control and self.control.isActiveWindow() and not self.control.isMinimized():
            return self.control.frameGeometry().translated(-self.geometry().topLeft())
        return None

    def visible_count(self):
        if not self.isVisible():
            return 0
        panel = self.panel_rect()
        if panel is None:
            return len(self.placed)
        return sum(not panel.contains(QRectF(b.x, b.y, b.w, b.h).toAlignedRect())
                   for _, b in self.placed)

    def paintEvent(self, event):
        self.relayout()
        painter = QPainter(self)
        # Capture exclusion exposes the desktop behind the foreground controls.
        # Do not project that text onto the controls themselves.
        panel = self.panel_rect()
        if panel is not None:
            painter.setClipRegion(QRegion(self.rect()).subtracted(QRegion(panel)))
        paint_labels(painter, self.labels, self.frame, self.region or Box(0, 0, self.width(), self.height()))
        painter.end()


def paint_scene(painter, widget, image, overlay):
    """Render one scaled copy of the overlay, including the original selection's offset."""
    if image.isNull():
        return
    size = image.size().scaled(widget.size(), Qt.KeepAspectRatio)
    target = QRectF((widget.width()-size.width())/2, (widget.height()-size.height())/2,
                    size.width(), size.height())
    painter.drawImage(target, image)
    if overlay is None or overlay.region is None:
        return
    region = overlay.region
    painter.save()
    painter.setClipRect(target)
    painter.translate(target.topLeft())
    painter.scale(target.width()/region.w, target.height()/region.h)
    painter.translate(-region.x, -region.y)
    paint_labels(painter, overlay.labels, image, region)
    painter.restore()


class RegionMap(QWidget):
    """Movable diagram only. Opening the editor never reads desktop pixels."""
    moved = Signal(int, int)

    def __init__(self, width, height):
        super().__init__()
        self.width_px, self.height_px = width, height
        self.selection = QRectF(0, 0, width, height)
        self.setMinimumHeight(76)
        self.setMaximumHeight(149)
        self.resize(320, 130)
        self.setToolTip("拖动选区，或在示意图中单击以定位。")
        self.setAccessibleName("屏幕和识别范围示意图")
        self.setCursor(Qt.OpenHandCursor)
        self.grip = None

    def area(self):
        ratio = min((self.width() - 16) / self.width_px, (self.height() - 10) / self.height_px)
        width, height = self.width_px * ratio, self.height_px * ratio
        return QRectF((self.width() - width) / 2, (self.height() - height) / 2, width, height), ratio

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        area, scale = self.area()
        owner = self.window().parentWidget()
        glass = getattr(owner, "glass_enabled", False)
        dark = getattr(owner, "dark_theme", False)
        painter.setPen(QPen(self.palette().mid().color(), 1))
        painter.setBrush(self.palette().alternateBase())
        if glass:
            painter.setPen(QPen(QColor("#8bc8f2" if dark else "#6a94c0"), 1))
            painter.setBrush(QColor("#640d213b" if dark else "#57f6ffff"))
        painter.drawRoundedRect(area, 4, 4)
        crop = self.selection
        screen = QRectF(area.left() + crop.left() * scale, area.top() + crop.top() * scale,
                        crop.width() * scale, crop.height() * scale)
        ink = self.palette().windowText().color()
        if glass:
            ink = QColor("#a4eeff" if dark else "#135b99")
        fill = QColor(ink)
        fill.setAlpha(45 if glass else 36)
        painter.setPen(QPen(ink, 1.5))
        painter.setBrush(fill)
        painter.drawRect(screen)
        if glass and min(screen.width(), screen.height()) > 18:
            painter.setPen(Qt.NoPen)
            painter.setBrush(ink)
            for corner in (screen.topLeft(), screen.topRight(), screen.bottomLeft(), screen.bottomRight()):
                painter.drawEllipse(corner, 2.5, 2.5)
            painter.setPen(QPen(ink, 1.5))
        if min(screen.width(), screen.height()) > 22:
            for offset in (QPointF(5, 0), QPointF(0, 5)):
                painter.drawLine(screen.center() - offset, screen.center() + offset)
        painter.end()

    def mousePressEvent(self, event):
        area, scale = self.area()
        if event.button() != Qt.LeftButton or not area.contains(event.position()):
            return
        point = (event.position() - area.topLeft()) / scale
        self.grip = (point if self.selection.contains(point) else self.selection.center()) - self.selection.topLeft()
        self.setCursor(Qt.ClosedHandCursor)
        self.mouseMoveEvent(event)

    def mouseMoveEvent(self, event):
        if self.grip is None:
            return
        area, scale = self.area()
        point = (event.position() - area.topLeft()) / scale - self.grip
        self.moved.emit(round(point.x()), round(point.y()))

    def mouseReleaseEvent(self, event):
        self.mouseMoveEvent(event)
        self.grip = None
        self.setCursor(Qt.OpenHandCursor)


class RegionEditor(GlassDialog):
    """Display-local physical pixels, also for negative and fractional desktops."""
    def __init__(self, parent, physical, region, adaptive):
        super().__init__(parent)
        left, top, width, height = physical
        self.setWindowTitle("自定义识别范围")
        self.setObjectName("regionEditor")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 18, 24, 20)
        outer.setSpacing(12)
        heading = QHBoxLayout()
        label = QLabel(parent.screen_combo.currentText())
        label.setObjectName("section")
        heading.addWidget(label)
        heading.addStretch()
        size = QLabel(f"{width} × {height} px")
        size.setObjectName("muted")
        heading.addWidget(size)
        outer.addLayout(heading)
        self.map = RegionMap(width, height)
        outer.addWidget(self.map, 1)
        grid = QGridLayout()
        grid.setVerticalSpacing(12)
        grid.setHorizontalSpacing(10)
        grid.setColumnMinimumWidth(2, 8)
        for n in (1, 4):
            grid.setColumnStretch(n, 1)
        for n, (title, attr, maximum, minimum) in enumerate((
                ("宽度", "width_px", width, 40), ("高度", "height_px", height, 20),
                ("距左", "x_px", width, 0), ("距顶", "y_px", height, 0))):
            field = QSpinBox()
            pass_wheel_to_page(field)
            setattr(self, attr, field)
            field.setRange(min(minimum, maximum), maximum)
            field.setAccessibleName(title + "（像素）")
            field.setButtonSymbols(QSpinBox.NoButtons)
            field.setSuffix(" px")
            field.setKeyboardTracking(False)
            field.setAlignment(Qt.AlignCenter)
            field.setMinimumWidth(78)
            grid.addWidget(QLabel(title), n // 2, (n % 2) * 3)
            grid.addWidget(field, n // 2, (n % 2) * 3 + 1)
        outer.addLayout(grid)
        self.adaptive = QCheckBox("分辨率改变时，按比例调整大小和位置")
        self.adaptive.setChecked(adaptive)
        self.adaptive.setToolTip("以本次保存的范围为准。关闭后使用固定像素，显示器配置改变时暂停确认。")
        outer.addWidget(self.adaptive)
        actions = QHBoxLayout()
        full = QPushButton("整屏")
        full.setObjectName("quiet")
        full.clicked.connect(self.reset_size)
        bottom = QPushButton("贴底")
        bottom.setObjectName("quiet")
        bottom.setToolTip("保留宽高，将识别框贴到本屏底部。")
        bottom.clicked.connect(lambda: self.y_px.setValue(self.y_px.maximum()))
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        self.save_button = QPushButton("应用")
        self.save_button.setObjectName("primary")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.accept)
        for button in (full, bottom, cancel):
            button.setAutoDefault(False)
        actions.addWidget(full)
        actions.addWidget(bottom)
        actions.addStretch()
        actions.addWidget(cancel)
        actions.addWidget(self.save_button)
        outer.addLayout(actions)
        for field in (self.width_px, self.height_px, self.x_px, self.y_px):
            field.valueChanged.connect(self.update_map)
        self.map.moved.connect(self.move_region)
        if region is None:
            self.reset_size()
        else:
            self.width_px.setValue(region.width)
            self.height_px.setValue(region.height)
            self.move_region(region.left - left, region.top - top)
        self.update_map()
        self.resize(404, 406)
        self.width_px.selectAll()

    def values(self):
        return self.x_px.value(), self.y_px.value(), self.width_px.value(), self.height_px.value()

    def reset_size(self):
        self.width_px.setValue(self.width_px.maximum())
        self.height_px.setValue(self.height_px.maximum())

    def move_region(self, x, y):
        self.x_px.setValue(x)
        self.y_px.setValue(y)

    def update_map(self):
        self.x_px.setMaximum(self.map.width_px - self.width_px.value())
        self.y_px.setMaximum(self.map.height_px - self.height_px.value())
        self.map.selection = QRectF(*self.values())
        self.map.update()


class RegionSelector(QWidget):
    selected = Signal(object)
    cancelled = Signal()

    def __init__(self, screen):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("译幕 · 框选识别区域")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setScreen(screen)
        self.setGeometry(screen.geometry())
        self.setCursor(Qt.CrossCursor)
        self.begin = None
        self.end = None
        self._accepted = False

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(5, 12, 22, 135))
        p.setPen(QColor("#d4fce8"))
        p.setFont(QFont("Microsoft YaHei UI", 17))
        p.drawText(32, 50, "拖动框选游戏文字区域 · Esc 取消")
        if self.begin is not None and self.end is not None:
            rect = QRectF(self.begin, self.end).normalized()
            p.setCompositionMode(QPainter.CompositionMode_Clear)
            p.fillRect(rect, Qt.transparent)
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            p.setPen(QPen(QColor("#79edb3"), 2))
            p.drawRect(rect)

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        self.begin = event.position()
        self.end = event.position()
        self.update()

    def mouseMoveEvent(self, event):
        if self.begin is not None:
            self.end = event.position()
            self.update()

    def mouseReleaseEvent(self, event):
        if self.begin is None or event.button() != Qt.LeftButton:
            return
        rect = QRectF(self.begin, event.position()).normalized().intersected(QRectF(self.rect()))
        self.begin = self.end = None
        if rect.width() >= 40 and rect.height() >= 20:
            self._accepted = True
            self.selected.emit(rect)
            self.close()
        else:
            self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.close()

    def closeEvent(self, event):
        # Alt+F4 and Esc must both bring back the hidden control window.
        if not self._accepted:
            self.cancelled.emit()
        event.accept()


class Preview(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(140)
        self.image = QImage()
        self.overlay = None
        self.dark_theme = False

    def set_theme(self, dark):
        self.dark_theme = dark
        self.update()

    def set_frame(self, frame):
        # Copy: numpy ownership must not escape the signal delivery.
        height, width = frame.shape[:2]
        self.image = QImage(frame.data, width, height, frame.strides[0], QImage.Format_BGR888).copy()
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        from .appearance import colors
        theme = colors(self.dark_theme)
        if self.image.isNull():
            p.fillRect(self.rect(), QColor(theme["background"]))
            title = QFont("Microsoft YaHei UI")
            title.setPixelSize(15)
            p.setFont(title)
            p.setPen(QColor(theme["muted"]))
            p.drawText(self.rect(), Qt.AlignCenter, "正在准备画面…")
            return
        p.fillRect(self.rect(), QColor(theme["preview_background"]))
        paint_scene(p, self, self.image, self.overlay)


class PictureInPicture(QWidget):
    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("译幕 · 画中画")
        self.resize(560, 300)
        self.move(80, 100)
        self.transparent = True
        self.locked = False
        self.lines = []
        self.image = QImage()
        self.overlay = None
        self.font_size = 19
        self.drag = None
        self.resize_origin = None
        self.setMinimumSize(280, 160)

    def showEvent(self, event):
        exclude_from_capture(self)

    def set_locked(self, locked):
        self.locked = locked
        make_clickthrough(self, locked)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if not self.transparent:
            p.fillRect(self.rect(), QColor("#0a1119"))
            paint_scene(p, self, self.image, self.overlay)
        else:
            font = QFont("Microsoft YaHei UI", self.font_size)
            # Overlay rows have already been mapped from capture pixels to
            # logical screen units. The transparent transcript is free to wrap.
            match = self.overlay is not None and self.overlay.match_font
            rows = self.overlay.lines if match and self.overlay.lines else self.lines
            sizes = {label.line: label.font_pixels for label in self.overlay.labels} if match else {}
            y = start = 42 if not self.locked else 8
            for line in rows:
                if not line.text:
                    continue
                if match:
                    size = sizes.get(line) or round(line.box.h * .85)
                    font.setPixelSize(max(1, min(size, self.height() // 3, self.width() // 5)))
                    font.setWeight(QFont.Medium)
                w, h = text_size(line.text, font, self.width()-24)
                # Never drop an entire transcript just because the first
                # heading wraps in a small picture-in-picture window.
                if match and y == start:
                    while y+h > self.height()-10 and font.pixelSize() > 8:
                        font.setPixelSize(max(8, font.pixelSize() * 3 // 4))
                        w, h = text_size(line.text, font, self.width()-24)
                if y+h > self.height()-10:
                    break
                outlined(p, line.text, Box(8, y, min(w, self.width()-16), h), font)
                y += h+9
        if not self.locked:
            font = QFont("Microsoft YaHei UI", 10)
            outlined(p, "译幕  ·  拖动此处移动 / 右下角缩放", Box(6, 4, self.width()-12, 28), font, "#ffffff")
            p.setPen(QPen(QColor("#9be8bf"), 2))
            p.drawLine(self.width()-18, self.height()-5, self.width()-5, self.height()-18)
            p.drawLine(self.width()-11, self.height()-5, self.width()-5, self.height()-11)

    def mousePressEvent(self, event):
        if self.locked:
            return
        self.drag = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        if event.position().x() > self.width()-26 and event.position().y() > self.height()-26:
            self.resize_origin = (event.globalPosition().toPoint(), self.size())

    def mouseMoveEvent(self, event):
        if self.resize_origin:
            point, size = self.resize_origin
            delta = event.globalPosition().toPoint()-point
            self.resize(max(280, size.width()+delta.x()), max(160, size.height()+delta.y()))
        elif self.drag is not None:
            self.move(event.globalPosition().toPoint()-self.drag)

    def mouseReleaseEvent(self, event):
        self.drag = None
        self.resize_origin = None


class DemoScene(QWidget):
    """An explicitly labelled local test window, processed by the real OCR pipeline."""
    def __init__(self):
        super().__init__()
        self.setWindowTitle("译幕识别测试场景（非游戏）")
        self.resize(850, 480)
        self.page = 0
        self.lines = ["The northern gate is locked.", "Find the key near the old tower.",
                      "Your journey begins here."]

    def mousePressEvent(self, event):
        self.page = (self.page+1) % 3
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#101e2c"))
        p.setPen(QColor("#294354"))
        for x in range(-self.height(), self.width(), 60):
            p.drawLine(x, self.height(), x+self.height(), 0)
        p.setPen(QColor("#8facc1"))
        p.setFont(QFont("Microsoft YaHei UI", 11))
        p.drawText(38, 42, "本地 OCR 测试场景 · 单击切换句子 · 使用框选区域开始实际识别")
        p.setPen(Qt.white)
        p.setFont(QFont("Segoe UI", 24))
        p.drawText(55, 220, self.lines[self.page])
        p.setFont(QFont("Segoe UI", 14))
        p.drawText(55, 350, "Press E to interact")
