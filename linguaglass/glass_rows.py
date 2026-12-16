"""Glass underlays for adjacent controls, with an event-driven press and spring."""
from __future__ import annotations

import math
from time import monotonic

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QPainter, QRegion
from PySide6.QtWidgets import QApplication, QWidget

from .glass_optics import SlidingLens, prepare, paint_bevel


class LiquidRow(QWidget):
    """One shared surface underneath a row. The real buttons own all input and text."""

    def __init__(self, root, *buttons, passive=False, radius=None, panel=False, selected_only=False):
        super().__init__(buttons[0].parentWidget())
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.root = root
        self.buttons = buttons
        self.selected_only = selected_only
        self.passive = passive or panel or selected_only
        self.radius = radius
        self.panel = panel
        self.sliding = False
        self.primary = buttons[0].objectName() == "primary"
        self.timer = QTimer(self)
        self.timer.setInterval(16)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self.advance)
        self.active = self._still = None
        self.dragged = self.held = False
        self.dx = self.dy = self.press = 0.
        self.spot = QPointF()
        self.lower()
        for button in buttons:
            assert button.parentWidget() is self.parentWidget()
            if selected_only:
                button.toggled.connect(self.sync)
            elif not panel:
                button.setProperty("liquid", True)
            button.lens = self
            button.installEventFilter(self)
        self.parentWidget().installEventFilter(self)
        root.rows.append(self)
        self.sync()

    def sync(self):
        rect = QRect()
        for btn in self.buttons:
            if not btn.isHidden() and (not self.selected_only or btn.isChecked()):
                rect = rect.united(btn.geometry())
        if not self.root.layers or rect.isEmpty():
            self.hide()
            self._still = self._bevel = None
            return
        margin = 0 if self.panel else 10 if self.passive else 26
        self.setGeometry(rect.adjusted(-margin, -margin, margin, margin))
        self.show()
        self.update()

    def _patch(self):
        return self.active.geometry().translated(-self.pos()).adjusted(-43, -22, 43, 22)

    def cancel(self):
        self.timer.stop()
        old = self.active
        self.active = None
        self.held = self.dragged = False
        self.dx = self.dy = self.press = 0.
        if old is not None:
            old.update()
            self.update()

    def _tick(self):
        self.update(self._patch())
        self.active.update()

    def advance(self):
        if not self.active or not self.root.motion.enabled or not self.isVisible():
            self.cancel()
            return
        t = max(0., monotonic() - self.started)
        if self.held:
            self.press = 1 - .56*math.exp(-39*t)
            if t >= .13:
                self.timer.stop()
                self.press = 1.
        elif t < .43:
            # Underdamped spring released with zero initial velocity.
            spring = math.exp(-13*t)*(math.cos(23*t) + 13/23*math.sin(23*t))
            self.dx, self.dy, self.press = (value*spring for value in self.release)
        else:
            self.cancel()
            return
        self._tick()

    def _drag(self, event):
        delta = event.globalPosition()-self.start
        if not self.dragged and delta.manhattanLength() < QApplication.startDragDistance():
            return
        self.dragged = True
        # Travel is elastic and bounded, independent of the native hit region.
        self.dx = 16*math.tanh(delta.x()/27)
        self.dy = 9*math.tanh(delta.y()/27)
        self.spot = event.position()+QPointF(self.active.pos()-self.pos())
        self._tick()

    def eventFilter(self, widget, event):
        kind = event.type()
        if widget is self.parentWidget():
            if kind in (QEvent.Hide, QEvent.WindowDeactivate):
                self.cancel()
            elif kind in (QEvent.Show, QEvent.Move, QEvent.Resize):
                self.sync()
            return False
        if kind in (QEvent.Show, QEvent.Hide, QEvent.Move, QEvent.Resize, QEvent.EnabledChange):
            if self.active is widget:
                self.cancel()
            self.sync()
            return False
        if self.passive or not self.root.motion.enabled or not widget.isEnabled():
            return False
        if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick) and event.button() == Qt.LeftButton:
            self.cancel()
            self.active = widget
            self.held = True
            self.press = .44
            self.start = event.globalPosition()
            self.spot = event.position()+QPointF(widget.pos()-self.pos())
            self.started = monotonic()
            self.timer.start()
            self._tick()
        elif self.active is widget and self.held:
            if kind == QEvent.MouseMove and event.buttons() & Qt.LeftButton:
                self._drag(event)
            elif kind == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
                self._drag(event)
                self.held = False
                self.release = self.dx, self.dy, max(.78, self.press)
                self.started = monotonic()
                self.timer.start()
                if self.dragged:
                    # Dragging towards a neighbour is never a click on either one.
                    widget.setDown(False)
                    event.accept()
                    return True
            elif kind in (QEvent.WindowDeactivate, QEvent.UngrabMouse):
                self.cancel()
        return False

    def _shapes(self, moving):
        for button in self.buttons:
            if button.isHidden() or (self.selected_only and not button.isChecked()):
                continue
            box = QRectF(button.geometry().translated(-self.pos())).adjusted(.8, .8, -.8, -.8)
            if moving and button is self.active:
                squeeze = self.press
                # Stretch the leading edge while keeping type and glyphs rigid.
                shrink = min(box.width()*.035, 3.) * squeeze
                box.adjust(shrink + min(0., self.dx), 1.45*squeeze+min(0., self.dy),
                           -shrink + max(0., self.dx), -1.45*squeeze+max(0., self.dy))
                box.translate(self.dx*.34, self.dy*.36)
            yield (*box.getRect(), self.radius or box.height()*.5)

    def paintEvent(self, event):
        root = self.root
        if not root.layers:
            return
        origin = self.mapTo(root, QPoint())
        if self.panel:
            p = QPainter(self)
            try:
                p.setClipRegion(event.region())
                paint_bevel(p, self, root, origin, self.radius or 18, sliding=self.sliding)
            finally:
                p.end()
            return
        ratio = min(1.5, self.devicePixelRatioF())
        boxes = tuple(self._shapes(False))
        if not boxes or self.width() <= 1 or self.height() <= 1:
            return
        key = (root.layers[0].cacheKey(), root.size(), root.reading, None if self.sliding else origin,
               self.size(), boxes, ratio)
        if self._still is None or self._still[0] != key:
            self._still = key, prepare(root, origin, self.rect(), boxes, ratio=ratio,
                                      primary=self.primary, sliding=self.sliding)
        if isinstance(self._still[1], SlidingLens):
            self._still[1].move_to(root, origin)
        p = QPainter(self)
        try:
            if not self.passive and not any(b.isEnabled() for b in self.buttons):
                p.setOpacity(.68)
            if self.active is not None and root.motion.enabled:
                patch = self.rect().intersected(self._patch())
                if not patch.isEmpty():
                    p.setClipRegion(QRegion(self.rect()).subtracted(QRegion(patch)))
                    self._still[1].paint(p, self.rect(), root)
                    p.setClipping(False)
                    # Include the nearest edge of the neighbouring lens. When
                    # released the liquid bridge pinches off with the spring.
                    blend = min(18., math.hypot(self.dx, self.dy)*1.45)
                    light = (self.spot.x(), self.spot.y(), min(.94, abs(self.press)*.94))
                    tile = prepare(root, origin, patch, tuple(self._shapes(True)), ratio=ratio,
                                  blend=blend, light=light, primary=self.primary)
                    tile.paint(p, patch, root)
                    return
            self._still[1].paint(p, self.rect(), root)
        finally:
            p.end()
