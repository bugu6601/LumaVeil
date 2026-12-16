from __future__ import annotations

import logging
from collections import deque
import os
import re
import sys
from pathlib import Path

from PySide6.QtCore import Qt, QSettings, QEvent, QSignalBlocker
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QMainWindow, QPushButton

from .native import enable_dpi_awareness, exclude_from_capture, GlobalHotkeys, set_titlebar_dark
from .types import Box, TranslatedLine
from .pipeline import Pipeline
from .dynamic import classify
from .packs import missing_packs
from .pack_ui import pair_enabled, update_language_pickers, update_swap
from .preflight import release_root
from .devices import CPU, Inventory
from .languages import DEFAULT_PAIR, LANGUAGES
from .lexicons import ActiveLexicon
from .device_probe import DeviceProbe
from .anchors import AnchorTracker
from .windows import Overlay, PictureInPicture, DemoScene
from .translation import default_model_dir

from .appearance import STYLE, apply_palette, stylesheet, colors, save_glass, saved_glass, saved_theme
from .icons import icon, app_icon
from .ui import build_window
from .displays import DisplayMixin
from .hardware_controls import HardwareControls


class MainWindow(DisplayMixin, HardwareControls, QMainWindow):
    def run_health_check(self, *_):
        from .maintenance import show_health
        result = show_health(self)
        if result:
            report, inventory = result
            if self.startup_cache is not None:
                self.startup_cache.save(inventory, warned=_has_warnings(report))
            self.on_devices(inventory)

    def _probe_ready(self, inventory):
        cache = self.startup_cache
        if cache is not None and cache.valid:
            cache.save(inventory, warned=cache.warned or bool(inventory.warnings))
        self.on_devices(inventory)

    def export_transfer(self, *_):
        from .maintenance import export_transfer
        export_transfer(self)

    def __init__(self, *, inventory=None, auto_tune=True, settings=None, register_hotkeys=True, checked_inventory=None):
        super().__init__()
        self.setWindowTitle("译幕 · 实时翻译")
        work = QApplication.primaryScreen().availableGeometry()
        self.setMinimumSize(360, 320)
        self.resize(min(1180, work.width() - 24), min(820, work.height() - 56))
        self.settings = QSettings("LinguaGlass", "LinguaGlass") if settings is None else settings
        self.pack_root = release_root()
        self.lexicon = ActiveLexicon(self.pack_root)
        self.missing_resources = missing_packs(self.pack_root)
        self.managing_packs = False
        from .video_ui import read_options
        self.video_options = read_options(self.settings)
        self.video_dialog = None
        self.pipeline = Pipeline()
        self.anchors = AnchorTracker()
        self.overlay = Overlay()
        self.overlay.control = self
        self.pip = PictureInPicture()
        self.pip.overlay = self.overlay
        self.selector = None
        self.command_palette = self.scene_dialog = None
        self.demo = None
        self.running = False
        self.overlay_hidden = False
        self.region = None
        self.last_texts = ()
        self._recent_texts = deque(maxlen=512)
        self._closing = False
        self._fallback_notice = ""
        self._live_status = ""
        self.inventory = Inventory()
        self._inventory_ready = False
        self.startup_cache = None
        self._active_devices = None
        self.probe = DeviceProbe(self)
        self.probe.ready.connect(self._probe_ready)
        self.dark_theme = False
        self._applying_theme = False
        self.init_hardware(auto_tune and inventory is None)
        self.build_ui()
        self.refresh_glossary()
        self.pages.currentChanged.connect(lambda _: self.schedule_calibration())
        self.populate_devices()
        if checked_inventory is not None:
            self.on_devices(checked_inventory)
        elif inventory is None:
            self.scan_devices()
        else:
            self.on_devices(inventory)
        self.theme_combo.currentIndexChanged.connect(self.change_theme)
        QApplication.instance().styleHints().colorSchemeChanged.connect(self.apply_theme)
        self.apply_theme()
        self.pipeline.lines_ready.connect(self.on_lines)
        self.pipeline.frame_ready.connect(self.on_frame)
        self.pipeline.stats_ready.connect(self.on_stats)
        self.pipeline.error.connect(self.on_error)
        self.pipeline.status.connect(self.on_status)
        self.hotkeys = GlobalHotkeys()
        self.hotkeys.toggled.connect(self.toggle)
        self.hotkeys.hide_requested.connect(self.toggle_overlay)
        self.hotkeys.pip_requested.connect(lambda: self.pip_enabled.setChecked(not self.pip_enabled.isChecked()))
        errors = self.hotkeys.start() if register_hotkeys else []
        self.restore_screen_region()
        self.reset_routing()
        if errors:
            self.notice.setText("快捷键 " + "、".join(errors) + " 已被占用，可使用界面按钮。")
        self.watch_displays()

    def build_ui(self):
        build_window(self)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "history_delay"):
            self.fit_workspace()
        if getattr(self, "running", False):
            self.overlay.update()

    def moveEvent(self, event):
        super().moveEvent(event)
        if getattr(self, "running", False):
            self.overlay.update()

    def open_commands(self):
        if self.command_palette is not None or self.scene_dialog is not None or self._closing:
            return
        from .commands import CommandPalette
        dialog = self.command_palette = CommandPalette(self)

        def finish(accepted):
            self.command_palette = None
            action = dialog.action
            dialog.action = None
            dialog.deleteLater()
            if accepted and action is not None and not self._closing:
                action()

        dialog.finished.connect(finish)
        dialog.open()

    def open_video(self):
        if self._closing or self.managing_packs:
            return
        if self.video_dialog is None:
            from .video_ui import VideoDialog
            self.video_dialog = VideoDialog(self)
        self.video_dialog.showNormal()
        self.video_dialog.raise_()
        self.video_dialog.activateWindow()

    def open_scenes(self):
        if self.scene_dialog is not None or self._closing or self.managing_packs:
            return
        from .scenes import SceneDialog
        dialog = self.scene_dialog = SceneDialog(self)

        def finish(_):
            self.scene_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(finish)
        dialog.open()

    def toggle_recording(self):
        enabled = not self.history.recording
        self.history.set_recording(enabled)
        self._recent_texts.clear()
        self.last_texts = ()
        label = "记录中" if enabled else "已暂停"
        self.history_record.setAccessibleName(label)
        self.history_record.setText("" if self._layout_mode[1] else label)
        self.history_record.setToolTip("暂停添加新记录，实时翻译继续运行" if enabled else "继续添加新记录")
        self.set_button_icon(self.history_record, "history" if enabled else "pause")
        self.history_tip.setText("右键可复制或纠正单条译文。本次会话保留最近 512 条，退出后清空。" if enabled
                                 else "已暂停记录，实时翻译仍可使用。点击暂停图标可恢复记录。")

    def toggle_sidebar(self):
        if self.width() < 685:
            return
        self.sidebar_collapsed = not self._narrow
        self._expand_once = not self.sidebar_collapsed
        self.settings.setValue("ui/sidebar_collapsed", self.sidebar_collapsed)
        self.fit_workspace()

    def fit_workspace(self):
        width = self.width()
        if width < 685 or width >= 910:
            self._expand_once = False
        narrow = self.sidebar_collapsed or (width < 910 and not self._expand_once)
        space = width - (66 if narrow else 238)
        compact, tiny, slim = space < 620, space < 465, space < 375
        mode = narrow, compact, tiny, slim, self.height() <= 510, width >= 685, width >= 550, self.height() > 420, self.height() > 475, self.height() <= 380
        if self._layout_mode == mode:
            self.refresh_recent()
            return
        self._layout_mode = mode
        self._narrow = narrow
        self.sidebar.setFixedWidth(66 if narrow else 238)
        short = self.height() <= 380
        pad = 6 if short else 13
        self.side_layout.setContentsMargins(12, pad, 12, pad)
        self.side_layout.setSpacing(2 if short else 4)
        for label in self.sidebar_labels:
            label.setVisible(not narrow)
        for nav in self.navigation.buttons():
            nav.setText("" if narrow else "  " + nav.accessibleName())
            if short:
                nav.setStyleSheet("text-align: center; padding: 4px 0;" if narrow else "padding: 4px 12px;")
            else:
                nav.setStyleSheet("text-align: center; padding: 8px 0;" if narrow else "")
        self.sidebar_toggle.setVisible(width >= 685)
        self.brand_mark.setVisible(not narrow or width < 685)
        self.brand_mark.setContentsMargins(7 if narrow else 10, 0, 0, 0)
        self.sidebar_toggle.setToolTip(("展开" if narrow else "收起") + "侧栏 · Ctrl+B")
        self.sidebar_toggle.setAccessibleName("展开侧栏" if narrow else "收起侧栏")
        self.theme_combo.setFixedWidth(42 if narrow else 170)
        self.glass_shortcut.setVisible(not narrow)
        self.theme_combo.setStyleSheet("QComboBox {padding: 8px 9px; color: transparent;}"
                                      "QComboBox::drop-down {width: 0;}"
                                      "QComboBox::down-arrow {image: none;}" if narrow else "")
        self._theme_icons()
        self.top_layout.setContentsMargins(12 if compact else 28, 10, 12 if compact else 24, 10)
        self.top_layout.setSpacing(3 if compact else 9)
        self.live_layout.setContentsMargins(2 if tiny else 13 if compact else 33, 0,
                                           2 if tiny else 13 if compact else 33, 0)
        self.controls_layout.setContentsMargins(*( (8, 9, 8, 8) if tiny else (15, 13, 15, 6) ))
        self.action_row.setSpacing(4 if compact else 10)
        for button in (self.demo_button, self.video_button, self.pip_shortcut, self.history_clear,
                       self.history_record, self.history_export):
            button.setText("" if compact else button.accessibleName())
        self.quick_tune.setText("停止" if compact else "测速中 · 停止")
        self.state_label.setVisible(not compact)
        self.hero_title.setStyleSheet("font-size: 21px;" if tiny else "")
        self.source_combo.setFixedWidth(104 if slim else 131 if compact else 150)
        self.target_combo.setFixedWidth(104 if slim else 131 if compact else 150)
        self.screen_combo.setFixedWidth(97 if tiny else 110)
        self.start_button.setMinimumWidth(108 if tiny else 128)
        self.source_icon.setVisible(not slim)
        if tiny:
            self.direction.removeWidget(self.placement_combo)
            self.secondary_row.insertWidget(0, self.placement_combo)
            self.secondary_row.addWidget(self.region_label, 1)
        else:
            self.secondary_row.removeWidget(self.placement_combo)
            self.direction.addWidget(self.placement_combo)
            self.screen_row.insertWidget(2, self.region_label, 1)
        self.screen_row.setStretch(self.screen_row.indexOf(self.screen_gap), 1 if tiny else 0)
        self.placement_combo.setFixedWidth(117 if compact else 134)
        for action in (self.full_button, self.select_button, self.custom_button):
            action.setText("" if tiny else action.accessibleName())
        self.scenes_button.setText("" if compact else "场景预设")
        self.hide_button.setText("" if tiny else ("显示译文" if self.overlay_hidden else "隐藏译文"))
        margin = 12 if tiny else 24 if compact else 36
        self.record_layout.setContentsMargins(margin, 10, margin, 18)
        self.settings_layout.setContentsMargins(margin, 16, margin, 24)
        self._settings_padding()
        self.history_hint.setVisible(not tiny)
        self.history_latest.setVisible(not slim)
        self.history_layout.setSpacing(2 if tiny else 6)
        self.record_layout.setSpacing(7 if short else 17)
        self.match_font_switch.setText("匹配原文字号（增加排版耗时）" if tiny else "逐行匹配原文字号（可能增加排版耗时）")
        for row, control in self.setting_rows:
            row.setDirection(row.Direction.TopToBottom if tiny else row.Direction.LeftToRight)
            control.setMinimumWidth(140 if tiny else 200 if compact else 270)
        for row in (self.maintenance_row, self.device_row):
            row.setDirection(row.Direction.TopToBottom if tiny else row.Direction.LeftToRight)
        for i, group in enumerate(self.metric_groups):
            for widget in group:
                widget.setVisible(not compact or i in ((3, 4) if tiny else (1, 2, 3, 4)))
        self.refresh_recent()
        self.refresh_live()

    def refresh_live(self):
        live = self.pages.currentIndex() == 0
        active = self.running or getattr(self, "_resume_after_display", False)
        self.quick_stop.setVisible(active and not live)
        self.language_label.setVisible(active and not self._narrow and self.height() > 490)
        self.hero_title.setVisible(not active and self.height() > 420)
        self.preview.setVisible(active and self.height() > 510)
        self.live_layout.setStretch(0, 0 if active else 9)
        self.live_layout.setStretch(self.live_layout.count()-1, 0 if active else 11)
        self.hide_button.setVisible(active)
        self.metrics.setVisible(active and live and self.height() > 475)
        self.notices.setVisible(live or self.state_label.text() == "需要处理")
        self.state_label.setVisible(self.width()-self.sidebar.width() >= 620 and
                                    (active or self.state_label.text() == "需要处理"))
        self.demo_button.setVisible(live and self.width() >= 445 and not (self.width() < 550 and active))
        self.video_button.setVisible(live)
        if live and active and self.width()-self.sidebar.width() < 790:
            self.video_button.setText("")
        elif live:
            self.video_button.setText("" if self.width()-self.sidebar.width() < 620 else "视频字幕")
        self.pip_shortcut.setVisible(live)
        self.commands_button.setVisible(self.width() >= 550 or not self.calibration.busy)
        self.quick_tune.setVisible(self.pages.currentIndex() != 2 and self.calibration.busy)

    def refresh_page(self, index):
        nav = self.navigation.button(index)
        nav.setChecked(True)
        self.page_title.setText(nav.accessibleName())
        self.refresh_live()
        if index == 4:
            self.quick_text.focus_input()

    def _theme_icons(self):
        ink = colors(self.dark_theme)["foreground"]
        for index, name in enumerate(("sun", "moon", "monitor")):
            self.theme_combo.setItemIcon(index, icon(name, ink))
        self.brand_mark.setPixmap(icon("brand", ink, 28).pixmap(28, 28))

    def queue_recent(self):
        if not self.history_delay.isActive():
            self.history_delay.start()

    def refresh_recent(self):
        if getattr(self, "_narrow", False) or self.height() < 536 or self.history.document().isEmpty():
            self.recent_panel.hide()
            return
        block = self.history.document().lastBlock()
        limit = min(len(self.recent_items), max(1, (self.height()-500)//40))
        self.recent_panel.show()
        for index, button in enumerate(self.recent_items):
            show = block.isValid() and index < limit
            button.setVisible(show)
            if show:
                label = block.text()
                button.setText(button.fontMetrics().elidedText(label, Qt.ElideRight, 182).replace("&", "&&"))
                button.setToolTip(label[:250])
                button.setAccessibleName(label[:250])
                button.history_block = block
                block = block.previous()

    def jump_history(self, row):
        from PySide6.QtGui import QTextCursor
        block = getattr(self.recent_items[row], "history_block", None)
        if block is None or not block.isValid():
            self.refresh_recent()
            return
        self.history_search.clear()
        self.pages.setCurrentIndex(1)
        cursor = QTextCursor(block)
        cursor.select(QTextCursor.BlockUnderCursor)
        self.history.setTextCursor(cursor)
        self.history.centerCursor()
        self.history.setFocus()

    def find_history(self, *_args, advance=False):
        from PySide6.QtGui import QTextCursor
        query = self.history_search.text().strip()
        self.history_next.setEnabled(bool(query))
        self.history_hint.clear()
        cursor = self.history.textCursor()
        if not advance:
            cursor.movePosition(QTextCursor.Start)
            self.history.setTextCursor(cursor)
        if query and not self.history.find(query):
            self.history.moveCursor(QTextCursor.Start)
            if not self.history.find(query):
                self.history_hint.setText("未找到")

    def clear_history(self):
        self.history.clear()
        self.history_search.clear()
        for button in self.recent_items:
            button.history_block = None
            button.setText("")
            button.setToolTip("")
            button.setAccessibleName("")
        self.refresh_recent()

    def changeEvent(self, event):
        super().changeEvent(event)
        if (event.type() == QEvent.ActivationChange and self.isActiveWindow()
                and getattr(self, "glass_enabled", False) and hasattr(self, "motion_combo")
                and self.motion_combo.currentData() == "auto"):
            self._sync_motion()
        if event.type() == QEvent.ActivationChange and getattr(self, "running", False):
            self.overlay.update()
            self._live_feedback()

    def change_placement(self, *args):
        self.overlay.placement = self.placement_combo.currentData()
        self.settings.setValue("placement", self.overlay.placement)
        self.refresh_labels()

    def change_context(self, checked):
        self.settings.setValue("translation/context", checked)
        self.refresh_glossary()

    def refresh_glossary(self):
        pair = self.language_pair
        supported = pair == DEFAULT_PAIR
        self.context_switch.setEnabled(supported)
        hint = ("仅限英语译简体中文。参考附近几行判断多义词，例如在默认浏览器列表中识别 Edge。"
                "只在本机处理，不会把不同段落合并翻译。" if supported else
                "当前语言方向暂不支持上下文判断。切回英语译简体中文后会沿用之前的选择。")
        self.context_hint.setText(hint)
        entries = self.lexicon.select(pair, self.missing_resources)
        self.glossary_page.set_extensions(pair, entries, self.lexicon.error)
        personal = {t.source: t.target if t.enabled else None
                    for t in self.glossary_page.terms.values() if t.pair == pair}
        phrases = self.lexicon.phrases | self.glossary_page.active_phrases(pair)
        self.pipeline.set_glossary(pair, self.glossary_page.entries(pair),
                                   context=supported and self.context_switch.isChecked(),
                                   retain_other_pairs=False, phrases=phrases,
                                   personal=personal)

    def resources_changed(self, missing):
        changed = self.missing_resources ^ missing
        self.missing_resources = missing
        self.quick_text.resources_changed()
        if changed.intersection({"game", "daily"}):
            self.glossary_page.reload_builtins()
        pair = update_language_pickers(self, self.language_pair)
        if pair != self.language_pair:
            self._set_languages(*pair)
            self.notice.setText("已切回英语译简体中文。可在「词库管理」恢复其他语言。")
        else:
            self.refresh_glossary()

    def swap_languages(self, *args):
        self._set_languages(*reversed(self.language_pair))

    def change_language(self, *args):
        source, target = self.source_combo.currentData(), self.target_combo.currentData()
        if source == target:
            self.swap_languages()
        else:
            self._set_languages(source, target)

    def _set_languages(self, source, target, *, restart=True):
        if not pair_enabled((source, target), self.missing_resources):
            update_language_pickers(self, self.language_pair)
            self.notice.setText("此方向需要额外语言资源，请到「词库管理」中恢复。")
            return
        self.cancel_calibration()
        if self.video_options.external == "audio" and source != "en":
            self.stop()
        self.language_pair = source, target
        self.last_texts = ()
        self._recent_texts.clear()
        self.refresh_glossary()
        update_swap(self, self.language_pair)
        for key, combo, code in (("source", self.source_combo, source), ("target", self.target_combo, target)):
            with QSignalBlocker(combo):
                combo.setCurrentIndex(combo.findData(code))
            self.settings.setValue("language/" + key, code)
        self.language_label.setText(f"{LANGUAGES[source]} → {LANGUAGES[target]}")
        self.reset_routing()
        if self.running and restart:
            self._start_session()
        self.schedule_calibration()

    def change_interval(self, *args):
        ms = self.interval_combo.currentData()
        self.settings.setValue("interval_ms", ms)
        self.interval_metric.setText(f"{ms} ms" if ms else "自动")
        if self.running:
            self.pipeline.set_interval(ms)

    def show_device_info(self, stats=None):
        self._fallback_notice = ""
        self.device_detail.setToolTip("\n".join(self.inventory.warnings))
        if self._missing_adapters:
            self._fallback_notice = "上次选择的" + "、".join(self._missing_adapters) + "显卡不可用，暂用 CPU。"
        if not stats:
            if self._fallback_notice:
                detail = self._fallback_notice
            elif self._gpu_blocked:
                detail = "仅 GPU 模式不可用。识别和当前语言的翻译都需要可用的显卡后端。"
            elif not self._inventory_ready:
                detail = "正在检测这台电脑的显卡，仍可手动选择 CPU。"
            elif self._mode() == "gpu":
                detail = "两步均使用 GPU 后端。显卡出错时暂停，采集、调度和部分算子仍会使用 CPU。"
            elif self._mode() == "cpu":
                detail = "文字识别与翻译均使用 CPU，线程设置只作用于翻译。"
            elif self.group_plan.groups and self.device_combos["translate"].currentData() == "auto":
                detail = "翻译使用手动分配的 CPU 线程。识别设为自动择优时，会按这个分组重新测速。"
            elif not self.inventory.ocr and not self.inventory.translate:
                detail = ("未能完成显卡检测，暂用 CPU。可重新检测。" if self.inventory.warnings
                          else "未检测到可用的硬件加速设备，识别和翻译均使用 CPU。")
            elif any(":session-" in c.currentData() for c in self.device_combos.values()):
                detail = "驱动没有提供唯一标识。这张同型号显卡的选择仅在本次运行有效。"
            elif self.language_pair != DEFAULT_PAIR:
                detail = "当前语言组合支持 CPU 和 CUDA 翻译。DirectML 可用于识别，英语译简体中文时也可用于翻译。"
            else:
                detail = ("手动选择任一步会进入自定义分工，其他自动项将按新设置重新测速。"
                          if self._mode() == "auto" else "手动设置保持不变，自动项会重新测速。所选显卡不可用时，该步暂用 CPU。")
            self.device_detail.setText(detail)
            return
        devices, reasons, failed = [], [], []
        for stage, title in (("ocr", "识别"), ("translate", "翻译")):
            current = stats.get(stage + "_device")
            if current in ("cuda", "dml"):
                backend = stats[stage + "_backend"]
                name = backend
            elif current == "cpu":
                name = stats.get(stage + "_backend", "CPU")
            else:
                name = "已用缓存" if stats.get("cache_hits") else "待命"
            devices.append(f"{title}  {name}")
            if stats.get(stage + "_fallback"):
                failed.append(title)
                reasons.append(title + " · " + stats[stage + "_fallback"])
        if failed:
            self._fallback_notice = "、".join(failed) + "无法使用 GPU，已自动切回 CPU。"
            self.device_detail.setToolTip("\n".join(reasons))
        self.device_detail.setText("\n".join(devices) +
                                   ("\n" + self._fallback_notice if self._fallback_notice else ""))

    def refresh_labels(self):
        self.overlay.relayout()
        self.overlay.update()
        self.preview.update()
        self.pip.update()
        if self.running:
            self._live_feedback()

    def _settings_padding(self):
        margin = (10 if self._layout_mode[2] else 22) if self.glass_enabled else 0
        self.preferences_layout.setContentsMargins(margin, margin, margin, margin)

    def _apply_glass(self):
        self.glass_shortcut.setChecked(self.glass_enabled)
        self.glass_shortcut.setToolTip(("关闭" if self.glass_enabled else "开启") + "晶透玻璃")
        self._settings_padding()
        self.workspace.widget().set_surface(self.glass_enabled, self.dark_theme)
        self.wallpaper.sync(self.glass_enabled)
        self._sync_motion()
        self.quick_text.apply_theme(self.dark_theme, self.glass_enabled)
        shadow = self.composer.graphicsEffect()
        shadow.setBlurRadius(22 if self.glass_enabled else 12)
        shadow.setOffset(0, 4 if self.glass_enabled else 2)
        shadow.setColor(QColor(7, 34, 75, 47) if self.glass_enabled else QColor(0, 0, 0, 24))

    def change_glass(self, checked):
        self.glass_enabled = checked
        save_glass(self.settings, checked)
        QApplication.instance().setStyleSheet(stylesheet(self.dark_theme, checked))
        self._apply_glass()

    def _sync_motion(self):
        preference = self.motion_combo.currentData()
        self.motion_combo.setEnabled(self.glass_enabled)
        motion = self.workspace.widget().motion
        motion.configure(self.glass_enabled, preference)
        if not motion.enabled:
            for row in self.workspace.widget().rows:
                row.cancel()
        if not self.glass_enabled:
            message = "开启晶透玻璃后，可以启用按压回弹和图标微光。"
        elif motion.enabled:
            message = "按住实时翻译页的「整屏」向旁边拖动，玻璃会靠近融合，松手回弹。悬停微光只在图标上出现。"
        elif preference == "auto":
            message = "Windows 已关闭动画效果。选择「开启」可单独打开玻璃动效。"
        else:
            message = "保留静态玻璃，关闭回弹、融合和图标微光。"
        self.motion_hint.setText(message)

    def change_motion(self, *_):
        self.settings.setValue("ui/glass_motion", self.motion_combo.currentData())
        self._sync_motion()

    def change_theme(self, *args):
        self.settings.setValue("theme", self.theme_combo.currentData())
        self.apply_theme()

    def apply_theme(self, *args):
        if self._applying_theme:
            return
        self._applying_theme = True
        try:
            app = QApplication.instance()
            choice = self.theme_combo.currentData()
            self.dark_theme = choice == "dark" or (choice == "system" and
                app.styleHints().colorScheme() == Qt.ColorScheme.Dark)
            apply_palette(app, self.dark_theme)
            app.setStyleSheet(stylesheet(self.dark_theme, self.glass_enabled))
            self._apply_glass()
            self.preview.set_theme(self.dark_theme)
            theme = colors(self.dark_theme)
            for item in self.findChildren(QPushButton):
                name = item.property("iconName")
                if name:
                    item.setIcon(icon(name, theme["primary_icon"] if item.property("primaryIcon") else theme["icon"], item.iconSize().width()))
            self.source_icon.setPixmap(icon("monitor", theme["icon"]).pixmap(19, 19))
            self._theme_icons()
            set_titlebar_dark(self, self.dark_theme)
        finally:
            self._applying_theme = False

    def set_button_icon(self, widget, name):
        widget.setProperty("iconName", name)
        theme = colors(self.dark_theme)
        widget.setIcon(icon(name, theme["primary_icon"] if widget.property("primaryIcon") else theme["icon"], widget.iconSize().width()))

    def toggle(self):
        if self.managing_packs:
            return
        if self.running or self._resume_after_display:
            self.stop()
            return
        if not self.check_display_before_start():
            self.wait_to_start()
            return
        if self._gpu_blocked and not self._needs_rebind:
            self.on_error("仅 GPU 模式不支持当前设备和语言，请更改硬件分工或语言。")
            return
        root = default_model_dir()
        if not pair_enabled(self.language_pair, self.missing_resources):
            self.on_error("请在「词库管理」中恢复此方向的语言资源。")
            return
        if not (root / "model" if self.language_pair == DEFAULT_PAIR else root.parent / "m2m100").is_dir():
            self.on_error("缺少离线翻译模型，请检查程序文件。")
            return
        if not self.overlay.activate(self.current_screen()):
            self.overlay.hide()
            self.on_error("系统无法排除悬浮层采集，已停止启动以避免译文被重复识别。需要 Windows 10 2004 或更新版本。")
            return
        if not exclude_from_capture(self) or not exclude_from_capture(self.pip):
            self.overlay.hide()
            self.on_error("无法排除控制台或画中画采集，请重启应用后再试。")
            return
        self.reset_routing()
        self.running = True
        self.overlay_hidden = False
        self.hide_button.setAccessibleName("隐藏译文")
        self.hide_button.setText("" if self._layout_mode[2] else "隐藏译文")
        self.set_button_icon(self.hide_button, "eye_off")
        self.overlay.region = self.logical_region()
        self.start_button.setText("暂停翻译")
        self.start_button.setAccessibleName("暂停翻译")
        self.set_button_icon(self.start_button, "pause")
        self.refresh_live()
        self.screen_combo.setEnabled(False)
        self._start_session()

    def _start_session(self):
        # Invalidate pending results and reset labels, leaving the screen,
        # selection, preview and visibility controls in their current state.
        self.anchors.clear()
        self.history.reset_counters()
        self._recent_texts.clear()
        self._live_status = ""
        self.show_device_info()
        self._reset_times()
        if not self._bindings_ready():
            self.state_label.setText("正在确认显卡")
            self.notice.setText("系统已重启或显卡配置发生变化，确认当前显卡编号后自动开始。")
            return
        if self._gpu_blocked:
            self.on_error("仅 GPU 模式下当前语言或设备不可用，已暂停。请更改硬件分工或语言。")
            return
        if not self._inventory_ready and self._mode() != "cpu" and (
                self._mode() == "gpu" or any(c.currentData() == "auto" for c in self.device_combos.values())):
            self.state_label.setText("正在检测设备")
            self.notice.setText("正在检测显卡，完成后自动开始。")
            return
        self.state_label.setText("正在加载模型")
        self.notice.setText("正在准备识别和翻译，切换窗口后会继续运行。")
        self._latest_profile = None
        self._active_plan = self._plan()
        self._active_group_plan = self.runtime_plan(self._active_plan[0])
        self._active_devices, threads, strict = self._active_plan
        self._active_parallel = (self._active_devices.translate == CPU and not strict
                                 and self.measurements.parallel(self.language_pair, threads))
        self.pipeline.start(self.region, interval_ms=self.interval_combo.currentData(),
                            device=self._active_devices, source=self.language_pair[0],
                            target=self.language_pair[1], threads=threads, gpu_only=strict,
                            refresh_hz=self.current_screen().refreshRate(), parallel=self._active_parallel,
                            group_plan=self._active_group_plan, video=self.video_options)
        if self.video_dialog is not None and self.video_options.external:
            # External captions have no video frame. Use a neutral preview
            # rather than retaining any previous screen or opening a capture.
            w, h = self.region.width, self.region.height
            scale = min(1., 960/max(w,h))
            image = QImage(max(1,round(w*scale)), max(1,round(h*scale)), QImage.Format_RGB32)
            image.fill(QColor("#17191f"))
            self.preview.image = self.pip.image = image
            self.overlay.set_frame(image)
            self.preview.update()
            self.pip.update()
            self.video_dialog.resume()
        self.schedule_calibration()

    def _reset_times(self):
        ms = self.interval_combo.currentData()
        self.interval_metric.setText(f"{ms} ms" if ms else "自动")
        for metric in (self.ocr_metric, self.translate_metric, self.latency_metric):
            metric.setText("—")
            metric.setToolTip("")

    def stop(self):
        self._resume_after_display = False
        self._active_plan = None
        if self.running and self.calibration.busy:
            self.cancel_calibration()
            self.calibration_detail.setText("已暂停测速，可点击重新测速。")
        self.running = False
        self._active_devices = None
        self.pipeline.stop()
        if self.video_dialog is not None:
            self.video_dialog.pause()
        self.anchors.clear()
        self.overlay.set_lines([])
        self.overlay.set_frame(QImage())
        self.overlay.hide()
        self.preview.image = QImage()
        self.preview.update()
        self.pip.lines = []
        self.pip.image = QImage()
        self.pip.update()
        self.start_button.setText("开始翻译")
        self.start_button.setAccessibleName("开始翻译")
        self.set_button_icon(self.start_button, "play")
        self._reset_times()
        self.screen_combo.setEnabled(True)
        self.state_label.setText("已暂停")
        self.refresh_live()
        self.show_device_info()
        self.count_metric.setText("0")
        self.notice.setText("已暂停采集和推理。可重新框选区域或切换语言。")

    def toggle_overlay(self):
        self.overlay_hidden = not self.overlay_hidden
        self.hide_button.setAccessibleName("显示译文" if self.overlay_hidden else "隐藏译文")
        self.overlay.setVisible(self.running and not self.overlay_hidden)
        self.hide_button.setText("" if self._layout_mode[2] else ("显示译文" if self.overlay_hidden else "隐藏译文"))
        self.set_button_icon(self.hide_button, "eye" if self.overlay_hidden else "eye_off")
        self._live_feedback()

    def on_lines(self, lines):
        if not self.running:
            return
        page = self.pipeline.following_page
        if self.pipeline.tracking_motion:
            # A measured 1 px scroll is real motion, not OCR jitter.
            self.anchors.clear()
        else:
            lines = self.anchors.update(lines)
        region = self.overlay.region
        sx, sy = self.display_scale()
        mapped = [TranslatedLine(l.source, l.text,
                    Box(region.x+l.box.x/sx, region.y+l.box.y/sy,
                         l.box.w/sx, l.box.h/sy), l.is_unit) for l in lines]
        self.overlay.set_lines(mapped)
        self.preview.update()
        self.pip.lines = lines
        self.pip.update()
        self._live_feedback()
        if not self.history.recording:
            return
        texts = tuple((l.source, l.text) for l in lines if l.text)
        if self.history.document().isEmpty():
            self._recent_texts.clear()
            self.history.reset_counters()
        if texts and texts != self.last_texts:
            seen = set(self._recent_texts if page else self.last_texts)
            additions = []
            slots = {}
            for line in lines:
                if not line.text:
                    continue
                entry = line.source, line.text
                if line.is_unit:
                    # A unit can occur in dozens of rows. Record it just once.
                    if entry not in seen and entry not in self._recent_texts:
                        additions.append(entry)
                        seen.add(entry)
                    continue
                plan = classify(line.source, self.language_pair)
                numeric = plan and (plan.key.startswith(("label:", "count:", "rate:"))
                                    or plan.key == "download" and line.source.endswith(("%", "％", "%)")))
                if numeric:
                    # Join only readouts at the same location. Player names
                    # and inventory messages remain separate history events.
                    box = line.box
                    key = plan.key
                    if key == "download":
                        key += re.sub(r"\s*\(?\d{1,3}[%％]\)?$", "", line.source)
                    slots[entry] = (self.language_pair, key, round(box.x / 16), round(box.y / 12))
                if entry not in seen or (numeric and entry not in self.last_texts):
                    additions.append(entry)
                    if page:
                        seen.add(entry)
            self._recent_texts.extend(additions)
            if additions:
                self.history.append_live(additions, self.language_pair, slots)
        self.last_texts = texts

    def on_frame(self, frame):
        if self.running:
            self.preview.set_frame(frame)
            self.overlay.set_frame(self.preview.image)
            self.pip.image = self.preview.image
            if self.pip.isVisible() and not self.pip.transparent:
                self.pip.update()

    def on_stats(self, stats):
        if not self.running:
            return
        self.show_device_info(stats)
        if "interval_ms" in stats:
            auto = not self.interval_combo.currentData()
            self.interval_metric.setText(("自动 " if auto else "") + f"{stats['interval_ms']} ms")
        for stage, widget in [("ocr", self.ocr_metric), ("translate", self.translate_metric)]:
            current = stats.get(stage + "_device")
            if stage == "translate" and stats.get("translation_cached"):
                widget.setText("已缓存")
                widget.setToolTip("本次识别的文字均已翻译，直接复用译文。")
                continue
            if current:
                label = "CPU" if current == "cpu" else "GPU"
                widget.setText(f"{label}  {stats[stage + '_ms']:.0f} ms")
                widget.setToolTip(stats.get(stage + "_fallback") or stats[stage + "_backend"])
            else:
                widget.setText("缓存" if stats.get("cache_hits") else "—")
        if "latency_ms" in stats:
            self.latency_metric.setText(f"{stats['latency_ms']:.0f} ms")
        self._live_feedback()
        self.adapt_hardware(stats)

    def on_status(self, text):
        self._live_status = text
        self._live_feedback()

    def _live_feedback(self):
        if not self.running:
            return
        lines = self.overlay.lines
        total = len(lines)
        translated = sum(bool(line.text) for line in lines)
        shown = self.overlay.visible_count()
        self.count_metric.setText(f"{shown} / {translated}")
        detail = self._live_status
        if not detail:
            return
        if self.overlay_hidden:
            state, detail = "译文已隐藏", "点击「显示译文」或按 Ctrl + Alt + H 恢复悬浮译文。"
        elif translated and not shown:
            if self.overlay.placed:
                state, detail = "译文已就绪", "切回网页或游戏即可查看译文。译幕窗口会遮住它后面的文字。"
            else:
                state, detail = "译文已就绪", "文字过小或重叠。请放大网页，或在「翻译记录」中查看全文。"
        elif translated < total:
            state = "正在翻译"
            detail = f"已识别 {total} 行，已翻译 {translated} 行。" + (
                "首次加载翻译模型可能需要数秒。" if not translated else "")
        elif translated:
            state = "实时翻译中"
            if detail in ("实时识别中", "正在翻译…"):
                detail = f"已翻译 {translated} 行。切回网页或游戏即可查看。"
        elif detail == "实时识别中":
            state = "等待原文"
            detail = (f"未识别到{LANGUAGES[self.language_pair[0]]}文字。请切到目标网页，"
                      "检查显示器和原文语言，或框选正文。")
        elif detail.startswith("画面采集暂时中断"):
            state = "正在重新连接"
        elif detail.startswith("正在跟随"):
            state = "正在跟随滚动"
        elif detail.startswith(("正在启用", "正在加载")):
            state = "正在加载模型"
        else:
            state = "正在识别"
        if self.video_options.external:
            name = "字幕文件" if self.video_options.external == "track" else "系统声音"
            state = name
            if self.video_options.external == "audio":
                detail = "正在识别默认播放设备的英语。暂停翻译可停止收听。"
            elif not total:
                detail = "已载入字幕，等待下一句。可在「视频字幕」调整时间。"
        elif getattr(self.pipeline, "video_notice", ""):
            detail = self.pipeline.video_notice
        elif self.video_options.explicit and not total and state == "等待原文":
            state = "等待字幕"
            detail = "请确认播放器中能看到原文字幕。若只有英语对白，可在「视频字幕」中选择「系统声音」。"
        self.state_label.setText(state)
        self.notice.setText(self._fallback_notice + detail)

    def on_error(self, text):
        logging.error("Pipeline error: %s", text)
        if self.running:
            self.stop()
        self.state_label.setText("需要处理")
        self.refresh_live()
        self.notice.setText(text)

    def change_match_font(self, checked):
        self.overlay.match_font = checked
        self.font_slider.setEnabled(not checked)
        self.settings.setValue("match_font", checked)
        self.refresh_labels()

    def font_changed(self, value):
        self.font_value.setText(f"{value} pt")
        self.overlay.font_size = value
        self.pip.font_size = value
        self.refresh_labels()
        self.settings.setValue("font_size", value)

    def show_pip(self, enabled):
        self.pip.set_locked(self.pip_lock.isChecked())
        self.pip.setVisible(enabled)
        if enabled:
            if self.running and not exclude_from_capture(self.pip):
                self.on_error("画中画无法排除采集，已暂停翻译。请重启应用后再试。")

    def pip_mode_changed(self, index):
        self.pip.transparent = index == 0
        self.pip.update()

    def open_demo(self):
        if self.demo is None:
            self.demo = DemoScene()
        self.demo.show()
        self.demo.raise_()

    def closeEvent(self, event):
        if self.managing_packs:
            event.ignore()
            return
        if self._closing:
            event.accept()
            return
        self._closing = True
        self.workspace.widget().sky.arm(False)
        self.wallpaper.clear()
        for dialog in (self.command_palette, self.scene_dialog):
            if dialog is not None:
                dialog.reject()
        self.quick_text.shutdown()
        if self.group_editor is not None:
            self.group_editor.reject()
        self.unwatch_displays()
        self.cancel_calibration()
        self.probe.close()
        self.stop()
        self.hotkeys.stop()
        if self.video_dialog is not None:
            self.video_dialog.shutdown()
        self.pipeline.shutdown()
        self.overlay.close()
        self.pip.close()
        if self.selector:
            self.selector.close()
        if self.demo:
            self.demo.close()
        event.accept()


def _has_warnings(report):
    return any(row["status"] == "warning" for row in report["checks"])


def _launch_window(*, settings=None, unattended=False):
    """The same first-run and daily path is used by the hidden launch probe."""
    from .maintenance import _ready, show_health, summarize
    from .startup import StartupCache

    cache = StartupCache()
    inventory = cache.read()
    reused = inventory is not None
    if reused:
        reminder = "上次检查有提醒。" if cache.warned else ""
        summary = f"本机已通过自检，本次已跳过。{reminder}可点击「设备自检」重新检查。"
    else:
        result = show_health(unattended=unattended)
        if result is None:
            return None, False
        report, inventory = result
        if not report.get("passed") or not report.get("checks"):
            return None, False
        summary = summarize(report)
    window = MainWindow(settings=settings, checked_inventory=inventory, auto_tune=not reused,
                        register_hotkeys=not unattended)
    window.health_summary.setText(summary)
    window.startup_cache = cache
    if reused:
        window._needs_rebind = cache.rebind
        _ready()  # The portable launcher also waits for Qt on the fast path.
    else:
        cache.save(inventory, warned=_has_warnings(report))
    return window, reused


def _check_launch(app, output):
    """Share a disposable local profile across two processes, never the user's."""
    import json
    from time import monotonic

    output = Path(output).resolve()
    local = output.parent / ".yimu-launch-test"
    local.mkdir(parents=True, exist_ok=True)
    os.environ["LOCALAPPDATA"] = str(local)
    settings = QSettings(str(local / "preferences.ini"), QSettings.IniFormat)
    started = monotonic()
    window, reused = _launch_window(settings=settings, unattended=True)
    result = dict(passed=False, reused=reused, health_ran=not reused)
    if window is not None:
        try:
            window.setAttribute(Qt.WA_DontShowOnScreen)
            window.show()
            app.processEvents()
            # Inspect the timer immediately, before the first-run calibration
            # can start. No translation, hotkeys or desktop capture in this mode.
            window.pages.setCurrentIndex(2)
            scheduled = window._tune_delay.isActive()
            probing = window.probe.folder is not None
            result.update(inventory_ready=window._inventory_ready, gpu_probe=probing,
                          auto_tune=window._auto_tune, tune_scheduled=scheduled,
                          rebind_required=window._needs_rebind,
                          gpu_counts=[len(window.inventory.ocr), len(window.inventory.translate)],
                          summary=window.health_summary.text(),
                          passed=(window._inventory_ready and not probing and not window.calibration.busy
                                  and window._auto_tune != reused and scheduled != reused))
        finally:
            window.close()
            app.processEvents()
    result["elapsed_ms"] = round((monotonic() - started) * 1000)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    return 0 if result["passed"] else 1


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--measure-stage":
        from .performance import run_job
        sys.exit(run_job(sys.argv[2], sys.argv[3]))
    if len(sys.argv) == 3 and sys.argv[1] == "--probe-devices":
        from .devices import write_inventory
        write_inventory(sys.argv[2])
        return
    if len(sys.argv) == 3 and sys.argv[1] == "--check-devices":
        from .device_check import check_devices
        sys.exit(check_devices(sys.argv[2]))
    if len(sys.argv) == 3 and sys.argv[1] == "--check-languages":
        from .language_check import check_languages
        sys.exit(check_languages(sys.argv[2]))
    if len(sys.argv) == 3 and sys.argv[1] in ("--check-page", "--check-groups"):
        from .diagnostics import check_page
        sys.exit(check_page(sys.argv[2], grouped=sys.argv[1] == '--check-groups'))
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        from .diagnostics import self_test
        sys.exit(self_test(sys.argv[2]))
    from .maintenance import show_health, summarize
    enable_dpi_awareness()
    app = QApplication(sys.argv)
    app.setApplicationName("译幕")
    app.setStyle("Fusion")
    app.setWindowIcon(app_icon())
    diagnostic = len(sys.argv) == 3 and sys.argv[1] == "--check-startup"
    launch_probe = len(sys.argv) == 3 and sys.argv[1] == "--check-launch"
    settings = None if diagnostic or launch_probe else QSettings("LinguaGlass", "LinguaGlass")
    chosen = "system" if settings is None else saved_theme(settings)
    dark = chosen == "dark" or (chosen == "system" and app.styleHints().colorScheme() == Qt.ColorScheme.Dark)
    apply_palette(app, dark)
    glass = settings is not None and saved_glass(settings)
    app.setStyleSheet(stylesheet(dark, glass))
    app.setQuitOnLastWindowClosed(False)
    if launch_probe:
        sys.exit(_check_launch(app, sys.argv[2]))
    if diagnostic:
        # Exercise startup and the real controls without hotkeys or user settings.
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            os.environ["LOCALAPPDATA"] = folder
            result = show_health(unattended=True)
            if result is None:
                sys.exit(1)
            report, inventory = result
            settings = QSettings(str(Path(folder) / "test.ini"), QSettings.IniFormat)
            window = MainWindow(auto_tune=False, settings=settings, register_hotkeys=False,
                                checked_inventory=inventory)
            window.setAttribute(Qt.WA_DontShowOnScreen)
            window.health_summary.setText(summarize(report))
            window.show()
            app.processEvents()
            # Complete deferred cleanup of the startup dialog before checking
            # the same display gate that the first click will use.
            app.sendPostedEvents(None, QEvent.DeferredDelete)
            app.processEvents()
            from .diagnostics import check_start_flow, check_context_flow
            flow = check_start_flow(window)
            flow["daily_and_context"] = check_context_flow(window)
            from .types import OCRLine
            area = Box(20, 10, 180, 30)
            engine = window.pipeline._english_context
            joined = engine.resolve([OCRLine("GoogleChrome", area)]) if engine else {}
            flow["chrome_label"] = joined.get(0) == (None if "daily" in window.missing_resources else "谷歌浏览器")
            flow["personal_list_empty"] = window.glossary_page.model.rowCount() == 0
            flow["source_size"] = (window.overlay.match_font and window.match_font_switch.isChecked()
                                   and "耗时" in window.match_font_switch.text())
            extension_rows = window.glossary_page.extended
            report["en_zh_extensions"] = len(extension_rows)
            if not {"lex_en", "lex_zh"}.intersection(window.missing_resources):
                flow["lexicon"] = (len(extension_rows) >= 9000 and
                                   window.glossary_page.entries(DEFAULT_PAIR).get("Manage search engines") == "管理搜索引擎")
            else:
                flow["lexicon"] = not extension_rows
            report.update(flow)
            report["removed_packs"] = sorted(window.missing_resources)
            report["languages"] = [window.source_combo.count(), window.target_combo.count()]
            report["title"] = window.glossary_page.entries(DEFAULT_PAIR).get("Tomb Raider")
            expected_title = None if "game" in window.missing_resources else "古墓丽影"
            report["passed"] = report["passed"] and all(flow.values()) and report["title"] == expected_title
            report["controls"] = [window.health_button.text(), window.transfer_button.text()]
            report["summary"] = window.health_summary.text()
            window.close()
            app.processEvents()
            settings.sync()
            Path(sys.argv[2]).write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
        if not report["passed"]:
            sys.exit(1)
        return
    window, _ = _launch_window(settings=settings)
    if window is None:
        return
    app.setQuitOnLastWindowClosed(True)
    logdir = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "LinguaGlass"
    try:
        logdir.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(filename=logdir/"app.log", level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(message)s", encoding="utf-8")
    except OSError:
        window.notice.setText("无法写入本机日志，仍可使用翻译。可点击「设备自检」检查目录权限。")
    window.show()
    sys.exit(app.exec())
