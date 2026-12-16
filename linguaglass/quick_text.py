"""One-shot, offline text translation. No capture, history or settings writes."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QThread, Qt
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                               QPlainTextEdit, QScrollArea,
                               QSizePolicy, QVBoxLayout, QWidget)

from .appearance import colors
from .context import make_context
from .glass import Pane
from .glass_motion import IconButton
from .glass_controls import GlassCombo
from .glossary import builtin_group, Term
from .icons import icon
from .languages import DEFAULT_PAIR, LANGUAGES, validate_pair
from .lexicons import ActiveLexicon
from .pipeline import _term_lookup
from .dynamic import classify
from .translation import LocalTranslator, ModelUnavailableError
from .types import Box, OCRLine


MAX_CHARS = 2000
MAX_LINES = 80
_LIMIT = f"每次最多 {MAX_CHARS} 个字符、{MAX_LINES} 行。"


@dataclass(frozen=True)
class _Request:
    text: str
    pair: tuple[str, str]
    root: Path | None
    missing: frozenset[str]
    defaults: tuple[Term, ...]
    personal: tuple[Term, ...]
    context: bool

    @classmethod
    def snapshot(cls, owner, pair, text):
        # Term is immutable. Never pass a Qt widget or a mutable live lexicon
        # to the worker, even if the two pages currently use the same pair.
        page = owner.glossary_page
        return cls(text, pair, owner.pack_root, frozenset(owner.missing_resources),
                   tuple(t for t in page._defaults.values() if t.pair == pair),
                   tuple(t for t in page.terms.values() if t.pair == pair),
                   pair == DEFAULT_PAIR and owner.context_switch.isChecked())


def _translate(job, cancelled):
    """Keep empty lines and apply the same personal/phrase rules as live OCR."""
    pair = validate_pair(*job.pair)
    if pair != DEFAULT_PAIR and "multi" in job.missing:
        raise ModelUnavailableError()
    lexicon = ActiveLexicon(job.root)
    extended = lexicon.select(pair, job.missing)
    # A removed built-in or disabled personal row still reserves its key.
    reserved = {t.key for t in job.personal}
    entries = {}
    for source, target in extended.items():
        key = Term(pair, source, target).key
        if key not in reserved and not builtin_group(key):
            entries[source] = target
    entries.update((t.source, t.target) for t in job.defaults if t.key not in reserved)
    entries.update((t.source, t.target) for t in job.personal if t.enabled)
    phrases = lexicon.phrases | {t.source for t in job.defaults if t.daily}
    lookup = _term_lookup(pair, entries, phrases=phrases,
                          personal={t.source: t.target if t.enabled else None for t in job.personal})
    engine = make_context(entries, job.context) if pair == DEFAULT_PAIR else None
    lines = job.text.split("\n")
    # Equal line spacing limits contextual cues to immediate neighbours,
    # with blank lines forming a paragraph boundary.
    contextual = engine.resolve([OCRLine(s, Box(0, 2*i, 1, 1))
                                 for i, s in enumerate(lines)]) if engine else {}
    blocked = getattr(lookup, "blocked", None)
    output = [""] * len(lines)
    pending = {}
    templates = {}
    resolved = {}
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        value = lookup(line) if lookup else None
        if not value and not (blocked and blocked(line)):
            value = contextual.get(i)
        if value:
            output[i] = value
        else:
            plan = classify(line, pair)
            if plan and plan.skip:
                output[i] = line
                continue
            templates[i] = plan
            for part in (plan.parts if plan else (line,)):
                value = lookup(part) if plan and lookup else None
                if value is not None:
                    resolved[part] = value
                else:
                    pending[part] = None

    if pending and not cancelled():
        pending = list(pending)
        model = LocalTranslator(device="cpu", source=pair[0], target=pair[1], cache_size=0)
        for start in range(0, len(pending), 8):
            if cancelled():
                return "", ""
            batch = pending[start:start+8]
            values = engine.translate(batch, model.translate) if engine else model.translate(batch)
            if len(values) != len(batch) or any(not value.strip() for value in values):
                raise RuntimeError("Incomplete translation")
            resolved.update(zip(batch, values))
    if cancelled():
        return "", ""
    for i, plan in templates.items():
        output[i] = plan.render(tuple(resolved[s] for s in plan.parts)) if plan else resolved[lines[i]]
    return "\n".join(output), lexicon.error


class _Worker(QThread):
    def __init__(self, request):
        super().__init__()
        self.request = request
        self.result = self.message = ""
        self.obsolete = False

    def run(self):
        try:
            self.result, self.message = _translate(self.request, self.isInterruptionRequested)
        except ModelUnavailableError:
            self.message = "无法加载翻译模型，请在「词库管理」检查语言资源。"
        except MemoryError:
            self.message = "可用内存不足，请关闭其他程序后重试。"
        except Exception:
            # Native errors may contain source text. Never log or display it.
            self.message = "本机翻译未完成，请分段重试，或运行设备自检。"


def _button(label, action, name="quiet"):
    button = IconButton(label)
    button.setObjectName(name)
    button.setProperty("primaryIcon", name == "primary")
    button.clicked.connect(action)
    return button


class _Body(QWidget):
    def heightForWidth(self, width):
        # The wrapping footer should not force both editors to their full
        # preferred height before the outer scroll area can shrink them.
        return self.minimumSizeHint().height()


class QuickTranslatePage(QScrollArea):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.language_pair = owner.language_pair
        self._worker = None
        self._closed = False
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = _Body()
        self.setWidget(content)
        content.setAutoFillBackground(False)
        self.viewport().setAutoFillBackground(False)
        outer = QHBoxLayout(content)
        outer.setContentsMargins(9, 12, 9, 12)
        column = QWidget()
        column.setMaximumWidth(760)
        outer.addWidget(column)
        layout = QVBoxLayout(column)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.paste_button = _button("粘贴", self._paste)
        self.clear_button = _button("清空", self._clear)
        self.clear_button.setAccessibleName("清空")
        self.clear_button.setToolTip("清空原文和译文")
        self.copy_button = _button("复制译文", self._copy)
        self.source_combo, self.input_edit = self._panel(
            layout, "原文", "输入或粘贴要翻译的文字", self.paste_button, self.clear_button)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.swap_button = _button("", self._swap, "tool")
        self.swap_button.setAccessibleName("互换语言")
        self.swap_button.setFixedSize(36, 36)
        bar.addWidget(self.swap_button)
        self.counter = QLabel()
        self.counter.setObjectName("status")
        self.counter.setToolTip(_LIMIT)
        bar.addWidget(self.counter)
        bar.addStretch(1)
        self.shortcut_hint = QLabel("Ctrl + Enter")
        self.shortcut_hint.setObjectName("shortcut")
        bar.addWidget(self.shortcut_hint)
        self.translate_button = _button("翻译", self.submit, "primary")
        self.translate_button.setToolTip("翻译  Ctrl + Enter")
        self.translate_button.setMinimumWidth(84)
        bar.addWidget(self.translate_button)
        layout.addLayout(bar)

        self.target_combo, self.output_edit = self._panel(
            layout, "译文", "译文将按原文分行显示", self.copy_button)
        self.output_edit.setReadOnly(True)
        self.status = QLabel()
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        self.status.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.status)
        self.input_edit.textChanged.connect(self._changed)
        self.source_combo.currentIndexChanged.connect(self._languages)
        self.target_combo.currentIndexChanged.connect(self._languages)
        for sequence in ("Ctrl+Return", "Ctrl+Enter"):
            key = QShortcut(QKeySequence(sequence), self)
            key.setContext(Qt.WidgetWithChildrenShortcut)
            key.activated.connect(self.submit)
        self.apply_theme(owner.dark_theme, owner.glass_enabled)
        self.resources_changed()

    def _panel(self, layout, label, prompt, *actions):
        panel = Pane(self.owner.workspace.widget(), "composer")
        panel.setMaximumHeight(308)
        box = QVBoxLayout(panel)
        box.setContentsMargins(13, 10, 13, 14)
        box.setSpacing(5)
        head = QHBoxLayout()
        head.setSpacing(2)
        combo = GlassCombo()
        combo.setObjectName("language")
        combo.setAccessibleName(label + "语言")
        combo.setMaxVisibleItems(12)
        combo.setSizeAdjustPolicy(GlassCombo.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumWidth(72)
        combo.setMaximumWidth(165)
        combo.view().setMinimumWidth(168)
        head.addWidget(combo, 2)
        head.addStretch()
        for action in actions:
            head.addWidget(action)
        box.addLayout(head)
        edit = QPlainTextEdit()
        edit.setAccessibleName(label)
        edit.setPlaceholderText(prompt)
        edit.setTabChangesFocus(True)
        edit.setMinimumHeight(88)
        edit.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        edit.setStyleSheet("QPlainTextEdit {background: transparent; border: 0; padding: 4px; font-size: 17px;}")
        box.addWidget(edit, 1)
        layout.addWidget(panel, 1)
        return combo, edit

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_clear_icon"):
            self._compact()

    def _compact(self):
        narrow = self.viewport().width() < 360
        self.shortcut_hint.setVisible(not narrow)
        self.clear_button.setText("" if narrow else "清空")
        self.clear_button.setIcon(self._clear_icon if narrow else QIcon())
        self.copy_button.setText("复制" if narrow else "复制译文")

    def apply_theme(self, dark, glass):
        shade = ("#eff7ff" if dark else "#16334c") if glass else colors(dark)["icon"]
        self.swap_button.setIcon(icon("swap", shade))
        self._clear_icon = icon("clear", shade)
        self._compact()
        self.translate_button.setIcon(icon("translation", colors(dark)["primary_icon"]))

    def resources_changed(self):
        # OCR-only packs are immaterial to text entered from the keyboard.
        multi = "multi" not in self.owner.missing_resources
        fallback = not multi and self.language_pair != DEFAULT_PAIR
        if not multi:
            self.language_pair = DEFAULT_PAIR
        for i, combo in enumerate((self.source_combo, self.target_combo)):
            with QSignalBlocker(combo):
                combo.clear()
                for code, label in LANGUAGES.items():
                    if multi or code == DEFAULT_PAIR[i]:
                        combo.addItem(label, code)
                combo.setCurrentIndex(combo.findData(self.language_pair[i]))
                combo.setEnabled(multi)
        self.swap_button.setEnabled(multi)
        self.swap_button.setToolTip("互换语言，有译文时将其作为原文" if multi else "请先在词库管理中恢复多语言模型。")
        self._changed()
        if fallback:
            self.status.setText("已切回英语译简体中文。请在「词库管理」恢复多语言模型。")

    def _languages(self):
        pair = self.source_combo.currentData(), self.target_combo.currentData()
        if pair[0] == pair[1]:
            self._swap()
        else:
            self.language_pair = pair
            self._changed()

    def _swap(self):
        if "multi" in self.owner.missing_resources:
            return
        translated = self.output_edit.toPlainText()
        self.language_pair = self.language_pair[::-1]
        self.resources_changed()
        if translated:
            self.input_edit.setPlainText(translated)
        self.focus_input()

    def focus_input(self):
        self.ensureWidgetVisible(self.input_edit)
        self.input_edit.setFocus(Qt.OtherFocusReason)

    def _paste(self):
        text = QApplication.clipboard().text()
        if not text:
            self.status.setText("剪贴板里没有可粘贴的文字。")
            return
        self.input_edit.insertPlainText(text)
        self.focus_input()

    def _clear(self):
        self.input_edit.clear()
        self.focus_input()

    def _copy(self):
        if text := self.output_edit.toPlainText():
            QApplication.clipboard().setText(text)
            self.status.setText("译文已复制。")

    def _changed(self):
        if self._worker:
            self._worker.obsolete = True
            self._worker.requestInterruption()
        self.output_edit.clear()
        self.copy_button.setEnabled(False)
        text = self.input_edit.toPlainText()
        self.counter.setText(f"{len(text)} / {MAX_CHARS}")
        self.clear_button.setEnabled(bool(text))
        over = len(text) > MAX_CHARS or text.count("\n") >= MAX_LINES
        self.translate_button.setEnabled(bool(text.strip()) and not over and not self.is_busy())
        self.status.setText("请分段翻译。" + _LIMIT if over else "仅在本机处理，不写入翻译记录。" + _LIMIT)

    def is_busy(self):
        return self._worker is not None

    def submit(self):
        if self._closed or self.is_busy() or not self.translate_button.isEnabled():
            return
        if self.owner.managing_packs:
            self.status.setText("语言资源正在更新，请稍后重试。")
            return
        job = _Request.snapshot(self.owner, self.language_pair, self.input_edit.toPlainText())
        self._changed()
        self.translate_button.setEnabled(False)
        self.status.setText("正在本机翻译…")
        self._worker = _Worker(job)
        self._worker.finished.connect(self._finished, Qt.QueuedConnection)
        self._worker.start()

    def _finished(self):
        worker = self._worker
        if self._closed or worker is None:
            return
        self._worker = None
        worker.deleteLater()
        self._changed()
        if worker.obsolete:
            return
        current = _Request.snapshot(self.owner, self.language_pair, self.input_edit.toPlainText())
        if current != worker.request:
            self.status.setText("词库或语言设置已变更，请重新翻译。")
            return
        if worker.result:
            self.output_edit.setPlainText(worker.result)
            self.copy_button.setEnabled(True)
            self.ensureWidgetVisible(self.output_edit)
        if worker.message:
            self.status.setText(worker.message)

    def shutdown(self):
        self._closed = True
        worker, self._worker = self._worker, None
        if worker:
            worker.requestInterruption()
            worker.wait()
            worker.deleteLater()
