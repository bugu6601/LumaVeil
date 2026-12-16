"""A local, CPU-rendered lens over the application's own decorative texture.

All distances are in logical pixels. No QWidget, native window or desktop
pixels enter this pass. Text and icons are painted later by ordinary Qt controls.
"""
from __future__ import annotations

import numpy as np
from PySide6.QtCore import QRect, QRectF
from PySide6.QtGui import QImage


def _distance(x, y, box):
    left, top, width, height, radius = box
    radius = min(radius, width*.5, height*.5)
    dx = np.abs(x - (left + width*.5)) - (width*.5 - radius)
    dy = np.abs(y - (top + height*.5)) - (height*.5 - radius)
    return (np.hypot(np.maximum(dx, 0), np.maximum(dy, 0))
            + np.minimum(np.maximum(dx, dy), 0) - radius)


def field(x, y, boxes, blend):
    """Smooth union of the two nearest surfaces. The neck has one continuous normal."""
    distance = _distance(x, y, boxes[0])
    for rect in boxes[1:]:
        other = _distance(x, y, rect)
        if blend > 0:
            t = np.maximum(blend - np.abs(other-distance), 0)
            distance = np.minimum(distance, other) - (.25 / blend)*t*t
        else:
            distance = np.minimum(distance, other)
    return distance


def _sample(texture, u, v, root):
    import cv2
    height, width = texture.height(), texture.width()
    pixels = np.frombuffer(texture.constBits(), np.uint8).reshape(height, width, 4)
    # The studio plate is opaque RGB32 (BGRA byte order on Windows).
    return cv2.remap(pixels, u*(width/max(1, root.width()))-.5,
                     v*(height/max(1, root.height()))-.5, cv2.INTER_LINEAR,
                     borderMode=cv2.BORDER_REFLECT_101)


def _sat(x):
    return np.clip(x, 0., 1.)


def _tint(rgb, color, weight):
    for channel, value in zip(rgb, color):
        channel += (value - channel)*weight
    if len(rgb) == 4:
        # The extra plane is the fraction of the plate still transmitted.
        rgb[3] *= 1-weight


def paint_frame(painter, root, origin, rect, opacity=1.):
    """Draw a flat part of the current workspace frame in local coordinates."""
    frame = root.live_frame()
    if frame is None:
        return
    sx = frame.width()/max(1,root.width())
    sy = frame.height()/max(1,root.height())
    src = QRectF((origin.x()+rect.x())*sx, (origin.y()+rect.y())*sy,
                 rect.width()*sx, rect.height()*sy)
    painter.save()
    painter.setOpacity(opacity*painter.opacity())
    painter.drawImage(QRectF(rect), frame, src)
    painter.restore()


class Lens:
    """Reuse static material, light and ray geometry across background frames."""

    def __init__(self, image, u=None, v=None, transmission=None):
        self.image = image
        self.maps = None
        self.scale = None
        if u is not None:
            # Dynamic detail needs at most one sample per logical pixel on
            # HiDPI. Retain full resolution on the static polished rim.
            import cv2
            size = (max(1,round(image.width()/image.devicePixelRatio())),
                    max(1,round(image.height()/image.devicePixelRatio())))
            if size != (image.width(), image.height()):
                u = cv2.resize(u, size, interpolation=cv2.INTER_LINEAR)
                v = cv2.resize(v, size, interpolation=cv2.INTER_LINEAR)
                transmission = cv2.resize(transmission, size, interpolation=cv2.INTER_AREA)
            self.u, self.v = u, v
            alpha = np.asarray(_sat(transmission)*255+.5, np.uint8)
            self.transmission = cv2.merge([alpha]*4)
        else:
            self.u = None

    def paint(self, painter, rect, root):
        painter.drawImage(QRectF(rect), self.image)
        frame = root.live_frame()
        if frame is None or self.u is None:
            return
        import cv2
        # Convert to a fixed-point map only if geometry or texture size changed.
        scale = (frame.width()/max(1,root.width()), frame.height()/max(1,root.height()))
        if scale != self.scale:
            self.maps = cv2.convertMaps(self.u*scale[0]-.5, self.v*scale[1]-.5, cv2.CV_16SC2)
            self.scale = scale
        pixels = np.ndarray((frame.height(),frame.width(),4), dtype=np.uint8,
                            buffer=frame.constBits(), strides=(frame.bytesPerLine(),4,1))
        warped = cv2.remap(pixels, *self.maps, cv2.INTER_LINEAR,
                           borderMode=cv2.BORDER_REFLECT_101)
        # Premultiplied transmission avoids dark fringes around small bright trails.
        cv2.multiply(warped, self.transmission, dst=warped, scale=1/255.)
        image = QImage(warped.data, warped.shape[1], warped.shape[0],
                       warped.strides[0], QImage.Format_ARGB32_Premultiplied)
        painter.drawImage(QRectF(rect), image)


class SlidingLens(Lens):
    """A scrolling control only needs to translate its cached optical rays.

    Reflections are additive. The remaining light is a weighted sum of the
    sharp and soft plates. Store all three contributions at the original
    precision of the rendered glass, without keeping prior background frames.
    """
    def __init__(self, root, origin, image, u, v, transmission, gain, blur):
        import cv2
        super().__init__(image, u, v, transmission)
        self._base = self._pos = origin
        self._rays = u, v
        self._coating = np.frombuffer(image.constBits(), np.uint8).reshape(
            image.height(), image.width(), 4).copy()
        self._weights = []
        for weight in ([gain] if blur is None else [gain*(1-blur), gain*blur]):
            channel = np.asarray(_sat(weight)*255+.5, np.uint8)
            self._weights.append(cv2.merge((channel, channel, channel, np.zeros_like(channel))))
        self._sample_plates(root, 0, 0)

    def _sample_plates(self, root, dx, dy):
        import cv2
        u, v = self._rays
        u, v = u+dx, v+dy
        pixels = np.frombuffer(self.image.bits(), np.uint8).reshape(self._coating.shape)
        np.copyto(pixels, self._coating)
        for layer, weight in zip(root.layers, self._weights):
            plate = _sample(layer, u, v, root)
            cv2.multiply(plate, weight, dst=plate, scale=1/255.)
            cv2.add(pixels, plate, dst=pixels)
        if u.shape != self.u.shape:
            size = (self.u.shape[1], self.u.shape[0])
            u, v = cv2.resize(u, size), cv2.resize(v, size)
        self.u, self.v = u, v
        self.scale = None

    def move_to(self, root, origin):
        if origin != self._pos:
            offset = origin-self._base
            self._sample_plates(root, offset.x(), offset.y())
            self._pos = origin


def render(root, origin, region, boxes, **kwargs):
    """Materialize a single image for standalone optical previews."""
    lens = prepare(root, origin, region, boxes, **kwargs)
    if not getattr(root, "live_frame", None) or root.live_frame() is None:
        return lens.image
    from PySide6.QtGui import QPainter
    image = QImage(lens.image.size(), QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(lens.image.devicePixelRatio())
    image.fill(0)
    p = QPainter(image)
    try:
        lens.paint(p, QRectF(0, 0, region.width(), region.height()), root)
    finally:
        p.end()
    return image


def prepare(root, origin, region, boxes, *, ratio=1., blend=0., light=None,
           panel=False, primary=False, narrow=False, sliding=False):
    """Render a small movable patch. Boxes and light share the local coordinate system."""
    ratio = min(2., max(1., ratio))
    width = max(1, round(region.width()*ratio))
    height = max(1, round(region.height()*ratio))
    # Include a one-texel gutter so derivatives also agree across panel corners.
    x = (np.arange(-1, width+1, dtype=np.float32)[None, :]+.5)*(region.width()/width)+region.x()
    y = (np.arange(-1, height+1, dtype=np.float32)[:, None]+.5)*(region.height()/height)+region.y()
    boxes = [b for b in boxes if b[0] < region.right()+30 and b[0]+b[2] > region.x()-30]
    if not boxes:
        blank = QImage(width, height, QImage.Format_ARGB32)
        blank.fill(0)
        return Lens(blank)
    d = field(x, y, boxes, blend)
    nx, ny = d[1:-1, 2:]-d[1:-1, :-2], d[2:, 1:-1]-d[:-2, 1:-1]
    inv = 1. / np.maximum(.001, np.hypot(nx, ny))
    nx *= inv
    ny *= inv
    d = d[1:-1, 1:-1]
    x, y = x[:, 1:-1], y[1:-1]
    # Rounded bevel. The refracted ray approaches the incident ray smoothly
    # at the end of the bevel, so straight lines don't break into stair steps.
    bevel = 4.5 if narrow else 12. if panel else 8.
    t = _sat(1+d/bevel)
    slope = t*t*(3 - 2*t)
    # Snell's law for air to glass (n=1.48), with a finite grazing angle.
    sin_i = .974*slope
    sin_r = sin_i / 1.48
    bend = sin_i*np.sqrt(1-sin_r*sin_r) - sin_r*np.sqrt(1-sin_i*sin_i)
    shift = (6. if narrow else 20. if panel else 12.)*bend / np.sqrt(1-bend*bend)
    u, v = x + origin.x() - nx*shift, y + origin.y() - ny*shift
    sharp, soft = root.layers
    blur = None if panel else (.68 if root.reading else .42)*(1-slope)
    if sliding:
        pixels = np.empty((height, width, 4), np.uint8)
        rgb = np.zeros((4, height, width), dtype=np.float32)
        rgb[3] = 1.
    else:
        pixels = _sample(sharp, u, v, root)
        rgb = np.ascontiguousarray(pixels[:, :, :3].transpose(2, 0, 1), dtype=np.float32)
        if not panel:
            haze = _sample(soft, u, v, root)[:, :, :3].transpose(2, 0, 1)
            _tint(rgb, haze, blur)
    dark = root.dark
    if primary:
        _tint(rgb, (255, 246, 239) if dark else (64, 32, 12), .94-.28*slope)
    elif not panel:
        _tint(rgb, (72, 42, 24) if dark else (255, 251, 248), .23-.12*slope)
        rgb[:3] += (13 if dark else 4)*(1-slope)

    # Overhead softbox plus a nearby moving light during a press/drag.
    lx, ly = (root.width()*.29-origin.x()-x, -root.height()*.23-origin.y()-y)
    if light is not None:
        px, py, power = light
        # Fade the moving light before the edge of the local repaint. The
        # adjacent button may extend well beyond this patch.
        falloff = _sat((region.width()*.5 - np.abs(x-(region.x()+region.width()*.5))-4)/31)
        power = power*falloff*falloff*(3-2*falloff)
        lx = lx*((1-power)/max(1, root.width())) + (px-x)*(power/40)
        ly = ly*((1-power)/max(1, root.width())) + (py-y-32)*(power/40)
    diffuse = (nx*lx + ny*ly)/np.maximum(.01, np.hypot(lx, ly))
    specular = _sat(diffuse)**6
    reflection = _sat(-diffuse)**4
    # Fine top edge, a displaced return on the inside face, then a weak
    # blue caustic. No dark outline is drawn.
    rim = np.exp(-((d+.69)/.72)**2)
    bounce = np.exp(-((d+2.3+.85*diffuse)/1.1)**2)
    rgb *= 1 - .105*slope*(1-.72*specular)
    _tint(rgb, (255, 238, 175), bounce*(.055+.32*reflection))
    _tint(rgb, (255, 253, 248), rim*(.21+.76*specular+.40*reflection))
    _tint(rgb, (255, 252, 238), slope*(.045+.22*specular))
    if light is not None:
        glint = np.exp(-((x-px)/18)**2-((y-py)/31)**2)
        _tint(rgb, (255, 255, 253), glint*power*(.6*rim+.29*bounce+.1*slope))
    # Unpremultiplied RGB32 output, plus a soft blue-grey ambient shadow.
    cover = _sat(.5 - d*ratio)
    if panel:
        alpha = cover * _sat((bevel+d)/3)
    else:
        shadow = (.19 if dark else .135) * np.exp(-np.maximum(0., d-ny*2.)**2/43)
        shadow *= 1.-cover
        alpha = cover+shadow
        _tint(rgb, (37, 20, 5) if dark else (108, 59, 20), shadow/np.maximum(alpha, .0001))
    pixels[:, :, :3] = np.clip(rgb[:3]+.5, 0, 255).transpose(1, 2, 0)
    pixels[:, :, 3] = alpha*255+.5
    image = QImage(pixels.data, width, height, pixels.strides[0], QImage.Format_ARGB32).copy()
    image.setDevicePixelRatio(ratio)
    # Use more light at the curved edge. The label in a primary button
    # needs a predictable contrasting center even over a bright wallpaper.
    transmission = (alpha if panel else cover) * ((.39 + .34*slope) if primary else .86)
    # Keep the polished edge visible even as a bright meteor crosses it.
    transmission *= 1 - .54*rim - .19*bounce
    if sliding:
        return SlidingLens(root, origin, image, u, v, transmission, rgb[3], blur)
    return Lens(image, u, v, transmission)


def paint_bevel(painter, widget, root, origin, radius, *, inset=.8, narrow=False, sliding=False):
    """Sample only the strips along a panel, never allocate a screen-size displacement map."""
    width, height = widget.width(), widget.height()
    if min(width, height) < 4:
        return
    ratio = min(1.25 if narrow else 2., widget.devicePixelRatioF())
    key = (width, height, None if sliding else origin, root.size(), root.layers[0].cacheKey(),
           ratio, radius, inset, narrow)
    cache = getattr(widget, "_bevel", None)
    if cache is None or cache[0] != key:
        rects = [QRect(0, 0, width, height)]
        band = max(6 if narrow else 14, round(radius)+1)
        if min(width, height) > 2*band:
            rects = [QRect(0, 0, width, band), QRect(0, height-band, width, band),
                     QRect(0, band, band, height-2*band),
                     QRect(width-band, band, band, height-2*band)]
        shape = [(inset, inset, width-2*inset, height-2*inset, radius)]
        widget._bevel = cache = (key, [(r, prepare(root, origin, r, shape, panel=True, ratio=ratio, narrow=narrow,
                                                          sliding=sliding))
                                       for r in rects])
    for rect, lens in cache[1]:
        if painter.hasClipping() and not painter.clipBoundingRect().intersects(QRectF(rect)):
            continue
        if isinstance(lens, SlidingLens):
            lens.move_to(root, origin)
        lens.paint(painter, rect, root)
