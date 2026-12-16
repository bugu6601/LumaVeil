"""A session-only animated wallpaper. File selection never changes screen capture."""
from PySide6.QtWidgets import (QFileDialog, QHBoxLayout, QLabel, QPushButton, QWidget)

from .wallpaper import Wallpaper


class WallpaperPicker(QWidget):
    def __init__(self, root):
        super().__init__()
        self.source = Wallpaper(root)
        self.source.failed.connect(self._error)
        self.label = QLabel("动态背景")
        self.label.setMinimumWidth(0)
        self.pick = QPushButton("选择 GIF…")
        self.pick.setToolTip("使用本地 GIF 作为本次运行的玻璃背景。动画会增加少量绘制开销。")
        self.pick.clicked.connect(self._choose)
        self.reset = QPushButton("还原")
        self.reset.setAccessibleName("还原默认玻璃背景")
        self.reset.clicked.connect(self.clear)
        self.reset.hide()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.label, 1)
        layout.addWidget(self.pick)
        layout.addWidget(self.reset)
        self.hide()

    def sync(self, enabled):
        self.setVisible(enabled)
        self.source.sync()

    def clear(self):
        self.source.clear()
        self.pick.setText("选择 GIF…")
        self.reset.hide()

    def _choose(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择动态背景", "", "本地 GIF 动图 (*.gif)")
        if not path:
            return
        try:
            self.source.load(path)
        except ValueError as exc:
            self._error(str(exc))
            return
        self.pick.setText("更换 GIF…")
        self.reset.show()

    def _error(self, message):
        from PySide6.QtWidgets import QMessageBox
        if not self.source.path:
            self.reset.hide()
            self.pick.setText("选择 GIF…")
        QMessageBox.warning(self, "无法显示动态背景", message)
