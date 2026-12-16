"""Named, screen-relative translation settings. Preview uses geometry only."""
from dataclasses import asdict, dataclass
import json
from unicodedata import normalize

from PySide6.QtCore import QRectF, QSettings, QSignalBlocker, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (QApplication, QComboBox, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QScrollArea, QVBoxLayout, QWidget)

from .displays import RegionPreset, dialog_screen, fit_window
from .glass_controls import GlassCombo, GlassDialog
from .languages import DEFAULT_PAIR, LANGUAGES, validate_pair
from .native import exclude_from_capture, set_titlebar_dark
from .pack_ui import pair_enabled
from .types import CaptureRegion
from .windows import RegionMap


_KEY = "ui/scenes"
_BUILTINS = {
    "整屏阅读": None,
    "底部字幕": RegionPreset(0, 7, 10, 3, 10, 10, True),
    "右侧栏": RegionPreset(2, 0, 1, 1, 3, 1, True),
}


def _name_key(name):
    return normalize("NFKC", name.strip()).casefold()


@dataclass(frozen=True)
class Scene:
    name: str
    source: str
    target: str
    preset: RegionPreset | None
    placement: str
    match_font: bool
    font_size: int
    interval_ms: int

    def __post_init__(self):
        validate_pair(self.source, self.target)
        if (not isinstance(self.name, str) or not self.name.strip() or len(self.name) > 32
                or not self.name.isprintable() or self.placement not in ("replace", "beside")
                or type(self.match_font) is not bool or type(self.font_size) is not int
                or type(self.interval_ms) is not int):
            raise ValueError("场景设置无效")

    def resolve(self, display):
        if self.preset is None:
            return CaptureRegion(*display.physical)
        return self.preset.resolve(display)


def _load(raw):
    if not raw:
        return []
    data = json.loads(raw)
    if (type(data["version"]) is not int or data["version"] != 1
            or not isinstance(data["scenes"], list)):
        raise ValueError("无法读取此版本的场景")
    names = {_name_key(name) for name in _BUILTINS}
    result = []
    for row in data["scenes"]:
        # An absent or corrupt crop must never become a full-screen scene.
        if row["preset"] is not None:
            row["preset"] = RegionPreset(**row["preset"])
        scene = Scene(**row)
        key = _name_key(scene.name)
        if key in names:
            raise ValueError("场景重名")
        names.add(key)
        result.append(scene)
    return result


def _settings(w, name, preset):
    return Scene(name, *w.language_pair, preset, w.placement_combo.currentData(),
                 w.match_font_switch.isChecked(), w.font_slider.value(),
                 w.interval_combo.currentData())


def _relative_region(w, display):
    region = w.region
    if not display.contains(region):
        raise ValueError("请先在主界面选择有效的识别范围。")
    if w._full_screen and region == CaptureRegion(*display.physical):
        return None
    if w._preset and w._preset.adaptive and w._preset.resolve(display) == region:
        return w._preset
    left, top, width, height = display.physical
    return RegionPreset(region.left - left, region.top - top, region.width,
                        region.height, width, height, True)


def _unsupported(w, scene):
    pair = scene.source, scene.target
    if (not pair_enabled(pair, w.missing_resources) or w.source_combo.findData(pair[0]) < 0
            or w.target_combo.findData(pair[1]) < 0):
        return "此方向缺少语言资源，请先在「词库管理」中恢复。"
    if w._mode() == "gpu" and w._inventory_ready and (
            not w.inventory.ocr or not any(pair == DEFAULT_PAIR or d.kind == "cuda"
                                          for d in w.inventory.translate)):
        return "仅 GPU 模式不支持此方向，请先调整硬件分工。"
    if (scene.interval_ms not in (w.interval_combo.itemData(i) for i in range(w.interval_combo.count()))
            or not w.font_slider.minimum() <= scene.font_size <= w.font_slider.maximum()):
        return "当前版本不支持此场景的字号或检测间隔。"
    return ""


def _activate(w, scene, display, region):
    """Apply all validated controls before starting a single replacement session."""
    w._cancel_display_wait()
    w._display = display
    w.region, w._preset = region, scene.preset
    w._full_screen = scene.preset is None
    if w._full_screen:
        w.settings.remove(display.region_key)
    else:
        w.settings.setValue(display.region_key, json.dumps(asdict(scene.preset)))
    w.update_region_label()
    w.anchors.clear()
    w.last_texts = ()
    w._recent_texts.clear()
    w.overlay.region = w.logical_region()
    w.overlay.set_lines([])
    w.overlay.set_frame(QImage())
    w.preview.image = QImage()
    w.preview.update()
    w.pip.lines = []
    w.pip.image = QImage()
    w.pip.update()
    w._live_status = ""
    w.count_metric.setText("0")
    if w.language_pair != (scene.source, scene.target):
        w._set_languages(scene.source, scene.target, restart=False)
    w.placement_combo.setCurrentIndex(w.placement_combo.findData(scene.placement))
    w.match_font_switch.setChecked(scene.match_font)
    w.font_slider.setValue(scene.font_size)
    w.interval_combo.setCurrentIndex(w.interval_combo.findData(scene.interval_ms))
    if w.running:
        w._start_session()
    else:
        w.notice.setText("已应用场景，点击「开始翻译」即可使用。")


def _label(text="", style=""):
    label = QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    label.setObjectName(style)
    label.setText(text)
    return label


def _button(title, action, style=""):
    button = QPushButton(title)
    button.setObjectName(style)
    button.setAutoDefault(False)
    button.clicked.connect(action)
    return button


class SceneDialog(GlassDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.setObjectName("sceneDialog")
        self.setWindowTitle("场景预设")
        self.owner = owner
        self.display = owner._read_display()
        self.builtins = [_settings(owner, name, region) for name, region in _BUILTINS.items()]
        self._raw = owner.settings.value(_KEY, "", type=str)
        try:
            self.personal = _load(self._raw)
        except (KeyError, TypeError, ValueError, RecursionError):
            self._raw = None
            self.personal = []

        area = dialog_screen(self).availableGeometry()
        outer = QVBoxLayout(self)
        margin = 14 if area.width() < 500 else 22
        outer.setContentsMargins(margin, 16, margin, 16)
        outer.setSpacing(10)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        self.scroll.setWidget(content)
        content.setAutoFillBackground(False)
        self.scroll.viewport().setAutoFillBackground(False)
        outer.addWidget(self.scroll, 1)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 8, 4)
        layout.setSpacing(10)
        choices = QHBoxLayout()
        self.scene_combo = GlassCombo()
        self.scene_combo.setAccessibleName("选择场景预览")
        self.scene_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.scene_combo.setMinimumContentsLength(4)
        self.scene_combo.currentIndexChanged.connect(self._preview)
        choices.addWidget(self.scene_combo, 1)
        self.delete_button = _button("删除", lambda: self._confirm(True), "quiet")
        choices.addWidget(self.delete_button)
        layout.addLayout(choices)
        self.confirm_row = QWidget()
        confirm = QHBoxLayout(self.confirm_row)
        confirm.setContentsMargins(0, 0, 0, 0)
        confirm.addWidget(_label("删除这个场景？"), 1)
        self.keep_button = _button("保留", lambda: self._confirm(False))
        self.confirm_button = _button("确认删除", self._delete)
        confirm.addWidget(self.keep_button)
        confirm.addWidget(self.confirm_button)
        layout.addWidget(self.confirm_row)
        self.map = RegionMap(*(self.display.physical[2:] if self.display else (1, 1)))
        self.map.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.map.unsetCursor()
        self.map.setToolTip("")
        self.map.setMinimumHeight(110)
        layout.addWidget(self.map, 1)
        self.range_label = _label(style="muted")
        self.summary = _label()
        for label in (self.range_label, self.summary):
            label.setAlignment(Qt.AlignCenter)
            layout.addWidget(label)
        layout.addSpacing(6)
        layout.addWidget(_label("保存主界面当前设置", "section"))
        layout.addWidget(_label("保存语言、识别范围、译文位置、字号与间隔。换屏后按比例适配。", "muted"))
        save = QHBoxLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setAccessibleName("新场景名称")
        self.name_edit.setPlaceholderText("场景名称")
        self.name_edit.setMaxLength(32)
        self.name_edit.returnPressed.connect(self._save)
        self.save_button = _button("保存当前", self._save)
        save.addWidget(self.name_edit, 1)
        save.addWidget(self.save_button)
        layout.addLayout(save)
        self.message = _label(style="muted")
        outer.addWidget(self.message)
        actions = QHBoxLayout()
        actions.addStretch()
        self.cancel_button = _button("取消", self.reject, "quiet")
        self.apply_button = _button("应用场景", self.accept, "primary")
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.apply_button)
        outer.addLayout(actions)
        self._reload(0)
        self.resize(min(480, area.width() - 24), min(540, area.height() - 56))
        self.scene_combo.setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        if QApplication.platformName() == "windows":
            set_titlebar_dark(self, self.owner.dark_theme)
            exclude_from_capture(self)
        fit_window(self, [dialog_screen(self)])

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape and self.confirm_row.isVisible():
            self._confirm(False)
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            focused = self.focusWidget()
            if isinstance(focused, QPushButton):
                focused.click()
                return
        super().keyPressEvent(event)

    def _reload(self, index):
        self.scenes = self.builtins + self.personal
        with QSignalBlocker(self.scene_combo):
            self.scene_combo.clear()
            self.scene_combo.addItems([scene.name for scene in self.scenes])
            self.scene_combo.setCurrentIndex(index)
        self._preview()

    def _screen_error(self):
        w = self.owner
        if (not self.display or self.display != w._display or w._read_display() != self.display
                or w._selected_id != self.display.screen_id or w._resume_after_display):
            return "显示器已变动或暂不可用，请确认显示器后重新打开场景预设。"
        if w._closing or w.selector or w.region_editor or w.managing_packs:
            return "请先完成当前操作，再使用场景预设。"
        return ""

    def _preview(self):
        self.scene = self.scenes[self.scene_combo.currentIndex()]
        scene = self.scene
        self.scene_combo.setToolTip(scene.name)
        self.region = scene.resolve(self.display) if self.display else None
        self.map.setVisible(self.region is not None)
        self.range_label.clear()
        if self.region:
            r = self.region
            left, top, width, height = self.display.physical
            x, y = r.left - left, r.top - top
            self.map.selection = QRectF(x, y, r.width, r.height)
            self.map.update()
            self.range_label.setText(f"{self.owner.screen_combo.currentText()} · {width} × {height} px\n"
                                     f"距左 {x} · 距顶 {y} · 范围 {r.width} × {r.height} px")
        position = "原位覆盖" if scene.placement == "replace" else "紧贴原文"
        font = "匹配原字号" if scene.match_font else f"{scene.font_size} pt"
        interval = f"{scene.interval_ms} ms" if scene.interval_ms else "自动"
        self.summary.setText(f"{LANGUAGES[scene.source]} → {LANGUAGES[scene.target]}\n"
                             f"{position} · {font} · 间隔 {interval}")
        self._confirm(False)
        self.scroll.verticalScrollBar().setValue(0)

    def _apply_error(self):
        error = self._screen_error() or _unsupported(self.owner, self.scene)
        if not error and not self.display.contains(self.region):
            return "此范围不适用于当前显示器。"
        return error

    def _confirm(self, confirming):
        self.confirm_row.setVisible(confirming)
        self.scene_combo.setEnabled(not confirming)
        self.delete_button.setVisible(self.scene in self.personal)
        self.delete_button.setEnabled(not confirming and self.scene in self.personal)
        self.save_button.setEnabled(not confirming and self._raw is not None)
        self.name_edit.setEnabled(self.save_button.isEnabled())
        error = self._apply_error()
        self.apply_button.setEnabled(not confirming and not error)
        self.message.setText(error or ("自定义场景读取失败，已保留原数据。" if self._raw is None
                                       else "点击「应用场景」后才会切换。"))
        if confirming:
            self.keep_button.setFocus()

    def _write(self, personal):
        settings = self.owner.settings
        if self._raw is None or settings.value(_KEY, "", type=str) != self._raw:
            self.message.setText("场景记录已改变，请重新打开后再试。")
            return False
        raw = json.dumps({"version": 1, "scenes": [asdict(s) for s in personal]},
                         ensure_ascii=False, separators=(",", ":"))
        settings.setValue(_KEY, raw)
        settings.sync()
        if settings.status() != QSettings.NoError:
            self.message.setText("无法写入场景，请检查设置目录是否可写。")
            return False
        self._raw, self.personal = raw, personal
        return True

    def _save(self):
        if not self.save_button.isEnabled():
            return
        name = self.name_edit.text().strip()
        if not name or not name.isprintable():
            self.message.setText("请输入有效的场景名称。")
            return
        if any(_name_key(name) == _name_key(s.name) for s in self.scenes):
            self.message.setText("已经有同名场景，请换个名称。")
            return
        if error := self._screen_error():
            self.message.setText(error)
            return
        try:
            scene = _settings(self.owner, name, _relative_region(self.owner, self.display))
        except ValueError as exc:
            self.message.setText(str(exc))
            return
        if self._write([*self.personal, scene]):
            self.name_edit.clear()
            self._reload(len(self.scenes))
            self.scene_combo.setFocus()
            self.message.setText("已保存主界面当前设置，翻译状态保持不变。")

    def _delete(self):
        if self.confirm_row.isHidden() or self.scene not in self.personal:
            return
        if self._write([s for s in self.personal if s != self.scene]):
            self._reload(0)
            self.scene_combo.setFocus()
            self.message.setText("已删除场景，主界面设置保持不变。")

    def accept(self):
        if not self.apply_button.isEnabled():
            return
        self.apply_button.setEnabled(False)
        if error := self._apply_error():
            self.message.setText(error)
            return
        _activate(self.owner, self.scene, self.display, self.region)
        super().accept()
