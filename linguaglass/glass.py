"""Crystal glass for the control window. No desktop access or capture callbacks."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QImage, QLinearGradient, QPainter,
                           QPainterPath, QPen, QRadialGradient)
from PySide6.QtWidgets import QCheckBox, QFrame, QWidget

from .glass_motion import GlassMotion
from .glass_optics import paint_bevel, paint_frame, prepare
from .night_sky import NightSky


def _line(box, stops):
    gradient = QLinearGradient(*box)
    for pos, color in stops:
        gradient.setColorAt(pos, QColor(color))
    return gradient


def _sheen(painter, center, radius, shade, opacity):
    color = QColor(shade)
    color.setAlpha(opacity)
    g = QRadialGradient(QPointF(*center), radius)
    g.setColorAt(0, color)
    color.setAlpha(0)
    g.setColorAt(1, color)
    painter.fillRect(QRectF(0, 0, 1440, 960), g)


def _glint(p, center, angle, size):
    """Small, tapered reflection along a tangent, with a soft lens bloom."""
    p.save()
    p.translate(center)
    p.rotate(-angle)
    p.scale(size, size)
    for x, y, color in ((65, 26, "#6ae5ffff"), (39, 4, "#ffffffff"),
                        (2.2, 14, "#d5ffffff"), (5, 5, "#ffffffff")):
        p.save()
        p.scale(x, y)
        light = QRadialGradient(0, 0, 1)
        glow = QColor(color)
        peak = glow.alpha()
        for stop, fraction in ((0, 1), (.12, .85), (.3, .4), (.58, .1), (1, 0)):
            glow.setAlpha(round(peak * fraction))
            light.setColorAt(stop, glow)
        p.fillRect(QRectF(-1, -1, 2, 2), light)
        p.restore()
    p.restore()


def _backdrop(dark):
    """Draw the internal studio light once per appearance change."""
    image = QImage(1800, 1200, QImage.Format_RGB32)
    p = QPainter(image)
    try:
        p.scale(1.25, 1.25)
        p.setRenderHint(QPainter.Antialiasing)
        cool = ("#090f20", "#12213b", "#092f46") if dark else ("#b7cafa", "#d0eafb", "#80bfeb")
        p.fillRect(0, 0, 1440, 960, _line((350, 40, 1170, 910), list(zip((0, .52, 1), cool))))
        _sheen(p, (259, 247), 640, "#574980" if dark else "#e8d4fe", 121 if dark else 165)
        _sheen(p, (1260, 85), 565, "#037691" if dark else "#51d7ea", 156)
        _sheen(p, (824, 320), 435, "#070d1d" if dark else "#effbff", 135)

        # Each curved sheet is illuminated from the upper left. Highlights
        # narrow near the crest and spread across the body of the sheet.
        def sheet(start, segments, axis, stops, offset, focus):
            edge = QPainterPath(QPointF(*start))
            for segment in segments:
                edge.cubicTo(*segment)
            body = QPainterPath(edge)
            body.lineTo(1510, 1050)
            body.lineTo(-75, 1050)
            body.closeSubpath()
            p.fillPath(body, _line(axis, stops))
            p.save()
            p.setClipPath(body)
            rim = QColor("#8beaff" if dark else "#effdff")
            for i in range(18, 0, -1):
                rim.setAlpha(3 if i > 6 else 6)
                p.strokePath(edge, QPen(rim, offset * (4 * (i / 18) ** 2 + .03)))
            for width, color in ((20, "#1ed6e6ff"), (9, "#35a8faff"), (4, "#72faffff")):
                p.strokePath(edge, QPen(QColor(color), width))
            # Narrow reflections fan out as the curve tilts away.
            p.translate(1, 6)
            p.strokePath(edge, QPen(_line((170, 150, 1360, 710), [
                (0, "#00b1ccff"), (.26, "#8dedffff"), (.52, "#00fcfbff"),
                (.74, "#92cfffff"), (1, "#00a0c9ff")]), 1.4))
            p.restore()
            # Dark and light fringes meet where the sheet bends into the light.
            highlight = _line((0, 0, 1440, 0), [
                (0, "#34d9f5ff"), (.24, "#fcffffff"), (.46, "#45ccfcff"),
                (.67, "#e8ffffff"), (.85, "#52c0eaff"), (1, "#f3ffffff")])
            p.strokePath(edge, QPen(highlight, 1.65))
            _glint(p, edge.pointAtPercent(focus), edge.angleAtPercent(focus), 1.4)

        sheet((-72, 220), [(363, 97, 477, 733, 922, 491), (1180, 350, 1240, 92, 1505, 23)],
              (1378, 145, 848, 754),
              [(0, "#214e70"), (.32, "#143558"), (.62, "#152645"), (1, "#433c79")] if dark else
              [(0, "#54bbef"), (.32, "#86bafd"), (.62, "#b5c9fb"), (1, "#ae9ae8")],
              55, .794)
        _sheen(p, (754, 495), 462, "#0d142d" if dark else "#d9ecff", 132)
        sheet((-62, 853), [(318, 923, 504, 488, 898, 491), (1180, 493, 1250, 699, 1510, 367)],
              (460, 476, 1080, 913),
              [(0, "#4759a0"), (.3, "#343476"), (.64, "#133b64"), (1, "#133457")] if dark else
              [(0, "#bda3f4"), (.32, "#8aabf4"), (.68, "#75cfec"), (1, "#8f93ee")],
              24, .319)
        sheet((-72, 622), [(217, 443, 518, 784, 905, 703), (1267, 624, 1335, 244, 1505, 224)],
              (1090, 479, 862, 977),
              [(0, "#0c6988"), (.29, "#115675"), (.59, "#143155"), (.97, "#15152e")] if dark else
              [(0, "#30c6df"), (.29, "#71d8e8"), (.61, "#93c8f7"), (.97, "#c1b1f4")],
              46, .605)
        _sheen(p, (498, 900), 472, "#633d93" if dark else "#fac9ea", 102 if dark else 121)
        _sheen(p, (1360, 970), 537, "#080d20" if dark else "#caf6fa", 139)
    finally:
        p.end()
    # Downsample the decorative backdrop only. No widget or screen is captured.
    # Stagger the sample grids to soften bright curves without blocky edges.
    blur = image
    for width in (378, 165, 294, 186, 348, 720):
        blur = blur.scaled(width, width * 2 // 3, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    return image, blur


def _expose(image, dark):
    """Compress highlights/shadows once per artwork frame, never per lens.

    A fixed curve keeps the type legible even through a cut to white or black.
    Avoid per-frame auto-exposure (a passing light would pulse the whole UI).
    Map straight colors so semitransparent edges retain their coverage.
    """
    import cv2
    import numpy as np
    x = np.arange(256, dtype=np.float32)
    value = x if dark else 255-x
    channel = value / (1+value/(190 if dark else 155))
    if not dark:
        channel = 255-channel
    lut = np.stack((channel, channel, channel, x), axis=1).round().astype(np.uint8)
    straight = image.convertToFormat(QImage.Format_ARGB32)
    src = np.ndarray((image.height(), image.width(), 4), dtype=np.uint8,
                     buffer=straight.constBits(), strides=(straight.bytesPerLine(),4,1))
    pixels = cv2.LUT(src, lut.reshape(256, 1, 4))
    result = QImage(pixels.data, image.width(), image.height(), pixels.strides[0],
                    QImage.Format_ARGB32)
    return result.convertToFormat(QImage.Format_ARGB32_Premultiplied)


class Workspace(QWidget):
    backgroundChanged = Signal()
    layers = None
    dark = False
    reading = False

    def __init__(self):
        super().__init__()
        self.rows = []
        self.motion = GlassMotion(self)
        self.sky = NightSky(self)
        self._art = self._live = None
        self._scrolls = []

    def register_scroll(self, scroll):
        # Qt's scroll blit could otherwise carry the old background along
        # with the moving controls instead of looking through them.
        self._scrolls.append((scroll, scroll.viewport().autoFillBackground(),
                              scroll.widget().autoFillBackground()))
        for row in self.rows:
            if scroll.widget().isAncestorOf(row):
                row.sliding = True

        def moved():
            if self.layers and scroll.isVisible():
                scroll.viewport().update()
        scroll.verticalScrollBar().valueChanged.connect(moved)
        scroll.horizontalScrollBar().valueChanged.connect(moved)

    def live_frame(self):
        if self.layers:
            return self.sky.frame() if self.sky.plate is not None else self._live
        return None

    def set_live_frame(self, image):
        """Receive only app artwork, never controls, desktop pixels or translations."""
        self._art = self._live = None
        if self.layers and image is not None and not image.isNull():
            self._art = QImage(image)
            self._live = _expose(self._art, self.dark)
        self.refresh_background()

    def refresh_background(self):
        # A graphics effect may cache its source even if its parent is dirty.
        self.update()
        self.backgroundChanged.emit()
        for pane in self.findChildren(Pane):
            if pane.isVisible() and pane.graphicsEffect() is not None:
                pane.update()

    def change_page(self, index):
        self.motion.reset()
        for row in self.rows:
            row.cancel()
        # Defocus glints behind dense settings, history and terminology text.
        self.reading = index != 0
        if self.layers:
            self.refresh_background()

    def heightForWidth(self, width):
        # Hidden pages must not push navigation off the visible desktop.
        return self.minimumSizeHint().height()

    def set_surface(self, enabled, dark):
        self.motion.reset()
        self.sky.arm(bool(enabled and dark))
        if not enabled:
            self._art = self._live = None
            self.motion.configure(False, "off")
        if enabled == bool(self.layers) and (not enabled or self.dark == dark):
            return
        self.dark = dark
        if self._art is not None:
            self._live = _expose(self._art, dark)
        self.layers = _backdrop(dark) if enabled else None
        self.setStyleSheet(_glass_style(dark) if enabled else "")
        for scroll, view_bg, content_bg in self._scrolls:
            scroll.viewport().setAutoFillBackground(not enabled and view_bg)
            scroll.widget().setAutoFillBackground(not enabled and content_bg)
        for row in self.rows:
            row.cancel()
            row.sync()
        for pane in self.findChildren(Pane):
            pane._bevel = None
        self.update()

    def paintEvent(self, event):
        if not self.layers:
            return super().paintEvent(event)
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(self.rect(), self.layers[0])
            if self.reading:
                p.setOpacity(.61)
                p.drawImage(self.rect(), self.layers[1])
                p.setOpacity(1)
            paint_frame(p, self, QPoint(), self.rect())
        finally:
            p.end()


class Pane(QFrame):
    """Frosted image registered to the workspace, with a reflective bevel."""
    def __init__(self, workspace, name):
        super().__init__()
        self.root = workspace
        self.setObjectName(name)

    def paintEvent(self, event):
        root = self.root
        if not root.layers:
            return super().paintEvent(event)
        dark = root.dark
        side = self.objectName() == "sidebar"
        p = QPainter(self)
        try:
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            box = QRectF(self.rect())
            panel = QPainterPath()
            if side:
                panel.addRect(box)
            else:
                panel.addRoundedRect(box.adjusted(.7, .7, -.7, -.7), 23, 23)
            p.setClipPath(panel)
            origin = self.mapTo(root, QPoint())
            blurred = root.layers[1]
            sx = blurred.width() / max(root.width(), 1)
            sy = blurred.height() / max(root.height(), 1)
            sample = QRectF(origin.x()*sx, origin.y()*sy, box.width()*sx, box.height()*sy)
            p.drawImage(box, blurred, sample)
            paint_frame(p, root, origin, box, opacity=.93)
            if side:
                tint = ("#7412192c", "#6509152a") if dark else ("#50effaff", "#35c7e7ff")
                p.fillRect(box, _line((0, 0, 0, box.height()), [(0, tint[0]), (1, tint[1])]))
                p.fillRect(QRectF(box.width()-1, 0, 1, box.height()), QColor("#32ffffff" if dark else "#bfffffff"))
                return
            coat = ("#60334c71", "#500b1326", "#6105142c", "#3716577e") if dark else (
                    "#5cbce7ff", "#3ce1f4ff", "#26ddf8ff", "#3e8ad0ff")
            p.fillRect(box, _line((0, 0, 0, box.height()), list(zip((0, .14, .77, 1), coat))))
            # Wide diagonal studio reflection. Keep the text layer crisp.
            p.fillRect(box, _line((0, 0, box.width(), box.height() * 1.8), [
                (0, "#36ffffff"), (.17, "#12ffffff"), (.19, "#04ffffff"),
                (.54, "#00ffffff"), (.55, "#18ffffff"), (.69, "#00ffffff"),
                (.95, "#05ffffff"), (1, "#3c9dfdff")]))
            paint_bevel(p, self, root, origin, 23)
        finally:
            p.end()


class GlassSwitch(QCheckBox):
    """Native keyboard semantics with a compact, theme-aware switch."""
    def __init__(self, root=None):
        super().__init__("晶透玻璃")
        self.root, self._rail = root, None
        self.setAccessibleName(self.text())
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumSize(112, 32)

    def sizeHint(self):
        return QSize(max(112, self.fontMetrics().horizontalAdvance(self.text())+56), 32)

    def hitButton(self, point):
        return self.rect().contains(point)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        ink = self.palette().windowText().color()
        dark = ink.lightness() > 128
        on = self.isChecked()
        p.setPen(ink)
        p.drawText(self.rect().adjusted(0, 0, -52, 0), Qt.AlignLeft | Qt.AlignVCenter, self.text())
        rail = QRectF(self.width()-44, (self.height()-23)/2, 42, 23)
        fill = QColor(("#62d8ba" if dark else "#137760") if on else ("#646770" if dark else "#939ba6"))
        if self.underMouse():
            fill = fill.lighter(108)
        if on and self.root is not None and self.root.layers:
            origin = self.mapTo(self.root, QPoint())
            rect = rail.toAlignedRect()
            ratio = min(1.5, self.devicePixelRatioF())
            key = (origin, rail, ratio, self.root.size(), self.root.layers[0].cacheKey())
            if not self._rail or self._rail[0] != key:
                self._rail = key, prepare(self.root, origin, rect, [(*rail.getRect(), 11.5)],
                                          ratio=ratio, narrow=True)
            self._rail[1].paint(p, rect, self.root)
            fill.setAlpha(157)
        else:
            self._rail = None
        p.setBrush(fill)
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(rail, 12, 12)
        p.setBrush(QColor("#102723" if dark and on else "#ffffff"))
        p.drawEllipse(QPointF(rail.x() + (30.5 if on else 11.5), rail.center().y()), 8.8, 8.8)
        if self.hasFocus():
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(ink, 1))
            p.drawRoundedRect(rail.adjusted(-2,-2,2,2), 14, 14)
        p.end()


def _glass_style(dark):
    # This sheet is installed on the workspace only, never on QApplication.
    if dark:
        muted, line, pane = "#dfecff", "rgba(230,244,255,36)", "rgba(9,20,42,111)"
        selected, hover = "rgba(191,227,255,45)", "rgba(187,222,250,26)"
        edge, tint = "rgba(215,237,255,70)", "rgba(26,40,55,135)"
        shine, shade = "rgba(245,251,255,60)", "rgba(22,35,68,75)"
        primary, primary_hover = "#f0f6fb", "#d6f2fb"
    else:
        muted, line, pane = "#243e5b", "rgba(50,74,104,33)", "rgba(225,244,255,73)"
        selected, hover = "rgba(244,255,255,101)", "rgba(227,252,255,80)"
        edge, tint = "rgba(255,255,255,239)", "rgba(243,248,255,128)"
        shine, shade = "rgba(247,255,255,139)", "rgba(183,227,255,36)"
        primary, primary_hover = "#0f2543", "#254155"
    gleam = f"qlineargradient(x1:0,y1:0,x2:0.12,y2:1,stop:0 {shine},stop:1 {shade})"
    return f"""
    QWidget#root, QFrame#sidebar, QFrame#composer, QWidget#livePage, QWidget#recordPage,
    QScrollArea#settingsPage, QWidget#settingsViewport, QWidget#settingsContent,
    QTabWidget#glossaryTabs, QTabWidget#glossaryTabs QTabBar,
    QTabWidget#glossaryTabs QTabBar::tab, QTabWidget#glossaryTabs QScrollArea,
    QTabWidget#glossaryTabs QScrollArea > QWidget, QTabWidget#glossaryTabs QScrollArea > QWidget > QWidget,
    QWidget#packContent {{ background: transparent; }}
    QFrame#composer {{ border: 1px solid transparent; }}
    QTabWidget#glossaryTabs::pane {{ background: {pane}; border-top: 1px solid {line}; }}
    QWidget#settingsInner, QWidget#recordPage QPlainTextEdit {{
        background: {pane}; border: 1px solid {edge}; border-radius: 19px; }}
    QFrame#divider {{ background: {line}; }}
    QLabel#muted, QLabel#status, QLabel#metric, QFrame#composer QComboBox#placement,
    QFrame#composer QComboBox:disabled, QTabWidget#glossaryTabs QTabBar::tab:!selected {{ color: {muted}; }}
    QTabWidget#glossaryTabs QTabBar::tab:selected {{ color: {'#f4f8ff' if dark else '#152437'}; }}
    QWidget#settingsInner QComboBox:enabled, QWidget#settingsInner QPushButton:enabled,
    QLineEdit#termSearch, QPushButton#chip {{
        background: {gleam}; border: 1px solid {edge}; }}
    QWidget#settingsInner QComboBox:enabled:hover, QWidget#settingsInner QPushButton:enabled:hover {{
        background: {selected}; border-color: {muted}; }}
    QWidget#settingsInner QComboBox:focus, QWidget#settingsInner QPushButton:focus,
    QLineEdit#termSearch:focus {{ border-color: {muted}; }}
    QPushButton#nav:checked, QPushButton#tool:checked {{ background: {selected}; border: 1px solid {edge}; }}
    QPushButton#nav:!checked:hover, QPushButton#recent:hover, QPushButton#tool:!checked:hover,
    QPushButton#chip:hover,QComboBox#themeSelect:hover {{ background: {hover}; }}
    QFrame#composer QComboBox:enabled:hover, QFrame#composer QPushButton#tool:hover {{ background: {tint}; }}
    QPushButton#chip:pressed {{ background: {selected}; }}
    QPushButton#chip:focus, QPushButton#nav:focus, QPushButton#tool:focus {{ border-color: {muted}; }}
    QFrame#composer QPushButton#primary:enabled {{ background: {primary}; border-color: {primary}; }}
    QFrame#composer QPushButton#primary:enabled:hover {{ background: {primary_hover}; }}
    QWidget#root QPushButton[liquid="true"]:enabled,
    QWidget#root QPushButton[liquid="true"]:enabled:pressed,
    QWidget#root QFrame#composer QPushButton[liquid="true"]:enabled,
    QWidget#root QFrame#composer QPushButton[liquid="true"]:enabled:hover {{
        background: transparent; border-color: transparent; }}
    QWidget#root QPushButton#tool[liquid="true"]:checked {{
        background: {selected}; border-color: {edge}; border-radius: 17px; }}
    QWidget#root QPushButton[liquid="true"]:focus {{ border-color: {muted}; }}
    QWidget#root QWidget#settingsInner, QWidget#root QTabWidget#glossaryTabs::pane {{
        background: {'rgba(5,14,31,53)' if dark else 'rgba(241,250,255,54)'}; }}
    QWidget#root QTabWidget#glossaryTabs QTableView#termTable {{
        background: {pane}; alternate-background-color: {hover};
        gridline-color: {line}; border-color: {edge}; }}
    QWidget#root QTabWidget#glossaryTabs QTableView#termTable QHeaderView,
    QWidget#root QTabWidget#glossaryTabs QTableView#termTable QHeaderView::section {{
        background: {pane}; border-color: {line}; }}
    QWidget#root QWidget#settingsInner QPushButton[liquid="true"]:enabled,
    QWidget#root QWidget#settingsInner QComboBox[liquid="true"],
    QWidget#root QTabWidget#glossaryTabs QPushButton[liquid="true"]:enabled,
    QWidget#root QTabWidget#glossaryTabs QPushButton#primary[liquid="true"]:enabled,
    QWidget#root QTabWidget#glossaryTabs QComboBox[liquid="true"],
    QWidget#root QComboBox#themeSelect[liquid="true"],
    QWidget#root QLineEdit#termSearch[liquid="true"] {{
        background: transparent; border-color: transparent; }}
    QWidget#root QTabWidget#glossaryTabs QPushButton[liquid="true"]:disabled,
    QWidget#root QWidget#settingsInner QPushButton[liquid="true"]:disabled {{
        background: {hover}; border-color: {line}; }}
    QWidget#root QWidget#settingsInner QPushButton[liquid="true"]:focus,
    QWidget#root QTabWidget#glossaryTabs QPushButton[liquid="true"]:focus,
    QWidget#root QWidget#settingsInner QComboBox[liquid="true"]:focus,
    QWidget#root QTabWidget#glossaryTabs QComboBox[liquid="true"]:focus,
    QWidget#root QLineEdit#termSearch[liquid="true"]:focus {{ border-color: {muted}; }}
    """

