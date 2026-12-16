"""Offline language resources. File work never runs in the capture loop."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt, QSignalBlocker, QThread, Signal
from PySide6.QtWidgets import (QFileDialog, QFrame, QHBoxLayout, QLabel,
                               QMessageBox, QProgressBar, QPushButton, QScrollArea,
                               QSizePolicy, QVBoxLayout, QWidget)

from .glass_controls import GlassDialog
from .languages import DEFAULT_PAIR, LANGUAGES
from .packs import (BUILTIN_PACKS, DICTIONARIES, LEXICON_PACKS, MODEL_PACKS, PACKS,
                    SLIM_REMOVALS, missing_packs, pack_sizes, remove_packs, restore_packs)

_SOURCE_PACK = {"ko": "ko", "ru": "eslav", "uk": "eslav"}
_DESCRIPTION = {
    "daily": "英译中 · 690 条网页、软件名称和常用表达。移除后浏览器名称等专有译法也会停用。",
    "game": "英译中 · 16 条游戏名和角色名。",
    "multi": "除英语译简体中文外，所有翻译方向共用此模型。无法单独移除其中一种语言。",
    "ko": "用于读取韩语原文。删除后仍可把其他语言翻译成韩语。",
    "eslav": "用于读取俄语和乌克兰语原文。删除后仍可翻译成这两种语言。",
}


def pair_enabled(pair, missing):
    source, target = pair
    return (pair == DEFAULT_PAIR or
            ("multi" not in missing and source in LANGUAGES and target in LANGUAGES
             and source != target and _SOURCE_PACK.get(source) not in missing))


def update_language_pickers(window, pair):
    """The full multilingual model is shared. OCR packs only constrain the source."""
    missing = window.missing_resources
    if not pair_enabled(pair, missing):
        pair = DEFAULT_PAIR
    for i, combo in enumerate((window.source_combo, window.target_combo)):
        with QSignalBlocker(combo):
            combo.clear()
            for code, label in LANGUAGES.items():
                if "multi" in missing and code != DEFAULT_PAIR[i]:
                    continue
                if i == 0 and _SOURCE_PACK.get(code) in missing:
                    continue
                combo.addItem(label, code)
            combo.setCurrentIndex(combo.findData(pair[i]))
            combo.setEnabled(combo.count() > 1)
            combo.setToolTip("在「词库管理 → 语言资源」中恢复更多语言。"
                             if missing.intersection(MODEL_PACKS) else "")
    update_swap(window, pair)
    return pair


def update_swap(window, pair):
    enabled = pair_enabled(pair[::-1], window.missing_resources)
    window.swap_button.setEnabled(enabled)
    window.swap_button.setToolTip("互换原文和译文语言" if enabled else "请先在词库管理中恢复所需的语言资源。")


def _size(value):
    if value < 1000:
        return f"{value} B"
    if value < 1_000_000:
        return f"{value / 1000:,.0f} KB"
    return f"{value / 1_000_000:,.1f} MB"


def _bundle():
    value = os.getenv("YIMU_BUNDLE", "")
    path = Path(value)
    return path if value and path.is_absolute() and path.suffix.lower() == ".exe" and path.is_file() else None


def _label(text, style=""):
    label = QLabel(text)
    label.setObjectName(style)
    label.setWordWrap(True)
    label.setTextFormat(Qt.PlainText)
    label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    return label


class _PackTask(QThread):
    progress = Signal(int)

    def __init__(self, root, keys, source):
        super().__init__()
        self.root, self.keys, self.source = root, keys, source
        self.error = ""

    def run(self):
        try:
            if self.source is None:
                remove_packs(self.root, self.keys, progress=self.progress.emit)
            else:
                restore_packs(self.root, self.keys, self.source, progress=self.progress.emit)
        except Exception as exc:
            self.error = str(exc) or "请检查可用空间、文件占用和程序目录权限。"


class _Progress(GlassDialog):
    def reject(self):
        # Replacing several resources must finish or roll back as one operation.
        pass


class LanguageResources(QScrollArea):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.root = owner.pack_root
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.content = QWidget()
        self.content.setObjectName("packContent")
        self.setWidget(self.content)
        layout = QVBoxLayout(self.content)
        layout.setContentsMargins(32, 23, 32, 24)
        layout.setSpacing(14)
        self.top = QHBoxLayout()
        self.summary = _label("", "section")
        self.top.addWidget(self.summary, 1)
        self.lite = QPushButton("仅保留英译中")
        self.lite.clicked.connect(lambda: self.request(SLIM_REMOVALS - owner.missing_resources, False))
        self.restore_all = QPushButton("恢复全部")
        self.restore_all.clicked.connect(lambda: self.request(set(owner.missing_resources), True))
        self.shortcuts = QHBoxLayout()
        self.shortcuts.addWidget(self.restore_all)
        self.shortcuts.addWidget(self.lite)
        self.top.addLayout(self.shortcuts)
        layout.addLayout(self.top)
        self.details = _label("精简后保留英译中模型、基础识别和已安装的英中、日常与游戏词库。", "muted")
        layout.addWidget(self.details)
        self.note = _label("", "muted")
        layout.addWidget(self.note)
        self.actions, self.sizes, self.states = {}, {}, {}
        self.rows, self.controls, self.counts = {}, {}, {}
        layout.addWidget(_label("翻译与识别模型", "section"))
        self._add_rows(layout, MODEL_PACKS)
        layout.addSpacing(10)
        dictionaries = QHBoxLayout()
        self.dict_size = _label("预装词库", "section")
        dictionaries.addWidget(self.dict_size, 1)
        self.erase_dictionaries = QPushButton("删除全部预装词库")
        self.erase_dictionaries.clicked.connect(
            lambda: self.request(DICTIONARIES - owner.missing_resources, False))
        dictionaries.addWidget(self.erase_dictionaries)
        self.dict_controls = dictionaries
        layout.addLayout(dictionaries)
        layout.addWidget(_label("删除会直接移除所选文件，不留本地恢复副本。个人词条和翻译模型会保留。", "muted"))
        self._add_rows(layout, BUILTIN_PACKS)
        layout.addSpacing(10)
        self.lexicons = _label("扩展词库", "section")
        layout.addWidget(self.lexicons)
        layout.addWidget(_label(
            "每个方向都需要原文和译文两份词库。比如日译中需要日语和简体中文。"
            "删除后该方向仍可使用翻译模型。", "muted"))
        self._add_rows(layout, LEXICON_PACKS)
        layout.addStretch()
        self._initialized = False
        self._compact = None

    def _add_rows(self, layout, group):
        for key, name in group.items():
            line = QFrame()
            line.setObjectName("divider")
            line.setFixedHeight(1)
            layout.addWidget(line)
            row = QHBoxLayout()
            self.rows[key] = row
            col = QVBoxLayout()
            col.setSpacing(5)
            if key not in LEXICON_PACKS:
                col.addWidget(_label(name, "section"))
                col.addWidget(_label(_DESCRIPTION[key], "muted"))
            else:
                col.addWidget(_label(LANGUAGES[key.removeprefix("lex_")]))
                self.counts[key] = _label("", "muted")
                col.addWidget(self.counts[key])
            row.addLayout(col, 1)
            state = _label("", "muted")
            state.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.states[key] = state
            controls = QHBoxLayout()
            self.controls[key] = controls
            controls.addWidget(state, 1)
            action = QPushButton()
            action.clicked.connect(lambda checked=False, k=key: self.request({k}, k in self.owner.missing_resources))
            self.actions[key] = action
            controls.addWidget(action)
            row.addLayout(controls)
            layout.addLayout(row)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = self.viewport().width()
        mode = (width < 450, width < 230)
        if mode == self._compact:
            return
        self._compact = mode
        narrow, tiny = mode
        gap, margin = (8, 10) if narrow else (18, 32)
        self.content.layout().setContentsMargins(margin, 23, margin, 24)
        self.top.setDirection(QHBoxLayout.TopToBottom if narrow else QHBoxLayout.LeftToRight)
        self.shortcuts.setDirection(QHBoxLayout.TopToBottom if tiny else QHBoxLayout.LeftToRight)
        self.dict_controls.setDirection(QHBoxLayout.TopToBottom if narrow else QHBoxLayout.LeftToRight)
        for k, row in self.rows.items():
            stacked = tiny or (narrow and k not in LEXICON_PACKS)
            row.setDirection(QHBoxLayout.TopToBottom if stacked else QHBoxLayout.LeftToRight)
            row.setSpacing(gap)
            self.controls[k].setSpacing(gap)
            self.states[k].setFixedWidth((62 if k in LEXICON_PACKS else 76) if narrow else 108)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._initialized:
            self.refresh()

    def refresh(self):
        from .lexicons import COUNTS, PHRASE_COUNTS

        try:
            self.sizes = pack_sizes(self.root)
            missing = missing_packs(self.root)
        except (OSError, RuntimeError, ValueError) as exc:
            self.summary.setText("语言资源暂不可用")
            self.note.setText(str(exc))
            for btn in (*self.actions.values(), self.lite, self.restore_all, self.erase_dictionaries):
                btn.setEnabled(False)
            return
        if missing != self.owner.missing_resources:
            self.owner.resources_changed(missing)
        used = sum(self.sizes[k] for k in PACKS if k not in missing)
        self.summary.setText("可选资源占用 " + _size(used))
        available = DICTIONARIES - missing
        self.dict_size.setText("预装词库 · " + _size(sum(self.sizes[k] for k in available)))
        self.erase_dictionaries.setEnabled(bool(self.root and available))
        installed = len(LEXICON_PACKS.keys() - missing)
        self.lexicons.setText(f"扩展词库 · 已安装 {installed}/{len(LEXICON_PACKS)} 种语言")
        self.lite.setEnabled(bool(self.root and SLIM_REMOVALS - missing))
        self.restore_all.setVisible(bool(missing))
        self.restore_all.setEnabled(bool(self.root and missing))
        for k, btn in self.actions.items():
            active = k not in missing
            state = "已安装" if active else "未安装"
            if active and k in MODEL_PACKS and "multi" in missing:
                state = "已保留"
            if k in LEXICON_PACKS:
                code = k.removeprefix("lex_")
                self.counts[k].setText(f"{COUNTS[code] + PHRASE_COUNTS.get(code, 0):,} 条 · {_size(self.sizes[k])}")
                self.states[k].setText(state)
            else:
                self.states[k].setText(f"{state}\n{_size(self.sizes[k])}")
            btn.setText("删除" if active else "恢复")
            btn.setAccessibleName(btn.text() + PACKS[k])
            btn.setEnabled(self.root is not None)
        self.note.setText(
            "删除会释放解压目录的空间，原始 EXE 仍含安装数据。要移除打包副本，可使用解压版并另行删除下载包。"
            if _bundle() else "删除后如无匹配的 AB 版安装包或资源包，将无法恢复。下载包需另行清理。")
        if self.root is None:
            self.note.setText("开发目录中的资源受保护。请在发行版中管理这些文件。")
        self._initialized = True

    def request(self, keys, restore):
        if not self.root or not keys or self.owner.managing_packs:
            return
        quick = getattr(self.owner, "quick_text", None)
        if quick is not None and quick.is_busy():
            QMessageBox.information(self, "随手译", "请等待本次文本翻译完成，再更改语言资源。")
            return
        if self.owner.running or self.owner._resume_after_display:
            QMessageBox.information(self, "正在翻译", "请先暂停翻译，再更改语言资源。编辑词条无需暂停。")
            return
        keys = set(keys)
        missing = self.owner.missing_resources
        if restore and "multi" in missing and keys.intersection(MODEL_PACKS):
            keys.add("multi")
        size = _size(sum(self.sizes[k] for k in keys))
        parts = [name for k, name in PACKS.items() if k in keys and k not in LEXICON_PACKS]
        lexicons = keys.intersection(LEXICON_PACKS)
        if len(lexicons) == 1:
            parts.append(PACKS[next(iter(lexicons))])
        elif lexicons:
            parts.append(f"{len(lexicons)} 份扩展词库")
        names = "、".join(parts)
        if restore:
            text = f"将恢复 {names}，需要约 {size} 空间。"
            if _bundle():
                text += "\n将从当前单文件 EXE 中读取并校验。"
            else:
                text += "\n下一步请选择包含这些文件的 AB 版安装包、词库包或语言资源包。"
        else:
            text = f"将从当前程序目录永久删除 {names}，移除约 {size} 的文件。"
            text += "\n不经过回收站，不会创建恢复副本。"
            if "daily" in keys:
                text += "\n将停用软件名、浏览器等内置日常译法。"
            if "multi" in keys:
                text += "\n删除多语言模型后只可使用英语译简体中文。"
            elif "multi" not in missing and keys.intersection(MODEL_PACKS):
                text += "\n删除识别模型后，这些语言只能作为译文。"
            if len(lexicons) > 1 and keys == SLIM_REMOVALS - missing:
                text += "\n已安装的英语和简体中文扩展词库会保留。"
            elif lexicons:
                text += "\n相关方向将不再使用扩展词条，基础翻译仍可用。"
            if _bundle():
                text += "\n只清理解压目录。原始单文件 EXE 保持不变，可用它恢复。"
            else:
                text += "\n没有外部安装包或配套资源包将无法恢复。"
            text += "\n本次操作不会删除个人词条或翻译记录。"
        prompt = QMessageBox(self)
        prompt.setWindowTitle("恢复语言资源" if restore else "删除语言资源")
        prompt.setText(text)
        accept = prompt.addButton("恢复" if restore else "确认删除",
                                  QMessageBox.AcceptRole if restore else QMessageBox.DestructiveRole)
        cancel = prompt.addButton("取消", QMessageBox.RejectRole)
        prompt.setDefaultButton(cancel)
        prompt.exec()
        if prompt.clickedButton() is not accept:
            return
        source = None
        if restore:
            source = _bundle()
            if not source:
                path, _ = QFileDialog.getOpenFileName(
                    self, "选择 AB 版安装包、词库包或语言资源包", "", "译幕离线资源 (*.zip *.exe)")
                if not path:
                    return
                source = Path(path)
        quick = getattr(self.owner, "quick_text", None)
        if quick is not None and quick.is_busy():
            QMessageBox.information(self, "随手译", "请等待本次文本翻译完成，再更改语言资源。")
            return
        if self.owner.running or self.owner._resume_after_display:
            QMessageBox.information(self, "正在翻译", "请暂停翻译后重试。")
            return
        self._run_task(keys, source)

    def _run_task(self, keys, source):
        dialog = _Progress(self)
        dialog.setWindowTitle("语言资源")
        dialog.setWindowFlag(Qt.WindowCloseButtonHint, False)
        dialog.setMinimumWidth(360)
        layout = QVBoxLayout(dialog)
        layout.addWidget(_label("正在校验并恢复资源…" if source else "正在移除选定的资源…"))
        bar = QProgressBar()
        layout.addWidget(bar)
        task = _PackTask(self.root, keys, source)
        task.progress.connect(bar.setValue)
        task.finished.connect(dialog.accept)
        self.owner.cancel_calibration()
        self.owner.managing_packs = True
        task.start()
        try:
            dialog.exec()
        finally:
            task.wait()
            self.owner.managing_packs = False
            dialog.deleteLater()
        self.refresh()
        if task.error:
            QMessageBox.warning(self, "操作未完成", task.error)
