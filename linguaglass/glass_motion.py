"""Short, local highlights on icon artwork. No cursor polling or surface animation."""
from __future__ import annotations

import math
import sys
from time import monotonic

from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPixmap, QRadialGradient
from PySide6.QtWidgets import (QLabel, QPushButton, QStyle, QStyleOptionButton,
                               QStylePainter)


def animations_allowed():
    """Read the Windows client-area animation preference without changing it."""
    if sys.platform == "win32":
        import ctypes
        try:
            value = ctypes.c_int()
            if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(value), 0):
                return bool(value.value)
        except (OSError, AttributeError):
            pass
    return True


class GlassMotion(QObject):
    """One short transition for the current glyph. Only icon widgets send hover events."""

    def __init__(self, surface):
        super().__init__(surface)
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self._step)
        self.enabled = False
        self.active = None
        self.light = QPointF(.5, .5)
        self._leaving = False
        self._started = 0.
        self.level = self.lift = self.sweep = 0.
        surface.installEventFilter(self)

    def bind(self, widget):
        widget.motion = self
        widget.setAttribute(Qt.WA_Hover)
        widget.installEventFilter(self)

    def configure(self, glass, preference):
        enabled = bool(glass) and (preference == "on" or
                                   (preference == "auto" and animations_allowed()))
        if self.enabled != enabled:
            self.reset()
            self.enabled = enabled

    def eventFilter(self, widget, event):
        if not self.enabled:
            return False
        kind = event.type()
        if widget is self.parent():
            if kind in (QEvent.Hide, QEvent.WindowDeactivate):
                self.reset()
        elif kind in (QEvent.HoverMove, QEvent.HoverEnter):
            inside = (widget.isEnabled() and widget.isVisible()
                      and widget.icon_rect().contains(event.position().toPoint()))
            if inside:
                rect = widget.icon_rect()
                pos = event.position() - QPointF(rect.topLeft())
                self.light = pos / max(1, rect.width())
                widget.update(rect)
                self._enter(widget)
            elif self.active is widget:
                self._leave()
        elif self.active is widget:
            if kind in (QEvent.HoverLeave, QEvent.Leave):
                self._leave()
            elif kind in (QEvent.Hide, QEvent.Resize, QEvent.EnabledChange, QEvent.WindowDeactivate):
                self.reset()
        return False

    def _enter(self, widget):
        if self.active is widget and not self._leaving:
            return
        if self.active is not widget:
            self.reset()
        self.active = widget
        self._leaving = False
        self._initial = self.level, self.lift
        self._started = monotonic()
        self.timer.start()

    def _leave(self):
        if self._leaving:
            return
        if not self.level:
            self.reset()
            return
        self._leaving = True
        self._initial = self.level, self.lift
        self._started = monotonic()
        self.timer.start()

    def reset(self):
        self.timer.stop()
        old, self.active = self.active, None
        self._leaving = False
        self.level = self.lift = self.sweep = 0.
        if old is not None:
            old.update(old.icon_rect())

    def _step(self):
        widget = self.active
        if widget is None or not widget.isVisible() or widget.window().isMinimized():
            self.reset()
            return
        elapsed = max(0., monotonic()-self._started)
        level, lift = self._initial
        if self._leaving:
            t = min(1., elapsed / .145)
            if t >= 1:
                self.reset()
                return
            self.level, self.lift = level*(1-t)**2, lift*(1-t)**2
        else:
            # Lift first, then settle as a single narrow reflection crosses the strokes.
            t = min(1., elapsed / .42)
            self.level = 1 - (1-level)*(1-min(1., t*2.6))**3
            self.lift = lift*(1-t) + .27*t + (1-.6*lift)*math.sin(math.pi*t)**2
            self.sweep = t*t*(3-2*t)
            if t >= 1:
                self.timer.stop()
        widget.update(widget.icon_rect())

    def artwork(self, widget, source, symbol, size):
        """Composite into the icon's alpha mask, at high resolution for thin SVG lines."""
        bright = self.parent().dark != bool(widget.property("primaryIcon"))
        side = size.width()
        ratio = widget.devicePixelRatioF()
        pixels = round(side*max(3., ratio))
        canvas = QPixmap(pixels, pixels)
        canvas.fill(Qt.transparent)
        p = QPainter(canvas)
        try:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.scale(pixels/side, pixels/side)
            p.save()
            lift = self.lift
            p.translate(side*.5, side*(.5-.041*lift))
            # Small movements reflect the action without changing the button layout.
            if symbol in ("settings", "history"):
                p.rotate((24 if symbol == "settings" else -22)*lift)
            elif symbol in ("play", "swap", "arrow_right"):
                p.translate(side*.04*lift, 0)
            elif symbol in ("commands", "quick_text", "droplet"):
                p.rotate(-10*lift)
            zoom = 1 + (.046 if symbol in ("full", "settings", "select_region") else .068)*lift
            p.scale(zoom, zoom)
            p.drawPixmap(QRectF(-side/2, -side/2, side, side), source, QRectF(source.rect()))
            p.restore()
            p.setCompositionMode(QPainter.CompositionMode_SourceAtop)
            ink = ("#fffaff", "#8ff4ff", "#93b6ff") if bright else ("#117c98", "#1657aa", "#513fb4")
            tint = QLinearGradient(0, 0, side*.32, side)
            for at, color in zip((0., .45, 1.), ink):
                tint.setColorAt(at, QColor(color))
            p.setOpacity(.93*self.level)
            p.fillRect(QRectF(0, 0, side, side), tint)
            gloss = QRadialGradient(self.light*side, side*.56)
            gloss.setColorAt(0., QColor("#edffffff" if bright else "#c83aaadc"))
            gloss.setColorAt(1., QColor("#00c0faff"))
            p.fillRect(QRectF(0, 0, side, side), gloss)
            if 0 < self.sweep < 1:
                x = side*(self.sweep*2.1-.75)
                beam = QLinearGradient(x, 0, x+side*.52, side*.18)
                for at, color in ((0., "#001cb9ff"), (.32, "#aa34e5ff"),
                                  (.5, "#ffffffff"), (.64, "#dbadfaff"), (1., "#006cdafe")):
                    beam.setColorAt(at, QColor(color))
                p.setOpacity(self.level * (1 if bright else .89))
                p.fillRect(QRectF(0, 0, side, side), beam)
        finally:
            p.end()
        output = canvas.scaled(round(side*ratio), round(side*ratio), Qt.IgnoreAspectRatio,
                               Qt.SmoothTransformation)
        output.setDevicePixelRatio(ratio)
        return output


class IconButton(QPushButton):
    motion = None
    lens = None

    def icon_rect(self):
        if self.icon().isNull():
            return QRect()
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        box = self.style().subElementRect(QStyle.SE_PushButtonContents, opt, self)
        size = opt.iconSize
        if self.objectName() == "nav" and opt.text:
            x = box.x()
        else:
            # The stylesheet places the icon and caption together, with a 4px gap.
            extra = opt.fontMetrics.horizontalAdvance(opt.text)+4 if opt.text else 0
            x = box.x() + int((box.width()-size.width()-extra)/2)
        y = box.y() + int((box.height()-size.height())/2)
        return QStyle.visualRect(opt.direction, self.rect(), QRect(x, y, size.width(), size.height()))

    def paintEvent(self, event):
        motion = self.motion
        if motion is None or not motion.enabled or (self.icon().isNull() and not self.lens):
            return super().paintEvent(event)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        opt.state &= ~QStyle.State_MouseOver
        if motion.active is self and motion.level:
            src = opt.icon.pixmap(opt.iconSize, max(3., self.devicePixelRatioF()))
            opt.icon = QIcon(motion.artwork(self, src, self.property("iconName"), opt.iconSize))
        p = QStylePainter(self)
        try:
            if self.lens is not None and self.lens.active is self:
                # The caption moves as one rigid layer. Never sample it for refraction.
                p.translate(round(self.lens.dx*.42), round(self.lens.dy*.46))
            p.drawControl(QStyle.CE_PushButton, opt)
        finally:
            p.end()


class IconLabel(QLabel):
    motion = None

    def icon_rect(self):
        pixmap = self.pixmap()
        if pixmap.isNull():
            return QRect()
        return QStyle.alignedRect(self.layoutDirection(), self.alignment(),
                                  pixmap.deviceIndependentSize().toSize(), self.contentsRect())

    def paintEvent(self, event):
        motion = self.motion
        if motion is None or motion.active is not self or not motion.level:
            return super().paintEvent(event)
        box = self.icon_rect()
        if box.isEmpty():
            return super().paintEvent(event)
        art = motion.artwork(self, self.pixmap(), self.objectName(), box.size())
        p = QPainter(self)
        try:
            p.drawPixmap(box, art)
        finally:
            p.end()
