"""Configure independent CPU translation groups without changing live settings."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QComboBox, QGridLayout, QHBoxLayout,
                               QLabel, QPushButton, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

from .glass_controls import GlassCombo, GlassDialog
from .option_wheel import pass_wheel_to_page
from .displays import dialog_screen, fit_window
from .native import exclude_from_capture, set_titlebar_dark


def _hint(message):
    label = QLabel(message)
    label.setObjectName("muted")
    label.setWordWrap(True)
    return label


class GroupEditor(GlassDialog):
    def __init__(self, parent, mode, groups, capacity, suggested):
        super().__init__(parent)
        self.setObjectName("groupEditor")
        self.setWindowTitle("并行分组")
        self.capacity = max(1, min(capacity, 64))
        area = dialog_screen(self).availableGeometry()
        compact = area.height() < 440
        outer = QVBoxLayout(self)
        margins = (14, 9, 14, 9) if compact else (20, 18, 20, 20)
        outer.setContentsMargins(*margins)
        outer.setSpacing(7 if compact else 14)
        row = QHBoxLayout()
        row.setSpacing(8)
        title = QLabel("分组方式")
        title.setObjectName("section")
        row.addWidget(title)
        row.addStretch()
        self.mode_combo = GlassCombo()
        self.mode_combo.setAccessibleName("分组方式")
        self.mode_combo.addItem("自动择优", "auto")
        self.mode_combo.addItem("单组", "single")
        self.mode_combo.addItem("手动多组", "manual")
        self.mode_combo.setMinimumWidth(147)
        self.mode_combo.view().setMinimumWidth(208)
        self.mode_combo.model().item(2).setEnabled(self.capacity > 1)
        row.addWidget(self.mode_combo)
        self.count_combo = GlassCombo()
        self.count_combo.setAccessibleName("并行组数")
        for count in range(2, min(4, self.capacity) + 1):
            self.count_combo.addItem(f"{count} 组", count)
        self._count = self.count_combo.currentData() or 1
        row.addWidget(self.count_combo)
        outer.addLayout(row)
        self.explanation = _hint("")
        outer.addWidget(self.explanation)

        self.manual = QWidget()
        allocation = QVBoxLayout(self.manual)
        allocation.setContentsMargins(0, 0, 0, 0)
        allocation.setSpacing(5 if compact else 10)
        self.grid = QGridLayout()
        self.grid.setSpacing(4 if compact else 8)
        allocation.addLayout(self.grid)
        self.fields = []
        self.labels = []
        for i in range(min(4, self.capacity)):
            name = f"第 {i + 1} 组"
            label = QLabel(name)
            label.setAlignment(Qt.AlignCenter)
            field = QSpinBox()
            pass_wheel_to_page(field)
            field.setAccessibleName(name + " CPU 翻译线程")
            field.setToolTip("输入线程数，或用上下方向键调整。")
            field.setRange(1, self.capacity)
            field.setSuffix(" 线程")
            field.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
            field.setButtonSymbols(QSpinBox.NoButtons)
            field.setAlignment(Qt.AlignCenter)
            field.valueChanged.connect(self._refresh_total)
            self.grid.addWidget(label, 0, i)
            self.grid.addWidget(field, 1, i)
            self.fields.append(field)
            self.labels.append(label)
        summary = QHBoxLayout()
        self.total = QLabel()
        summary.addWidget(self.total)
        summary.addStretch()
        self.balance_button = QPushButton("均分")
        self.balance_button.setToolTip("将当前线程总数均分到各组。超出上限时按可用线程数均分。")
        self.balance_button.setAutoDefault(False)
        self.balance_button.clicked.connect(self._distribute)
        summary.addWidget(self.balance_button)
        allocation.addLayout(summary)
        outer.addWidget(self.manual)

        outer.addWidget(_hint("CPU 按组数并发识别，每组线程数只影响翻译。\n"
                              "物理核心由系统调度，线程越多不一定越快。"))
        self.device_note = _hint("")
        outer.addWidget(self.device_note)
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = QPushButton("取消")
        cancel.setAutoDefault(False)
        cancel.clicked.connect(self.reject)
        self.save_button = QPushButton("保存")
        self.save_button.setDefault(True)
        self.save_button.setObjectName("primary")
        self.save_button.clicked.connect(self.accept)
        actions.addWidget(cancel)
        actions.addWidget(self.save_button)
        outer.addLayout(actions)

        if (2 <= len(groups) <= len(self.fields)
                and all(type(n) is int and n >= 1 for n in groups) and sum(groups) <= self.capacity):
            self.count_combo.setCurrentIndex(self.count_combo.findData(len(groups)))
            for field, value in zip(self.fields, groups):
                field.setValue(value)
        elif self.capacity > 1:
            self._split(suggested)
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(mode)))
        self.mode_combo.currentIndexChanged.connect(self._show_mode)
        self.count_combo.currentIndexChanged.connect(self._distribute)
        self.resize(min(446, area.width() - 20), 300)
        self._show_mode()

    def values(self):
        mode = self.mode_combo.currentData()
        return mode, self._sizes() if mode == "manual" else ()

    def _sizes(self):
        return tuple(field.value() for field in self.fields[:self._count])

    def _split(self, total):
        count = self.count_combo.currentData()
        base, extra = divmod(max(count, min(total, self.capacity)), count)
        for i, field in enumerate(self.fields[:count]):
            field.setValue(base + int(i < extra))

    def _distribute(self):
        self._split(sum(self._sizes()))
        self._show_mode()

    def _show_mode(self):
        mode = self.mode_combo.currentData()
        manual = mode == "manual"
        if manual and self.capacity < 2:
            self.mode_combo.setCurrentIndex(0)
            return
        # In manual mode the long, hidden "auto" item must not compete with
        # the newly visible group count for the width of the dialog.
        self.mode_combo.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon if manual else QComboBox.AdjustToContents)
        self.mode_combo.setMinimumWidth(130 if manual else 147)
        self.manual.setVisible(manual)
        self.count_combo.setVisible(manual)
        self._count = self.count_combo.currentData() or 1
        for i, field in enumerate(self.fields):
            visible = i < self._count
            field.setVisible(visible)
            self.labels[i].setVisible(visible)
            self.grid.setColumnStretch(i, int(visible))
        description = {
            "single": "所有文字交给同一组处理，适合字幕等短文本。",
            "manual": "按完整行分组，单句只用一组。请分配各组 CPU 翻译线程。",
            "auto": "根据本机测速选择分组方式。按完整文字行分组，单句只用一组。",
        }
        self.explanation.setText(description[mode] if self.capacity > 1 else
                                 "仅有 1 个可用逻辑线程，无法启用多组。")
        device = "手动多组时，自动翻译设备使用 CPU。指定显卡仍按批处理。\n" if manual else "GPU 按批处理。"
        self.device_note.setText(device + "多语言模型占用内存较多，内存不足时会减少并发。")
        self._refresh_total()
        self.layout().activate()
        height = self.layout().totalHeightForWidth(self.width())
        self.setMinimumHeight(height)
        self.resize(self.width(), height)
        if self.isVisible():
            fit_window(self, [dialog_screen(self)])

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setMinimumHeight(self.layout().totalHeightForWidth(event.size().width()))

    def _refresh_total(self):
        total = sum(self._sizes())
        valid = total <= self.capacity
        self.total.setText(f"合计 {total} / {self.capacity} 个可用逻辑线程" if valid else
                           f"合计 {total} / {self.capacity} 线程，请减少 {total - self.capacity} 个")
        self.save_button.setEnabled(valid or self.mode_combo.currentData() != "manual")

    def accept(self):
        if self.save_button.isEnabled():
            super().accept()

    def showEvent(self, event):
        super().showEvent(event)
        if QApplication.platformName() == "windows":
            set_titlebar_dark(self, getattr(self.parent(), "dark_theme", False))
            exclude_from_capture(self)
