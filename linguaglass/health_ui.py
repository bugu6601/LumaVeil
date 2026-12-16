"""Modal device check shared by startup and the Settings page."""
from html import escape

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QTextCursor, QTextOption
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                               QProgressBar, QPushButton, QSizePolicy, QTextBrowser, QVBoxLayout)

from .glass_controls import GlassDialog
from .appearance import colors
from .displays import dialog_screen, fit_window
from .native import exclude_from_capture, set_titlebar_dark


_STATUS = {"error": "失败", "warning": "提醒", "ok": "通过"}


class HealthDialog(GlassDialog):
    retry_requested = Signal()

    def __init__(self, parent=None, *, startup=True):
        super().__init__(parent)
        self.startup = startup
        self._passed = False
        self.setModal(True)
        self.setWindowTitle("译幕 · 设备自检")
        self.setObjectName("healthDialog")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 22, 24, 20)
        outer.setSpacing(15)
        heading = QHBoxLayout()
        self.title = QLabel()
        self.title.setObjectName("pageTitle")
        heading.addWidget(self.title)
        heading.addStretch()
        self.summary = QLabel()
        self.summary.setObjectName("muted")
        heading.addWidget(self.summary)
        outer.addLayout(heading)
        self.stage = QLabel()
        self.stage.setTextFormat(Qt.PlainText)
        self.stage.setObjectName("muted")
        self.stage.setWordWrap(True)
        self.stage.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        outer.addWidget(self.stage)
        self.progress = QProgressBar()
        self.progress.setAccessibleName("设备自检进度")
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        outer.addWidget(self.progress)
        self.line = QFrame()
        self.line.setObjectName("divider")
        self.line.setFixedHeight(1)
        outer.addWidget(self.line)
        self.details = QTextBrowser()
        self.details.setObjectName("healthDetails")
        self.details.setAccessibleName("设备自检明细")
        self.details.setOpenLinks(False)
        self.details.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.details.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.details.document().setDocumentMargin(0)
        outer.addWidget(self.details, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.copy_button = QPushButton("复制报告")
        self.copy_button.setObjectName("quiet")
        self.copy_button.clicked.connect(self._copy)
        self._reset_copy = QTimer(self)
        self._reset_copy.setSingleShot(True)
        self._reset_copy.timeout.connect(lambda: self.copy_button.setText("复制报告"))
        actions.addWidget(self.copy_button)
        actions.addStretch()
        self.cancel_button = QPushButton()
        self.cancel_button.clicked.connect(self.reject)
        self.retry_button = QPushButton("重试")
        self.retry_button.setObjectName("primary")
        self.retry_button.clicked.connect(self._retry)
        self.continue_button = QPushButton("继续" if startup else "关闭")
        self.continue_button.setObjectName("primary")
        self.continue_button.clicked.connect(self.accept)
        for widget in (self.cancel_button, self.retry_button, self.continue_button):
            actions.addWidget(widget)
        for widget in (self.copy_button, self.cancel_button, self.retry_button, self.continue_button):
            widget.setAutoDefault(False)
        outer.addLayout(actions)
        self.resize(min(512, dialog_screen(self).availableGeometry().width() - 24), 188)
        self.set_progress("准备检查这台电脑…", 0)

    def set_progress(self, text: str, percent: int):
        value = min(100, max(0, int(percent)))
        self._passed = False
        self.title.setText("正在检查设备")
        self.summary.setText(f"{value}%")
        self.stage.setText(text)
        self.progress.setValue(value)
        self.cancel_button.setText("取消")
        self.cancel_button.show()
        self.retry_button.hide()
        self.continue_button.hide()
        if not self.details.isHidden():
            self.copy_button.hide()
            self.line.hide()
            self.details.hide()
            self.details.clear()
            self.progress.show()
            self._fit(188)

    def show_report(self, report: dict):
        checks = report.get("checks") or []
        errors = sum(c.get("status") not in ("ok", "warning") for c in checks)
        warnings = sum(c.get("status") == "warning" for c in checks)
        self._passed = report.get("passed") is True and bool(checks) and not errors
        if not self._passed and not errors:
            checks = [*checks, {"name": "自检报告", "status": "error",
                                "message": "未能确认检查结果。请重试，或重新解压完整的搬运包。"}]
            errors = 1
        if not self._passed:
            self.title.setText("设备自检未通过")
            self.stage.setText("请按下方提示处理问题，然后重试。")
        elif warnings:
            self.title.setText("设备自检通过")
            self.stage.setText("译幕可以运行，请留意以下提醒。")
        else:
            self.title.setText("设备自检通过")
            self.stage.setText("这台电脑已通过全部检查。")
        self.summary.setText(" · ".join(
            f"{n} 项{label}" for n, label in ((errors, "失败"), (warnings, "提醒")) if n)
            or f"{len(checks)} 项通过")
        self.details.setHtml(self._render(checks))
        self.details.moveCursor(QTextCursor.Start)
        self.progress.hide()
        self.line.show()
        self.details.show()
        self._reset_copy.stop()
        self.copy_button.setText("复制报告")
        self.copy_button.show()
        self.retry_button.setVisible(not self._passed)
        self.continue_button.setVisible(self._passed)
        self.cancel_button.setVisible(self.startup or not self._passed)
        self.cancel_button.setText("退出" if self.startup else "关闭")
        self._fit(min(536, 204 + 54 * len(checks)))

    def _render(self, checks):
        theme = colors(self.palette().window().color().lightness() < 128)
        parts = []
        for status, label in _STATUS.items():
            for item in checks:
                key = item.get("status")
                if (key if key in _STATUS else "error") != status:
                    continue
                name = escape(str(item.get("name", "设备自检")))
                message = escape(str(item.get("message", ""))).replace("\n", "<br>")
                parts.append(
                    f'<p style="margin:0 8px 4px 0"><span style="color:{theme["health_" + status]}">'
                    f'{label}</span>&nbsp;&nbsp;&nbsp;<b>{name}</b></p>'
                    f'<p style="margin:0 8px 16px 0;color:{theme["muted"]}">{message}</p>')
        return "".join(parts)

    def _fit(self, height):
        screen = dialog_screen(self)
        center = self.frameGeometry().center()
        self.layout().activate()
        self.resize(self.width(), min(height, screen.availableGeometry().height() - 56))
        if self.isVisible():
            frame = self.frameGeometry()
            frame.moveCenter(center)
            self.move(frame.topLeft())
            fit_window(self, [screen])

    def _copy(self):
        text = "\n".join(("译幕 · " + self.title.text(), self.summary.text(), self.details.toPlainText()))
        QApplication.clipboard().setText(text)
        self.copy_button.setText("已复制")
        self._reset_copy.start(1800)

    def _retry(self):
        self.set_progress("正在重新检查…", 0)
        self.retry_requested.emit()

    def accept(self):
        if self._passed:
            super().accept()

    def showEvent(self, event):
        super().showEvent(event)
        if QApplication.platformName() == "windows":
            set_titlebar_dark(self, self.palette().window().color().lightness() < 128)
            if getattr(self.parent(), "running", False):
                exclude_from_capture(self)
