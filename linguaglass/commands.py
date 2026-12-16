"""Window-local command search. No global hotkeys or keystroke capture."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout

from .appearance import colors
from .displays import dialog_screen
from .glass_controls import GlassDialog
from .icons import icon
from .native import exclude_from_capture, set_titlebar_dark


@dataclass(frozen=True)
class Command:
    label: str
    symbol: str
    invoke: Callable[[], None]
    tags: str = ""

    def matches(self, words):
        text = (self.label + " " + self.tags).casefold()
        return all(part in text for part in words)


def commands_for(w):
    def page(index):
        w.pages.setCurrentIndex(index)

    def open_quick():
        page(4)
        w.quick_text.focus_input()

    def find_record():
        page(1)
        w.history_search.setFocus()
        w.history_search.selectAll()

    def open_terms():
        page(3)
        w.glossary_page.setCurrentIndex(0)

    def open_resources():
        page(3)
        w.glossary_page.setCurrentIndex(1)

    def live_action(action):
        page(0)
        action()

    recording = w.history.recording
    active = w.running or w._resume_after_display
    options = [
        Command("实时翻译", "translation", lambda: page(0), "屏幕 主页 首页 screen"),
        Command("随手译", "quick_text", open_quick, "粘贴 输入 文字 文本 quick text"),
        Command("场景预设", "scenes", w.open_scenes, "保存 范围 网页 阅读 游戏 底部 字幕 区域 scenes"),
        Command("视频字幕", "video", w.open_video, "视频 场景 识别 字幕 播放 语音 SRT VTT ASS CC audio video"),
        Command("查找翻译记录", "history", find_record, "会话 搜索 历史 history"),
        Command("个人词条", "glossary", open_terms,
                "词库管理 纠正 翻译 dictionary"),
        Command("语言资源", "glossary", open_resources, "词库管理 模型 删除 恢复 语言包"),
        Command("设置", "settings", lambda: page(2), "硬件 自动择优 CPU GPU 性能 间隔 设备 分组 settings"),
        Command("暂停翻译" if active else "开始翻译", "pause" if active else "play",
                lambda: live_action(w.toggle), "实时 开关 Ctrl Alt T"),
        Command("关闭画中画" if w.pip_enabled.isChecked() else "打开画中画", "pip", w.pip_enabled.click,
                "小窗 pip Ctrl Alt P"),
        Command("恢复记录" if not recording else "暂停记录", "history", w.toggle_recording,
                "隐私 保存 无痕"),
        Command("关闭晶透玻璃" if w.glass_enabled else "开启晶透玻璃", "droplet", w.glass_switch.click,
                "外观 透明 glass"),
        Command("展开侧栏" if w._narrow else "收起侧栏", "sidebar", w.toggle_sidebar, "导航 Ctrl B")
    ]
    if not w.sidebar_toggle.isVisible():
        options.pop()
    if w.running:
        options.append(Command("显示译文" if w.overlay_hidden else "隐藏译文",
                               "eye" if w.overlay_hidden else "eye_off", w.toggle_overlay, "悬浮 Ctrl Alt H"))
    if not active:
        options.extend([
            Command("自定义识别范围", "adjust", lambda: live_action(w.edit_region), "区域 长宽 像素"),
            Command("框选区域", "select_region", lambda: live_action(w.select_region), "范围 鼠标 识别"),
            Command("恢复整屏识别", "full", lambda: live_action(w.choose_full_screen), "全屏 范围")])
    if not w.history.document().isEmpty():
        options.append(Command("导出翻译记录", "export", w.history.export_records, "保存 TXT JSON"))
    for i, symbol in enumerate(("sun", "moon", "monitor")):
        options.append(Command("外观 · " + w.theme_combo.itemText(i), symbol,
                               lambda index=i: w.theme_combo.setCurrentIndex(index), "主题 颜色 模式"))
    return options


class CommandPalette(GlassDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.setObjectName("commandPalette")
        self.setWindowTitle("快捷操作")
        self.setWindowModality(Qt.WindowModal)
        self.action = None
        self.commands = commands_for(owner)
        self.query = QLineEdit()
        self.query.setObjectName("termSearch")
        self.query.setAccessibleName("搜索操作")
        self.query.setPlaceholderText("搜索操作，例如「字幕」「词库」")
        self.query.setClearButtonEnabled(True)
        self.results = QListWidget()
        self.results.setAccessibleName("可用操作")
        self.results.setIconSize(QSize(19, 19))
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.results.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.results.setAlternatingRowColors(False)
        self.results.setMouseTracking(True)
        self.results.setMinimumHeight(65)
        self.hint = QLabel()
        self.hint.setObjectName("muted")
        self.hint.setWordWrap(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 13)
        layout.setSpacing(9)
        layout.addWidget(self.query)
        layout.addWidget(self.results, 1)
        layout.addWidget(self.hint)
        palette = colors(owner.dark_theme)
        self.ink = palette["foreground"]
        active = ("#315778" if owner.dark_theme else "#a8daff") if owner.glass_enabled else palette["selection"]
        hover = ("#274461" if owner.dark_theme else "#d1ecff") if owner.glass_enabled else palette["hover"]
        self.results.setStyleSheet(f"""
            QListWidget {{ background: transparent; border: none; outline: none; }}
            QListWidget::item {{ border-radius: 9px; padding: 8px 12px; margin: 2px 0; }}
            QListWidget::item:hover {{ background: {hover}; }}
            QListWidget::item:selected {{ background: {active}; color: {self.ink}; }}
        """)
        # Keep the same native items for this palette's lifetime. On Windows,
        # clearing and destroying them inside QLineEdit.textChanged could crash
        # in QListWidget.clear while typing or immediately reopening the menu.
        self._items = []
        for index, command in enumerate(self.commands):
            item = QListWidgetItem(icon(command.symbol, self.ink, 19), command.label)
            item.setData(Qt.UserRole, index)
            self._items.append(item)
        self.query.textChanged.connect(self.filter_items)
        self.query.installEventFilter(self)
        self.query.returnPressed.connect(self.choose)
        self.results.itemActivated.connect(self.choose)
        self.results.itemClicked.connect(self.choose)
        self.filter_items()
        space = dialog_screen(self).availableGeometry()
        self.resize(min(470, space.width()-32), min(462, space.height()-72))
        self.query.setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        if QApplication.platformName() == "windows":
            set_titlebar_dark(self, self.parentWidget().dark_theme)
            if self.parentWidget().running:
                exclude_from_capture(self)

    def filter_items(self, *_):
        terms = self.query.text().casefold().split()
        while self.results.count():
            self.results.takeItem(self.results.count() - 1)
        for item, cmd in zip(self._items, self.commands):
            if cmd.matches(terms):
                self.results.addItem(item)
        self.results.setCurrentRow(0)
        self.hint.setText("↑ ↓ 选择    Enter 执行    Esc 关闭" if self.results.count()
                          else "没有匹配项，请试试「设置」或「翻译」。")

    def eventFilter(self, obj, event):
        if obj is self.query and event.type() == QEvent.KeyPress:
            if event.key() in (Qt.Key_Up, Qt.Key_Down):
                count = self.results.count()
                step = 1 if event.key() == Qt.Key_Down else -1
                if count:
                    self.results.setCurrentRow((self.results.currentRow()+step) % count)
                return True
        return super().eventFilter(obj, event)

    def choose(self, *_):
        item = self.results.currentItem()
        if item is not None and self.action is None:
            self.action = self.commands[item.data(Qt.UserRole)].invoke
            self.accept()

