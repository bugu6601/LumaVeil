"""Map one explicit Qt screen to its physical Windows capture rectangle."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from hashlib import sha256
import json
import logging
from time import monotonic

from shiboken6 import getCppPointer

from PySide6.QtCore import QObject, QRectF, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QScreen
from PySide6.QtWidgets import QApplication

from .native import DisplayChangeFilter, monitor_rect, monitor_rotation
from .screen_map import match_screen
from .types import Box, CaptureRegion
from .windows import RegionEditor, RegionSelector


def dialog_screen(widget):
    # A temporary QWidget.screen() can own the Python wrapper of a shared
    # QScreen and invalidate it for the main window on deferred deletion.
    anchor = widget if widget.isVisible() else widget.parentWidget()
    if anchor is not None:
        screen = QApplication.screenAt(anchor.frameGeometry().center())
        if screen is not None:
            return screen
    return QApplication.primaryScreen()


def _screen_id(screen):
    # Recreated Python wrappers for the same live C++ QScreen aren't hotplugs.
    return getCppPointer(screen)[0] if isinstance(screen, QScreen) else id(screen)


@dataclass(frozen=True)
class Display:
    screen: QScreen = field(compare=False)
    screen_id: int = field(init=False)
    name: str
    logical: tuple[int, int, int, int]
    physical: tuple[int, int, int, int]
    dpr: float
    orientation: Qt.ScreenOrientation
    rotation: int | None
    refresh_hz: float = field(default=0, compare=False)

    def __post_init__(self):
        object.__setattr__(self, "screen_id", _screen_id(self.screen))

    @property
    def scale(self):
        # Windows leaves desktop origins unscaled. Only scale local coordinates.
        # Fractional DPI can round the logical width and height independently.
        return self.physical[2] / self.logical[2], self.physical[3] / self.logical[3]

    def capture(self, rect):
        left, top, width, height = self.physical
        clipped = QRectF(rect).normalized().intersected(QRectF(0, 0, *self.logical[2:]))
        sx, sy = self.scale
        # Round both endpoints so adjacent crops share the very same edge.
        x1, x2 = round(clipped.left() * sx), min(width, round(clipped.right() * sx))
        y1, y2 = round(clipped.top() * sy), min(height, round(clipped.bottom() * sy))
        return CaptureRegion(left + x1, top + y1, x2 - x1, y2 - y1)

    def contains(self, region):
        left, top, width, height = self.physical
        return (region is not None and region.left >= left and region.top >= top
                and region.left + region.width <= left + width
                and region.top + region.height <= top + height)

    def logical_box(self, region):
        sx, sy = self.scale
        return Box((region.left - self.physical[0]) / sx, (region.top - self.physical[1]) / sy,
                   region.width / sx, region.height / sy)

    @property
    def region_key(self):
        # Keep display identifiers out of preferences. Include the port when
        # comparing identical panels whose EDID has no unique serial number.
        identity = (self.name or self.physical[:2], *(getattr(self.screen, attr, lambda: "")()
                                for attr in ("manufacturer", "model", "serialNumber")))
        return "regions/" + sha256(repr(identity).encode("utf8")).hexdigest()[:24]


@dataclass(frozen=True)
class RegionPreset:
    """Physical coordinates relative to one display, independent of its origin."""
    x: int
    y: int
    width: int
    height: int
    screen_width: int
    screen_height: int
    adaptive: bool

    def __post_init__(self):
        values = (self.x, self.y, self.width, self.height, self.screen_width, self.screen_height)
        if (not all(type(n) is int for n in values) or type(self.adaptive) is not bool
                or min(self.x, self.y) < 0 or min(self.width, self.height) < 1
                or self.x + self.width > self.screen_width
                or self.y + self.height > self.screen_height):
            raise ValueError("选区超出显示器范围")

    def resolve(self, display: Display):
        left, top, width, height = display.physical
        if not self.adaptive:
            fixed = CaptureRegion(left + self.x, top + self.y, self.width, self.height)
            return fixed if display.contains(fixed) else None

        def endpoints(start, span, original, current):
            # Preserve borders at the last pixel, including bottom subtitles.
            lo = min(current - 1, round(start * current / original))
            hi = max(lo + 1, round((start + span) * current / original))
            return lo, hi - lo

        x, w = endpoints(self.x, self.width, self.screen_width, width)
        y, h = endpoints(self.y, self.height, self.screen_height, height)
        return CaptureRegion(left + x, top + y, w, h)


def fit_window(window, screens):
    """Keep a floating window and its title bar reachable after a desktop change."""
    if window is None or window.isMaximized() or window.isFullScreen() or window.isMinimized():
        return
    frame = window.frameGeometry()
    areas = [s.availableGeometry() for s in screens if s.availableGeometry().isValid()]
    if not areas or any(a.contains(frame) for a in areas):
        return

    def overlap(area):
        shared = area.intersected(frame)
        return shared.width() * shared.height()

    area = max(areas, key=overlap)
    border = frame.size() - window.size()
    window.resize(window.size().boundedTo(area.size() - border))
    frame = window.frameGeometry()
    window.move(max(area.x(), min(frame.x(), area.right() + 1 - frame.width())),
                max(area.y(), min(frame.y(), area.bottom() + 1 - frame.height())))


class DisplayMixin:
    _display: Display | None = None
    _selecting: Display | None = None
    _selected_screen: QScreen | None = None
    _preset: RegionPreset | None = None
    _full_screen = False
    _resizing_display: Display | None = None
    region_editor: RegionEditor | None = None
    _selected_id: int | None = None
    _initial_screen_id: int | None = None
    _resume_after_display = False
    _resume_hidden = False
    _retry_deadline = 0.
    _resizing_region: CaptureRegion | None = None
    _retry_timer: QTimer | None = None

    def populate_screens(self):
        screens = QApplication.screens()
        with QSignalBlocker(self.screen_combo):
            self.screen_combo.clear()
            available = []
            for index, screen in enumerate(screens):
                self.screen_combo.addItem(f"显示器 {index + 1}", screen)
                match = self._match_screen(screen, screens)
                self._screen_tip(index, screen, match.physical)
                if match.physical:
                    available.append(index)
                if _screen_id(screen) == self._selected_id:
                    self.screen_combo.setCurrentIndex(index)
            if self._selected_screen is None and available:
                self.screen_combo.setCurrentIndex(available[0])
        self._selected_screen = self.current_screen()
        self._selected_id = _screen_id(self._selected_screen) if self._selected_screen is not None else None

    def _screen_tip(self, index, screen, physical):
        size = f"{physical[2]} × {physical[3]} px" if physical else "物理坐标暂不可用"
        aspect = "竖屏" if screen.geometry().height() > screen.geometry().width() else "横屏"
        tip = f"{size} · 缩放 {screen.devicePixelRatio():.0%} · {aspect}"
        if screen.refreshRate() > 0:
            tip += f" · {screen.refreshRate():.0f} Hz"
        self.screen_combo.setItemData(index, tip, Qt.ToolTipRole)
        return tip

    def current_screen(self):
        return self.screen_combo.currentData()

    @staticmethod
    def _match_screen(screen, screens):
        return match_screen(screen, screens, lookup=monitor_rect,
                            windows=QApplication.platformName() == "windows")

    def physical_rect(self):
        screen = self.current_screen()
        if screen is None:
            return None
        result = self._match_screen(screen, QApplication.screens())
        self._resolved_device = result.device
        return result.physical

    def _read_display(self):
        try:
            screen = self.current_screen()
            if screen is None or screen not in QApplication.screens():
                return None
            logical = screen.geometry().getRect()
            self._resolved_device = screen.name()
            physical = self.physical_rect()
            dpr = screen.devicePixelRatio()
            if not physical or min(*logical[2:], *physical[2:], dpr) <= 0:
                return None
            device = self._resolved_device or screen.name()
            return Display(screen, device, logical, physical, dpr, screen.orientation(),
                           monitor_rotation(device), screen.refreshRate())
        except (RuntimeError, OSError):
            # A native screen may have gone away between enumeration and lookup.
            return None

    def display_scale(self):
        screen = self.current_screen()
        if self._display and self._display.screen is screen:
            return self._display.scale
        dpr = screen.devicePixelRatio()
        return dpr, dpr

    def logical_region(self):
        return self._display.logical_box(self.region)

    def restore_screen_region(self, *args):
        """Read only the selected screen's preset. Never default a bad crop to full screen."""
        self._cancel_display_wait()
        if self.running:
            self.stop()
        self._selected_screen = self.current_screen()
        self._selected_id = _screen_id(self._selected_screen) if self._selected_screen is not None else None
        self._load_region(self._read_display())
        if self._display is None and self._selected_id is not None:
            self._initial_screen_id = self._selected_id
            self._schedule_display_retry()

    def _load_region(self, display):
        self._display = display
        self._resizing_display = self._preset = self.region = None
        self._full_screen = False
        if self._display:
            raw = self.settings.value(self._display.region_key, "", type=str)
            if raw:
                try:
                    self._preset = RegionPreset(**json.loads(raw))
                    self.region = self._preset.resolve(self._display)
                except (TypeError, ValueError):
                    self._preset = None
                if not self.region:
                    self.notice.setText("已保存的范围不适用，请点击「自定义」或「整屏」。")
            else:
                self.region = CaptureRegion(*self._display.physical)
                self._full_screen = True
        self.update_region_label()

    def choose_full_screen(self, *args):
        self._cancel_display_wait()
        if self.running:
            self.stop()
        self._selected_screen = self.current_screen()
        self._selected_id = _screen_id(self._selected_screen) if self._selected_screen is not None else None
        self._display = self._read_display()
        self._resizing_display = self._preset = None
        self._full_screen = self._display is not None
        self.region = CaptureRegion(*self._display.physical) if self._display else None
        if self._display:
            self.settings.remove(self._display.region_key)
            self.notice.setText("已选择整屏，识别范围将随本显示器的分辨率调整。")
        self.update_region_label()

    def edit_region(self):
        self._cancel_display_wait()
        if self.selector is not None or self.region_editor is not None:
            return
        if self.running:
            self.stop()
        display = self._read_display()
        if display is None:
            self._invalidate_selection(None)
            return
        region = self.region if self._display == display and display.contains(self.region) else None
        editor = RegionEditor(self, display.physical, region,
                              self._preset.adaptive if self._preset else True)
        self.region_editor = editor

        def finish(result):
            self.region_editor = None
            editor.deleteLater()
            if not result or self._closing:
                return
            current = self._read_display()
            if current != display:
                self._invalidate_selection(current)
                return
            preset = RegionPreset(*editor.values(), *current.physical[2:], editor.adaptive.isChecked())
            self.settings.setValue(current.region_key, json.dumps(asdict(preset)))
            self._display, self._preset = current, preset
            self._full_screen = False
            self._resizing_display = None
            self.region = preset.resolve(current)
            self.update_region_label()
            self.notice.setText("已保存此显示器的识别范围，点击「开始翻译」即可使用。")

        editor.finished.connect(finish)
        editor.open()

    def update_region_label(self):
        tip = "显示器暂不可用，请检查连接、分辨率和缩放后重试。"
        if self._display:
            tip = self._screen_tip(self.screen_combo.currentIndex(), self._display.screen,
                                   self._display.physical)
        self.screen_combo.setToolTip(tip)
        r = self.region
        if r is None:
            self.region_label.clear_region("请重新选择" if self._display else "屏幕不可用")
            self.region_label.setToolTip(tip)
            return
        if self._preset:
            policy = "按比例适配" if self._preset.adaptive else "固定像素"
        else:
            policy = "整屏" if self._full_screen else "框选"
        self.region_label.set_region(r.width, r.height, policy)
        self.region_label.setToolTip(f"{tip}\n{policy} · 采集起点 ({r.left}, {r.top}) · {r.width} × {r.height} px")

    def check_display_before_start(self):
        if self.selector is not None or self.region_editor is not None:
            return False
        current = self._read_display()
        if current is None or current != self._display:
            self._resize_capture(current)
        else:
            self._display = current
        return bool(current and current == self._display and current.contains(self.region))

    def _invalidate_selection(self, current):
        self._cancel_display_wait()
        if self.running:
            self.stop()
        if self.selector is not None:
            self.restore_after_selection()
        if self.region_editor is not None:
            self.region_editor.reject()
        self._resizing_display = None
        self._preset = None
        self._full_screen = False
        self._display = current
        self.region = None
        self.update_region_label()
        self.notice.setText("显示器配置已改变，请重新框选区域或点击「整屏」。"
                            if current else self.screen_combo.toolTip())

    def select_region(self):
        self._cancel_display_wait()
        if self.selector is not None:
            return
        if self.running:
            self.stop()
        current = self._read_display()
        if current != self._display or current is None:
            self._invalidate_selection(current)
            if current is None:
                return
        self._selecting = current
        self.selector = RegionSelector(current.screen)
        self.selector.selected.connect(self.accept_region)
        self.selector.cancelled.connect(self.restore_after_selection)
        self.hide()
        self.pip.hide()
        self.selector.show()
        if self.selector is None:
            return
        # In PySide6, asking the temporary widget for .screen() can tie the
        # screen wrapper's lifetime to the selector and invalidate it on close.
        if QApplication.screenAt(self.selector.frameGeometry().center()) != current.screen:
            self._invalidate_selection(None)
            return
        self.selector.activateWindow()

    def accept_region(self, rect):
        current = self._read_display()
        if not current or current != (self._selecting or self._display):
            self._invalidate_selection(current)
            return
        self._full_screen = False
        try:
            self.region = current.capture(rect)
            self._preset = self._resizing_display = None
            self.settings.remove(current.region_key)
            self.notice.setText("已框选区域。需要记住此范围或按比例调整时，点击「自定义」保存。")
        except ValueError:
            self.region = None
            self.notice.setText("框选区域超出显示器范围，请重新框选。")
        self.update_region_label()
        self.restore_after_selection()

    def restore_after_selection(self):
        if self.selector is None:
            return
        self.selector.hide()
        self.selector.deleteLater()
        self.selector = None
        self._selecting = None
        if not self._closing:
            self.show()
            if self.pip_enabled.isChecked():
                self.pip.show()

    def watch_displays(self):
        app = QApplication.instance()
        fit_window(self.pip, QApplication.screens())
        self._display_connections = [
            app.screenAdded.connect(self._topology_changed),
            app.screenRemoved.connect(self._screen_removed),
            app.primaryScreenChanged.connect(self.on_display_change),
        ]
        self._screen_connections = []
        self._watch_screens()
        self._display_filter = None
        if app.platformName() == "windows":
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self.on_display_change)
            self._display_filter = DisplayChangeFilter(timer)
            app.installNativeEventFilter(self._display_filter)

    def _watch_screens(self):
        for connection in self._screen_connections:
            QObject.disconnect(connection)
        self._screen_connections = [
            signal.connect(self.on_display_change)
            for screen in QApplication.screens()
            for signal in (screen.geometryChanged, screen.orientationChanged, screen.primaryOrientationChanged,
                           screen.logicalDotsPerInchChanged, screen.physicalDotsPerInchChanged,
                           screen.availableGeometryChanged, screen.refreshRateChanged)
        ]

    def _screen_removed(self, screen):
        if self._closing:
            return
        if _screen_id(screen) == self._selected_id:
            # Never restart a capture on another panel, even if the new
            # Windows display happens to have the same name or coordinates.
            self._invalidate_selection(None)
        self._topology_changed()

    def _topology_changed(self, *args):
        self._watch_screens()
        self.on_display_change()
        self.scan_devices()

    def on_display_change(self, *args):
        if self._closing:
            return
        self.populate_screens()
        current = self._read_display()
        if current is None or current != self._display:
            self._resize_capture(current)
        else:
            if self.running and self._display.refresh_hz != current.refresh_hz:
                self.pipeline.set_refresh_hz(current.refresh_hz)
            self._display = current
            self.update_region_label()
        screens = QApplication.screens()
        for window in (self, self.pip, self.demo, self.region_editor):
            fit_window(window, screens)

    def _cancel_display_wait(self):
        if self._retry_timer is not None:
            self._retry_timer.stop()
        self._retry_deadline = 0.
        self._initial_screen_id = None
        self._resizing_display = self._resizing_region = None
        if self._resume_after_display:
            self.stop()

    def _schedule_display_retry(self):
        # Qt and Windows can settle in either order, sometimes without emitting
        # another change event. Poll only during this short transition.
        if self._retry_timer is None:
            self._retry_timer = QTimer(self)
            self._retry_timer.setSingleShot(True)
            self._retry_timer.timeout.connect(self.on_display_change)
        if not self._retry_deadline:
            self._retry_deadline = monotonic() + 2.5
        if monotonic() >= self._retry_deadline:
            if self._resume_after_display:
                self.stop()
                logging.warning("Paused after display mapping timeout")
            self.notice.setText("显示器暂不可用。连接稳定后请点击「开始翻译」。")
            return
        if not self._retry_timer.isActive():
            self._retry_timer.start(125)

    def wait_to_start(self, hidden=False):
        if not (self._initial_screen_id is not None or self._resizing_display):
            return
        self._resume_after_display = True
        self._resume_hidden = hidden
        self.state_label.setText("等待显示器")
        self.notice.setText("正在确认原显示器，坐标恢复后自动继续。")
        self.screen_combo.setEnabled(False)
        self.start_button.setText("暂停翻译")
        self.set_button_icon(self.start_button, "pause")
        self.refresh_live()
        if self._retry_deadline <= monotonic():
            self._retry_deadline = 0.
        self._schedule_display_retry()

    def _resize_capture(self, current):
        old = self._display or self._resizing_display
        auto = self._preset and self._preset.adaptive
        initial = self._initial_screen_id is not None
        screen = self.current_screen()
        if (screen is None or self.selector is not None or self.region_editor is not None
                or (initial and _screen_id(screen) != self._initial_screen_id)
                or (not initial and (not old or _screen_id(screen) != old.screen_id))):
            self._invalidate_selection(current)
            return

        if (current and old and old.rotation is not None and current.rotation is None):
            # Some drivers return no orientation for a single mode-change query.
            current = None
        if current is None:
            # Don't acquire any pixels while the selected display is ambiguous.
            # Retain the original bounds, never substitute another screen.
            if self._display is not None:
                self._resizing_display = self._display
                self._resizing_region = self.region
            resume = self.running
            hidden = self.overlay_hidden
            if resume:
                self.stop()
            self._display = self.region = None
            self.update_region_label()
            if resume:
                self.wait_to_start(hidden)
            else:
                self._schedule_display_retry()
            return

        if not initial and ((old.rotation is not None and old.rotation != current.rotation)
                            or old.orientation != current.orientation
                            or old.name != current.name
                            or (not auto and not self._full_screen and current != old)):
            self._invalidate_selection(current)
            return

        waiting = self._resume_after_display
        resume = self.running or (waiting and monotonic() < self._retry_deadline)
        hidden = self._resume_hidden if waiting else self.overlay_hidden
        prior_region = self._resizing_region
        if self.running:
            self.stop()
        self._cancel_display_wait()
        if initial:
            self._load_region(current)
        else:
            self._display = current
            if auto:
                self.region = self._preset.resolve(current)
            elif self._full_screen:
                self.region = CaptureRegion(*current.physical)
            else:
                # A manually selected crop may resume only on an exact match.
                self.region = prior_region if current.contains(prior_region) else None
            self.update_region_label()
        if resume and self.region:
            self.toggle()
            if self.running and hidden:
                self.toggle_overlay()
        elif self.region:
            self.notice.setText("识别范围已适配当前显示器，点击「开始翻译」即可使用。")

    def unwatch_displays(self):
        self._cancel_display_wait()
        for connection in self._display_connections + self._screen_connections:
            QObject.disconnect(connection)
        if self._display_filter is not None:
            QApplication.instance().removeNativeEventFilter(self._display_filter)
            self._display_filter.timer.stop()
            self._display_filter = None
