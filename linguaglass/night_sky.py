"""Short-lived artwork for the dark workspace. No native shortcuts or desktop input."""
from __future__ import annotations

from dataclasses import dataclass
from math import cos, exp, pi, sin
from random import Random
from time import monotonic

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (QColor, QImage, QLinearGradient, QPainter,
                           QPainterPath, QPen, QRadialGradient)
from PySide6.QtWidgets import QApplication, QWidget


def _fade(t):
    x = min(1., max(0., t))
    return x*x*(3.-2.*x)


def _color(rgb, alpha):
    c = QColor(rgb)
    c.setAlphaF(min(1., max(0., alpha)))
    return c


def _glow(p, x, y, rx, ry, rgb, alpha):
    p.save()
    p.translate(x, y)
    p.scale(rx, ry)
    g = QRadialGradient(0, 0, 1)
    for stop, gain in ((0., 1.), (.085, .77), (.26, .37), (.58, .085), (1., 0.)):
        g.setColorAt(stop, _color(rgb, gain*alpha))
    p.fillRect(QRectF(-1, -1, 2, 2), g)
    p.restore()


def _sky(seed):
    """Cache several hundred faint points and the angled band of stardust once."""
    r = Random(seed)
    image = QImage(1440, 960, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    p = QPainter(image)
    try:
        p.setRenderHint(QPainter.Antialiasing)
        sky = QLinearGradient(420, 0, 815, 960)
        for t, c in ((0, "#c202061c"), (.42, "#9410092d"), (1, "#9c081531")):
            sky.setColorAt(t, QColor(c))
        p.fillRect(image.rect(), sky)
        p.setCompositionMode(QPainter.CompositionMode_Plus)
        p.save()
        p.translate(900, 397)
        p.rotate(-34)
        for x, y, rx, ry, color, strength in (
                (310, -100, 560, 225, "#00599e", .49), (280, 10, 420, 80, "#3496db", .20),
                (130, -60, 465, 172, "#6975f0", .27), (-200, 68, 820, 97, "#8182eb", .23),
                (-452, 58, 520, 180, "#9153c7", .34), (20, 20, 560, 13, "#89cfff", .09)):
            _glow(p, x, y, rx, ry, color, strength)
        p.restore()
        p.setPen(Qt.NoPen)
        for i in range(1420):
            x = r.uniform(0, 1440)
            y = r.uniform(0, 960) if i < 620 else 397-(x-900)*.66 + r.gauss(0, 99)
            size = .38 + r.random()**5 * .94
            tint = r.choice(("#82b5ff", "#ffffff", "#bacbff", "#ebcfff"))
            p.setBrush(_color(tint, r.uniform(.18, .66)))
            p.drawEllipse(QPointF(x, y), size, size)
            if size > 1.27:
                _glow(p, x, y, 9, 9, tint, .30)
    finally:
        p.end()
    return image


@dataclass(frozen=True)
class Streak:
    birth: float
    life: float
    x: float
    y: float
    angle: float
    distance: float
    size: float
    tint: str
    phase: float

    def draw(self, p, now, width, height, intensity):
        t = (now-self.birth)/self.life
        if not 0 < t < 1.36:
            return
        # Entry is fast. The head slows slightly as it fragments, leaving
        # a fading column in its wake. Distances are in viewport fractions.
        flight = t*(1.14-.14*t)
        radius = self.size*min(1.25, max(.64, min(width/1100, height/750)))
        length = self.distance*width*min(flight, .39)*_fade((1.36-t)/.45)
        if length < 1:
            return
        fade = intensity*_fade(t/.16)*_fade((1.36-t)/.52)
        head = _fade((1.08-t)/.28)
        p.save()
        p.translate(self.x*width, self.y*height)
        p.rotate(-self.angle)
        p.translate(-self.distance*width*flight, 0)
        # Four tapered layers. The warm white spine gives way to the
        # ionised blue/purple afterglow over the length of the tail.
        p.setOpacity(fade)
        for span, strength, color in ((6.3, .064, self.tint), (2.65, .17, self.tint),
                                      (1.1, .72, self.tint), (.41, .94, "#faffff")):
            w = span*radius
            path = QPainterPath(QPointF(0, -w))
            path.quadTo(.4*length, -.52*w, length, 0)
            path.quadTo(.4*length, .52*w, 0, w)
            path.closeSubpath()
            g = QLinearGradient(0, 0, length, 0)
            for stop, level in ((0, .36+.64*head), (.13, .89), (.45, .37), (1, 0)):
                g.setColorAt(stop, _color(color, level*strength))
            p.fillPath(path, g)
        if head > 0:
            p.setOpacity(fade*head)
            flash = 1.+.42*exp(-((t-.62)/.07)**2)
            s = radius*flash
            _glow(p, 2*s, 0, 29*s, 12*s, self.tint, .76)
            _glow(p, 0, 0, 7*s, 4*s, "#d7fcff", 1.)
            p.setBrush(QColor("#fcffff"))
            p.setPen(Qt.NoPen)
            p.drawEllipse(QPointF(), 1.7*s, .9*s)
            if self.size > 1.45:
                _glow(p, 0, 0, .68*s, 10*s, "#edfaff", .66)
                _glow(p, 0, 0, 21*s, .64*s, "#efffff", .95)
        if self.size > 1.1:
            for n in range(13):
                age = (t*2.1+n*.381+self.phase) % 1
                x = length*.61*age
                y = sin(n*37+self.phase)*(1.+age*age*8.)*radius
                p.setOpacity(fade*(1-age)**2*.86)
                p.setPen(QPen(QColor(self.tint), radius*(1-age*.75), Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(x, y), QPointF(x+1+5*(1-age), y))
        p.restore()


class NightSky(QWidget):
    """A child behind the controls. Input is restricted to the owner's Qt window."""

    duration = 8.2

    def __init__(self, root):
        super().__init__(root)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.hide()
        self.armed = False
        self.keys = set()
        self.plate = None
        self.streaks = self.stars = ()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.setInterval(25)
        self.timer.timeout.connect(self.advance)
        self.elapsed = 0.
        self._frame = self._frame_key = None

    def arm(self, enabled):
        if self.armed == enabled:
            return
        self.armed = enabled
        app = QApplication.instance()
        if enabled:
            app.installEventFilter(self)
        else:
            app.removeEventFilter(self)
            self.stop()

    def stop(self, *, reset=True):
        if reset:
            self.keys.clear()
        was_active = self.plate is not None
        self.timer.stop()
        self.hide()
        self._frame = self._frame_key = None
        if was_active:
            self.parentWidget().refresh_background()
        self.plate = None
        self.streaks = self.stars = ()

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind in (QEvent.WindowDeactivate, QEvent.Hide):
            if obj is self.window() or obj is self.parentWidget():
                self.stop()
        elif kind == QEvent.Resize and obj is self.parentWidget() and self.timer.isActive():
            self.setGeometry(obj.rect())
        elif kind in (QEvent.KeyPress, QEvent.KeyRelease):
            if (not isinstance(obj, QWidget) or obj.window() is not self.window()
                    or not self.parentWidget().isVisible() or event.isAutoRepeat()):
                return False
            key = event.key()
            if kind == QEvent.KeyRelease:
                if key == Qt.Key_Control:
                    self.keys.clear()
                else:
                    self.keys.discard(key)
            elif key == Qt.Key_Escape and self.timer.isActive():
                self.stop()
                return True
            elif key in (Qt.Key_D, Qt.Key_Y) and event.modifiers() == Qt.ControlModifier:
                if key not in self.keys:
                    self.keys.add(key)
                    if len(self.keys) == 2:
                        if not self.timer.isActive():
                            self.begin()
                        return True
            elif key != Qt.Key_Control:
                self.keys.clear()
        return False

    def begin(self, seed=None):
        root = self.parentWidget()
        if not self.armed or not root.layers or not root.dark or not root.isVisible():
            return
        r = Random(seed)
        self.plate = _sky(r.getrandbits(32))
        self.stars = [(r.uniform(.05, .99), r.uniform(.04, .96), r.uniform(1, 2.8),
                       r.uniform(0, 6.28), r.uniform(2., 5.)) for _ in range(26)]
        tones = ("#6fe3ff", "#80b4ff", "#bdabff", "#89edff", "#f9ddab")
        self.streaks = [Streak(r.uniform(.28, 6.78), r.uniform(.52, .97),
                               r.uniform(.24, 1.21), r.uniform(-.09, .8),
                               r.uniform(29, 39), r.uniform(.19, .46),
                               r.uniform(.42, 1.29), r.choice(tones), r.random())
                        for _ in range(67)]
        for i, (start, x, y, speed, size) in enumerate((
                (.21, .92, .02, .56, 1.66), (1.42, 1.09, .23, .67, 2.38),
                (2.64, .67, -.06, .55, 1.51), (3.51, 1.04, .01, .76, 2.47),
                (4.5, .86, .46, .55, 1.79), (5.27, .72, .02, .39, 1.66),
                (6.15, 1.09, .13, .81, 2.66))):
            self.streaks.append(Streak(start, 1.32, x, y, 34.5, speed, size,
                                       tones[i % len(tones)], r.random()))
        self.setGeometry(root.rect())
        self.lower()
        self.elapsed = 0.
        self.started = monotonic()
        self.show()
        self._frame_key = None
        self.parentWidget().refresh_background()
        self.timer.start()

    def advance(self):
        self.elapsed = monotonic()-self.started
        if self.elapsed >= self.duration or not self.isVisible() or self.window().isMinimized():
            self.stop(reset=False)
        else:
            self.parentWidget().refresh_background()

    def frame(self):
        """Rasterize the decorative layer once per tick for every optical surface."""
        if self.plate is None or not self.isVisible() or self.size().isEmpty():
            return None
        root = self.parentWidget()
        t = self.elapsed
        wallpaper = root._live
        key = (t, self.size(), self.plate.cacheKey(), root.reading, self.devicePixelRatioF(),
               wallpaper.cacheKey() if wallpaper is not None else None)
        if self._frame_key == key:
            return self._frame
        # Paint in workspace coordinates even at a fractional screen scale.
        scale = min(self.devicePixelRatioF(), 1.4, 1950/self.width(), 1400/self.height())
        size = self.size()*scale
        if self._frame is None or self._frame.size() != size:
            self._frame = QImage(size, QImage.Format_ARGB32_Premultiplied)
        self._frame.fill(Qt.transparent)
        p = QPainter(self._frame)
        try:
            p.scale(size.width()/self.width(), size.height()/self.height())
            p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
            mix = _fade(t/.67)*_fade((self.duration-t)/1.04)
            if root.reading:
                mix *= .84
            if wallpaper is not None:
                p.drawImage(self.rect(), wallpaper)
            p.setOpacity(mix*(.64 if wallpaper is not None else 1.))
            p.drawImage(self.rect(), self.plate)
            for x, y, speed, phase, size in self.stars:
                strength = (.5+.5*sin(t*speed+phase))**4
                if strength < .025:
                    continue
                p.setOpacity(strength*mix)
                u, v = x*self.width(), y*self.height()
                _glow(p, u, v, size*3.2, size*3.2, "#70adff", .54)
                _glow(p, u, v, size*2.1, 1, "#dbf6ff", .96)
                _glow(p, u, v, 1, size*2.1, "#edfaff", .96)
            for streak in self.streaks:
                streak.draw(p, t, self.width(), self.height(), mix)
        finally:
            p.end()
        self._frame_key = key
        return self._frame

    def paintEvent(self, event):
        # Workspace owns the shared image. Painting here as well would
        # project straight streaks across the already refracted edges.
        pass
