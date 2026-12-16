"""Opt-in controls for menus, editors and popups. No desktop sampling."""
from PySide6.QtCore import QObject, QPoint, QRect, QRectF, Qt, Slot
from PySide6.QtGui import QIcon, QPainter
from PySide6.QtWidgets import (QComboBox, QDialog, QLineEdit, QPushButton, QSpinBox,
                               QStyle, QStyledItemDelegate,
                               QStyleOptionComboBox, QStylePainter)

from .glass import _line
from .glass_optics import paint_bevel, paint_frame
from .option_wheel import PopupWheel


class _DialogPlate:
    """Use one virtual extent for static artwork, live frames and lens UVs."""

    def __init__(self, root, extent):
        self._extent = extent
        self.layers = root.layers
        self.dark = root.dark
        self.reading = root.reading
        self.live_frame = root.live_frame
        self.mapFromGlobal = root.mapFromGlobal

    def size(self):
        return self._extent

    def width(self):
        return self._extent.width()

    def height(self):
        return self._extent.height()


class GlassCombo(QComboBox):
    """Use the theme's selection colors instead of the native menu delegate."""
    surface = None

    def paintEvent(self, event):
        super().paintEvent(event)
        root = self.surface
        dialog = self.window() if root is None else None
        if isinstance(dialog, GlassDialog):
            root = dialog._plate()
        if root is None or not root.layers or not self.isEnabled():
            self._bevel = None
            return
        # Confine the lens to the empty padding, preserving keyboard focus.
        p = QPainter(self)
        try:
            p.setOpacity(.36 if self.hasFocus() else .72)
            origin = (dialog._plate_origin(root) + self.mapTo(dialog, QPoint())
                      if dialog is not None else self.mapTo(root, QPoint()))
            paint_bevel(p, self, root, origin, 8, inset=1., narrow=True)
        finally:
            p.end()

    def wheelEvent(self, event):
        # A closed combo must not change even if it still has keyboard focus.
        # The popup's own view handles scrolling while it is open.
        event.ignore()

    def showPopup(self):
        owner = self.window()
        if isinstance(owner, QDialog):
            parent = owner.parentWidget()
            owner = parent.window() if parent else None
        # Esc and clicking elsewhere can close the native popup directly.
        # Sync at open time, including a popup reused after disabling glass.
        view = self.view()
        if not hasattr(self, "_option_wheel"):
            self._option_wheel = PopupWheel(self)
        # A previous Esc may have left a different row highlighted.
        view.setCurrentIndex(self.model().index(self.currentIndex(), self.modelColumn(),
                                                self.rootModelIndex()))
        shell = view.window()
        if getattr(owner, "glass_enabled", False):
            if not hasattr(self, "_glass_delegate"):
                self._glass_delegate = QStyledItemDelegate(view)
            frame = _popup_frame(owner.dark_theme)
            if shell.styleSheet() != frame:
                shell.setStyleSheet(frame)
            if view.itemDelegate() is not self._glass_delegate:
                self._standard_delegate = view.itemDelegate()
                view.setItemDelegate(self._glass_delegate)
        elif getattr(self, "_standard_delegate", None) is not None:
            if view.itemDelegate() is self._glass_delegate:
                view.setItemDelegate(self._standard_delegate)
            self._standard_delegate = None
            shell.setStyleSheet("")
        super().showPopup()


class ThemeCombo(GlassCombo):
    """The theme symbol can animate independently of its caption and popup."""
    motion = None

    def icon_rect(self):
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        field = self.style().subControlRect(QStyle.CC_ComboBox, opt, QStyle.SC_ComboBoxEditField, self)
        return QRect(field.x(), (self.height()-opt.iconSize.height())//2,
                     opt.iconSize.width(), opt.iconSize.height())

    def paintEvent(self, event):
        motion = self.motion
        if motion is None or not motion.enabled:
            return super().paintEvent(event)
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        opt.state &= ~QStyle.State_MouseOver
        if motion.active is self and motion.level and not opt.currentIcon.isNull():
            src = opt.currentIcon.pixmap(opt.iconSize, max(3., self.devicePixelRatioF()))
            opt.currentIcon = QIcon(motion.artwork(self, src, self.currentData(), opt.iconSize))
        p = QStylePainter(self)
        try:
            p.drawComplexControl(QStyle.CC_ComboBox, opt)
            p.drawControl(QStyle.CE_ComboBoxLabel, opt)
        finally:
            p.end()


class GlassDialog(QDialog):
    """Share the owner's two cached images, even when this is a native window."""

    _background_link = None
    _bevel = None

    def _glass_root(self):
        parent = self.parentWidget()
        owner = parent.window() if parent is not None else None
        workspace = getattr(owner, "workspace", None)
        root = workspace.widget() if workspace is not None else None
        return root if hasattr(root, "backgroundChanged") else None

    def _plate(self):
        root = self._glass_root()
        if root is not None and root.layers:
            extent = root.size().expandedTo(self.size())
            if extent != root.size():
                return _DialogPlate(root, extent)
        return root

    def _plate_origin(self, root):
        origin = root.mapFromGlobal(self.mapToGlobal(QPoint()))
        origin.setX(max(0, min(origin.x(), root.width()-self.width())))
        origin.setY(max(0, min(origin.y(), root.height()-self.height())))
        return origin

    @Slot()
    def _refresh_plate(self):
        # A native top-level dialog does not participate in workspace repaints.
        # Coalesce animation frames through Qt instead of running another timer.
        if self.isVisible() and not self.isMinimized() and getattr(self.sender(), "layers", None):
            self.update()

    def showEvent(self, event):
        super().showEvent(event)
        root = self._glass_root()
        if root is not None and self._background_link is None:
            self._background_link = root.backgroundChanged.connect(self._refresh_plate)

    def hideEvent(self, event):
        if self._background_link is not None:
            QObject.disconnect(self._background_link)
            self._background_link = None
        self._clear_bevels()
        super().hideEvent(event)

    def _clear_bevels(self):
        self._bevel = None
        for child in self.children():
            if isinstance(child, (QSpinBox, QLineEdit, QPushButton, GlassCombo)):
                child._bevel = None

    def moveEvent(self, event):
        super().moveEvent(event)
        self.update()

    def paintEvent(self, event):
        root = self._plate()
        layers = getattr(root, "layers", None)
        if not layers:
            if self._bevel is not None:
                self._clear_bevels()
            return super().paintEvent(event)
        dark = root.dark
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            rect = self.rect()
            # Register the dialog with the same virtual studio plate as its
            # owner. The glass never samples the desktop or the fields underneath.
            blur = layers[1]
            origin = self._plate_origin(root)
            sx = blur.width()/max(1, root.width())
            sy = blur.height()/max(1, root.height())
            src = QRectF(origin.x()*sx, origin.y()*sy, rect.width()*sx, rect.height()*sy)
            p.drawImage(QRectF(rect), blur, src)
            p.setOpacity(.22)
            sharp = layers[0]
            ratio = sharp.width() / blur.width()
            p.drawImage(QRectF(rect), sharp, QRectF(src.topLeft()*ratio, src.size()*ratio))
            p.setOpacity(1)
            paint_frame(p, root, origin, rect, .92)
            colors = (("#411e2d4a", "#910c152a", "#6310273b") if dark else
                      ("#45fbfbff", "#67f5f8ff", "#35e0fbff"))
            p.fillRect(rect, _line((0, 0, 0, self.height()), list(zip((0, .48, 1), colors))))
            paint_bevel(p, self, root, origin, 3, inset=.2)
            # Paint behind direct fields only. Nested viewports clip their own
            # children, and native text, focus rings and selections paint last.
            p.setOpacity(.68)
            for child in self.children():
                if (not isinstance(child, (QSpinBox, QLineEdit, QPushButton))
                        or not child.isVisible() or not child.isEnabled()
                        or child.objectName() == "quiet"
                        or not event.rect().intersects(child.geometry())):
                    continue
                p.save()
                p.translate(child.pos())
                paint_bevel(p, child, root, origin+child.pos(), 8, inset=1., narrow=True)
                p.restore()
        finally:
            p.end()


def _panel(dark):
    tones = ("#313959", "#142642", "#10465a") if dark else ("#dfddff", "#d4eaff", "#adeef6")
    return (f"qlineargradient(x1:0,y1:0,x2:1,y2:0.8,stop:0 {tones[0]},"
            f"stop:0.55 {tones[1]},stop:1 {tones[2]})")


def _popup_frame(dark):
    edge = "#6597b1" if dark else "#8da8d4"
    return f"QComboBoxPrivateContainer {{ background: {_panel(dark)}; border: 1px solid {edge}; }}"


def popup_styles(dark):
    """Target only UI controls. Qt creates its combobox view outside the page."""
    if dark:
        ink, muted, disabled = "#f2f8ff", "#cadbf8", "#9caeca"
        border, line, focus = "#6c93b0", "rgba(191,222,255,50)", "#8bddff"
        top, low = "rgba(203,234,255,53)", "rgba(10,28,53,126)"
        active, hover = "#325573", "#254460"
        hero, accent = "#e7f7ff", "#11283f"
        row = "rgba(7,23,47,118)"
    else:
        ink, muted, disabled = "#102439", "#29415c", "#57728a"
        border, line, focus = "#83adc9", "rgba(29,65,106,43)", "#155580"
        top, low = "rgba(255,255,255,168)", "rgba(204,237,255,79)"
        active, hover = "#9dceee", "#e5f5ff"
        hero, accent = "#102944", "#f4fcff"
        row = "rgba(220,240,255,118)"
    base = _panel(dark)
    field = f"qlineargradient(x1:0,y1:0,x2:0.14,y2:1,stop:0 {top},stop:1 {low})"
    return f"""
    QMenu, QToolTip {{
        background: {base}; border: 1px solid {border}; color: {ink};
        selection-background-color: {active}; selection-color: {ink}; outline: 0; }}
    QComboBox QAbstractItemView {{
        background: {base}; color: {ink}; border: none;
        selection-background-color: {active}; selection-color: {ink}; outline: 0; }}
    QComboBox QAbstractItemView::item, QMenu::item {{
        color: {ink}; border-radius: 6px; padding: 6px 12px; }}
    QComboBox QAbstractItemView::item {{ margin: 0 5px; min-height: 20px; }}
    QMenu::item {{ padding: 7px 21px; }}
    QComboBox QAbstractItemView::item:selected, QMenu::item:selected {{
        background: qlineargradient(x1:0,y1:0,x2:0.08,y2:1,stop:0 {hover},stop:1 {active});
        color: {ink}; border: 1px solid {top}; }}
    QComboBox QAbstractItemView::item:disabled, QMenu::item:disabled {{ color: {disabled}; }}
    QMenu::separator {{ background: {line}; }}
    QDialog#regionEditor, QDialog#groupEditor, QDialog#termEditor, QDialog#healthDialog,
    QDialog#sceneDialog, QDialog#commandPalette,
    QMessageBox, QProgressDialog {{ background: {base}; color: {ink}; }}
    QDialog QLabel#muted {{ color: {muted}; }}
    QDialog QFrame#divider {{ background: {line}; }}
    QDialog QProgressBar, QDialog#healthDialog QProgressBar {{
        background: {line}; border: none; border-radius: 3px; }}
    QDialog QProgressBar::chunk, QDialog#healthDialog QProgressBar::chunk {{
        background: {focus}; border-radius: 3px; }}
    QTextBrowser#healthDetails {{ background: transparent; border: none; }}
    QDialog QComboBox, QDialog QSpinBox, QDialog#regionEditor QSpinBox,
    QDialog#groupEditor QSpinBox, QDialog#termEditor QLineEdit, QDialog#sceneDialog QLineEdit, QDialog#commandPalette QLineEdit#termSearch,
    QDialog QPushButton, QTabWidget#glossaryTabs QPushButton,
    QTabWidget#glossaryTabs QComboBox {{
        background: {field}; color: {ink}; border: 1px solid {top}; }}
    QDialog QPushButton#quiet {{ color: {ink}; background: transparent; border-color: transparent; }}
    QDialog QPushButton:enabled:hover, QDialog QPushButton#quiet:enabled:hover,
    QTabWidget#glossaryTabs QPushButton:enabled:hover, QTabWidget#glossaryTabs QComboBox:hover,
    QDialog QComboBox:enabled:hover {{ background: {hover}; border-color: {border}; }}
    QDialog QComboBox:disabled, QDialog QPushButton:disabled, QDialog QSpinBox:disabled,
    QTabWidget#glossaryTabs QPushButton:disabled {{ color: {disabled}; background: {row}; }}
    QDialog QPushButton#primary:enabled, QTabWidget#glossaryTabs QPushButton#primary:enabled {{
        background: {hero}; color: {accent}; border: 1px solid {hero}; }}
    QDialog QPushButton#primary:enabled:hover, QTabWidget#glossaryTabs QPushButton#primary:enabled:hover {{
        background: {focus}; color: {accent}; border-color: {focus}; }}
    QDialog QPushButton#primary:enabled, QDialog QPushButton#primary:enabled:hover {{
        background: {'rgba(222,243,255,164)' if dark else 'rgba(12,39,66,171)'};
        border-color: {top}; }}
    QDialog QPushButton#primary:enabled:hover {{ border-color: {focus}; }}
    QDialog QComboBox:focus, QDialog#regionEditor QSpinBox:focus,
    QDialog#groupEditor QSpinBox:focus, QDialog#termEditor QLineEdit:focus, QDialog#sceneDialog QLineEdit:focus, QDialog#commandPalette QLineEdit#termSearch:focus,
    QDialog QPushButton:focus, QTabWidget#glossaryTabs QPushButton:focus {{ border-color: {focus}; }}
    QTableView#termTable {{ background: {row}; alternate-background-color: {low};
        color: {ink}; border-color: {line}; gridline-color: {line}; }}
    QTableView#termTable::item {{ border-bottom-color: {line}; }}
    QTableView#termTable::item:hover {{ background: {hover}; }}
    QTableView#termTable::item:selected {{ background: {active}; color: {ink}; }}
    QTableView#termTable QHeaderView, QTableView#termTable QHeaderView::section {{
        background: {base}; color: {muted}; border-color: {line}; }}
    """

