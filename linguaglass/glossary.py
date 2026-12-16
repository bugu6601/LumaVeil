"""Local terms and per-record corrections. No file I/O during translation."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
from itertools import chain

from PySide6.QtCore import (QAbstractTableModel, QIODevice, QModelIndex, QSaveFile, QSettings,
                            QSignalBlocker, Qt)
from PySide6.QtGui import QContextMenuEvent, QTextBlockUserData, QTextCursor
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox,
                               QFileDialog, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu,
                               QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QTableView,
                               QTabWidget, QVBoxLayout, QWidget)

from .glass_controls import GlassCombo, GlassDialog
from .option_wheel import pass_wheel_to_page
from .daily import DAILY, TITLES as _TITLES, reload_data
from .builtin_index import ADDITIONAL_DAILY, BUILTIN_GROUPS
from .languages import DEFAULT_PAIR, LANGUAGES, validate_pair
from .native import exclude_from_capture, set_titlebar_dark


_LEGACY_KEY = "glossary/v1"
_KEY = "glossary/v2"
# Keep room for the added built-ins even for a full older profile.
_MAX_BYTES = 4 * 1024 * 1024 + 256 * 1024
_MAX_ROWS = 10000 + len(BUILTIN_GROUPS)
_MAX_TEXT = 4096


def _normalize(text, source):
    text = " ".join(text.split())
    return text.casefold() if source == "en" else text


def _pair_label(pair):
    return f"{LANGUAGES[pair[0]]} → {LANGUAGES[pair[1]]}"


@dataclass(frozen=True)
class Term:
    pair: tuple[str, str]
    source: str
    target: str
    enabled: bool = True
    builtin: bool = False
    extended: bool = False

    @property
    def key(self):
        return self.pair, _normalize(self.source, self.pair[0])

    @property
    def daily(self):
        return self.builtin and self.source in DAILY and self.source not in _TITLES

    @property
    def category(self):
        if self.extended:
            return "扩展词库"
        if not self.builtin:
            return "自定义"
        return "日常词库" if self.daily else "游戏词库"

    def active(self, daily_enabled):
        return self.enabled and (daily_enabled or not self.daily)


def builtin_hash(key):
    # Only English -> simplified Chinese has the legacy two groups.
    return hashlib.sha256(key[1].encode("utf8")).hexdigest()[:16]


def builtin_group(key):
    return BUILTIN_GROUPS.get(builtin_hash(key)) if key[0] == DEFAULT_PAIR else None


def _builtins(entries):
    return {term.key: term for term in
            (Term(DEFAULT_PAIR, s, t, builtin=True) for s, t in entries.items())}


GAME_TERMS = _builtins(_TITLES)
DAILY_TERMS = {k: t for k, t in _builtins(DAILY).items() if k not in GAME_TERMS}
BUILTINS = {**GAME_TERMS, **DAILY_TERMS}


def reload_builtins(root=None):
    reload_data(root)
    GAME_TERMS.clear()
    GAME_TERMS.update(_builtins(_TITLES))
    DAILY_TERMS.clear()
    DAILY_TERMS.update((k, t) for k, t in _builtins(DAILY).items() if k not in GAME_TERMS)
    BUILTINS.clear()
    BUILTINS.update(GAME_TERMS)
    BUILTINS.update(DAILY_TERMS)


def _field(value):
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_TEXT:
        raise ValueError("原文和译文都需要填写，单条最多 4096 个字符。")
    if any(c in value for c in ("\0", "\r", "\n", "\u2028", "\u2029")):
        raise ValueError("每条词条只支持单行文字。")
    value.encode("utf8")  # Reject unpaired surrogates before handing them to Qt.
    return value.strip()


def _check_size(size):
    if size > _MAX_BYTES:
        raise ValueError("词库文件过大，请拆分后再试。")


@dataclass(frozen=True)
class _Preferences:
    daily_enabled: bool = True
    disabled: frozenset[str] = frozenset()
    deleted: frozenset[str] = frozenset()


def encode_terms(terms, *, preferences=None):
    # An export is portable personal vocabulary. Preferences and fingerprints
    # of suppressed bundled rows are local to this profile.
    rows = [{"from": t.pair[0], "to": t.pair[1], "source": t.source, "target": t.target,
             "enabled": t.enabled} for t in terms.values() if not t.builtin and not t.extended]
    if len(rows) > _MAX_ROWS:
        raise ValueError(f"最多可保存 {_MAX_ROWS:,} 条词条。")
    doc = {"version": 1, "terms": rows}
    if preferences is not None:
        doc.update(version=2, daily_enabled=preferences.daily_enabled,
                   disabled=sorted(preferences.disabled), deleted=sorted(preferences.deleted))
    payload = json.dumps(doc, ensure_ascii=False, separators=(",", ":"))
    _check_size(len(payload.encode("utf8")))
    return payload


def _decode(payload, *, profile=False):
    _check_size(len(payload.encode("utf8")))
    doc = json.loads(payload)
    if (not isinstance(doc, dict) or type(doc.get("version")) is not int or doc["version"] not in (1, 2)
            or type(doc.get("daily_enabled", True)) is not bool or not isinstance(doc.get("terms"), list)):
        raise ValueError("请选择译幕导出的词库 JSON 文件。")
    if len(doc["terms"]) > _MAX_ROWS:
        raise ValueError(f"最多可导入 {_MAX_ROWS:,} 条词条。")
    legacy = profile and doc["version"] == 1
    present, disabled = set(), set()
    terms = {}
    for index, row in enumerate(doc["terms"], 1):
        if (not isinstance(row, dict) or any(not isinstance(row.get(k), str) for k in ("from", "to"))
                or any(type(row.get(k, False)) is not bool for k in ("enabled", "builtin", "extended"))):
            raise ValueError(f"第 {index} 条词条格式错误。")
        term = Term(validate_pair(row["from"], row["to"]), _field(row.get("source")),
                    _field(row.get("target")), row.get("enabled", True))
        if legacy and builtin_group(term.key):
            fingerprint = builtin_hash(term.key)
            present.add(fingerprint)
            if row.get("builtin") and not term.enabled:
                disabled.add(fingerprint)
        # Trust provenance even if the corresponding file is not installed
        # or its default translation has changed since the export.
        if row.get("builtin") or row.get("extended"):
            continue
        if term.key in terms:
            raise ValueError(f"第 {index} 条与同一语言方向的其他原文重复。")
        terms[term.key] = term
    if legacy:
        # H snapshots predate daily vocabulary. Only missing game titles
        # signified deletions at that time. A personal override counts as present.
        deleted = {key for key, group in BUILTIN_GROUPS.items()
                   if key not in present and key not in ADDITIONAL_DAILY
                   and (group == "game" or "daily_enabled" in doc)}
    else:
        disabled, deleted = doc.get("disabled", []), doc.get("deleted", [])
        for keys in (disabled, deleted):
            if not isinstance(keys, list) or any(not isinstance(k, str) or k not in BUILTIN_GROUPS for k in keys):
                raise ValueError("内置词条的停用记录格式错误。")
    prefs = _Preferences(doc.get("daily_enabled", True), frozenset(disabled), frozenset(deleted))
    return terms, prefs, legacy


def decode_terms(payload):
    return _decode(payload)[0]


def _sync(settings):
    if isinstance(settings, QSettings):
        settings.sync()
        if settings.status() != QSettings.NoError:
            raise OSError("请检查本机设置的写入权限。")


def _write(settings, terms, preferences):
    settings.setValue(_KEY, encode_terms(terms, preferences=preferences))
    _sync(settings)


def _keep_legacy_personal(settings, terms):
    """Keep a J-compatible snapshot without retaining bundled vocabulary."""
    if terms:
        settings.setValue(_LEGACY_KEY, encode_terms(terms))
    else:
        settings.remove(_LEGACY_KEY)
    _sync(settings)


class _Record(QTextBlockUserData):
    def __init__(self, term):
        super().__init__()
        self.term = term


def _line(term):
    # Prevent embedded newlines from splitting a single correction target.
    return " ".join(f"{term.source}  →  {term.target}".splitlines())


def _bilingual(term):
    return f"{term.source}\n{term.target}"


class TranslationHistory(QPlainTextEdit):
    LIMIT = 512

    def __init__(self, window):
        super().__init__(window)
        self.owner = window
        self.recording = True
        self._counters = {}
        self.setReadOnly(True)
        self.document().setMaximumBlockCount(self.LIMIT)
        self.setToolTip("右键单条记录可复制原文、译文、双语或纠正翻译。")

    def set_recording(self, enabled):
        self.recording = bool(enabled)
        self._counters.clear()

    def reset_counters(self):
        self._counters.clear()

    def append_live(self, entries, pair, slots):
        """Update current numeric readouts without consuming the history.

        A slot belongs to one on-screen label. Never rewrite old messages,
        selected text or a result the user is currently searching through.
        """
        if not self.recording:
            return
        if not slots:
            self.append_entries(entries, pair)
            return
        search = getattr(self.owner, "history_search", None)
        bar = self.verticalScrollBar()
        hold = (self.textCursor().hasSelection() or bar.value() < bar.maximum()
                or (search is not None and search.text().strip()))
        append = []
        doc = self.document()
        edit = QTextCursor(doc)
        edit.beginEditBlock()
        for entry in entries:
            key = slots.get(entry)
            old = self._counters.get(key)
            if not old or not old[0].isValid() or old[0].document() != doc:
                append.append(entry)
                continue
            block, previous = old
            data = block.userData()
            if not isinstance(data, _Record) or data.term != previous:
                append.append(entry)
                continue
            term = Term(pair, *entry)
            if hold or term == previous:
                continue
            edit.setPosition(block.position())
            edit.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
            edit.insertText(_line(term))
            edit.block().setUserData(_Record(term))
            self._counters[key] = (edit.block(), term)
        edit.endEditBlock()
        if append:
            self.append_entries(append, pair)
            block = doc.lastBlock()
            for _ in range(min(len(append), self.LIMIT)):
                if not block.isValid():
                    break
                data = block.userData()
                if isinstance(data, _Record):
                    term = data.term
                    key = slots.get((term.source, term.target))
                    if key is not None:
                        self._counters[key] = (block, term)
                block = block.previous()
        if len(self._counters) > self.LIMIT:
            self._counters = dict(list(self._counters.items())[-self.LIMIT:])
        if not hold:
            bar.setValue(bar.maximum())

    def append_entry(self, source, translated, pair):
        self.append_entries(((source, translated),), pair)

    def append_entries(self, entries, pair):
        if not self.recording:
            return
        doc = self.document()
        limit = doc.maximumBlockCount() or self.LIMIT
        batch = deque(maxlen=limit)
        last = doc.lastBlock().userData()
        previous = last.term if isinstance(last, _Record) else None
        for source, translated in entries:
            term = Term(pair, source, translated)
            if term != previous:
                batch.append(term)
                previous = term
        if not batch:
            return

        # Keep the same *content* in view, even when a full buffer drops
        # wrapped lines from its head. Qt cursor positions are UTF-16 offsets.
        bar = self.verticalScrollBar()
        search = getattr(self.owner, "history_search", None)
        cursor = self.textCursor()
        hold = (bar.value() < bar.maximum() or cursor.hasSelection()
                or (search is not None and bool(search.text().strip())))
        count = 0 if doc.isEmpty() else doc.blockCount()
        if hold:
            removed = max(0, count + len(batch) - limit)
            first = self.firstVisibleBlock()
            row = first.blockNumber() - removed
            offset = bar.value() - first.firstLineNumber()
            cut = doc.findBlockByNumber(removed).position() if removed < count else doc.characterCount()
            anchor, position = max(0, cursor.anchor() - cut), max(0, cursor.position() - cut)

        # A detached edit cursor leaves the reader's selection alone. Set all
        # row metadata before the one textChanged notification for this frame.
        edit = QTextCursor(doc)
        edit.movePosition(QTextCursor.End)
        edit.beginEditBlock()
        edit.insertText(("\n" if count else "") + "\n".join(map(_line, batch)))
        block = edit.block()
        for term in reversed(batch):
            block.setUserData(_Record(term))
            block = block.previous()
        edit.endEditBlock()
        if hold:
            # Qt otherwise extends a selection ending at the old final character.
            cursor = self.textCursor()
            if (cursor.anchor(), cursor.position()) != (anchor, position):
                cursor.setPosition(anchor)
                cursor.setPosition(position, QTextCursor.KeepAnchor)
                self.setTextCursor(cursor)
            bar.setValue(doc.findBlockByNumber(row).firstLineNumber() + offset if row >= 0 else 0)
        else:
            bar.setValue(bar.maximum())

    def scroll_latest(self):
        search = getattr(self.owner, "history_search", None)
        if search is not None:
            search.clear()
        self.moveCursor(QTextCursor.End)
        self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())

    def export_records(self):
        # Snapshot immutable terms at click time. The live buffer can rotate
        # during the modal file chooser, including on slow removable drives.
        records = []
        block = self.document().lastBlock()
        while block.isValid() and len(records) < self.LIMIT:
            data = block.userData()
            if isinstance(data, _Record):
                records.append(data.term)
            block = block.previous()
        if not records:
            QMessageBox.information(self, "导出翻译记录", "本次会话还没有可导出的记录。")
            return False
        records.reverse()
        filename, chosen = QFileDialog.getSaveFileName(
            self, "导出翻译记录", "译幕翻译记录", "双语文本 (*.txt);;JSON 记录 (*.json)")
        if not filename:
            return False
        path = Path(filename)
        if not path.suffix:
            path = path.with_suffix(".json" if "*.json" in chosen else ".txt")
            # The native chooser only confirmed overwriting the path it returned.
            if path.exists() and QMessageBox.question(
                    self, "替换文件", f"{path.name} 已存在，要替换它吗？",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return False
        suffix = path.suffix.lower()
        if suffix == ".json":
            rows = [{"from": t.pair[0], "to": t.pair[1], "source": t.source,
                     "target": t.target} for t in records]
            text = json.dumps({"version": 1, "records": rows}, ensure_ascii=False, indent=2)
        elif suffix == ".txt":
            text = "\n\n".join(map(_bilingual, records))
        else:
            QMessageBox.warning(self, "导出失败", "文件名请以 .txt 或 .json 结尾。")
            return False
        output = QSaveFile(str(path))
        payload = (text + "\n").encode("utf8")
        if (not output.open(QIODevice.WriteOnly) or output.write(payload) != len(payload)
                or not output.commit()):
            QMessageBox.warning(self, "导出失败", f"无法保存翻译记录。\n{output.errorString()}")
            return False
        return True

    def apply_terms(self, changes):
        """Only run when the user edits words. Inspect at most 512 retained blocks."""
        if not changes:
            return
        block = self.document().begin()
        while block.isValid():
            data = block.userData()
            if isinstance(data, _Record) and data.term.key in changes:
                target = changes[data.term.key].target
                if data.term.target != target:
                    updated = replace(data.term, target=target)
                    cursor = QTextCursor(block)
                    cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
                    cursor.insertText(_line(updated))
                    block.setUserData(_Record(updated))
            block = block.next()

    def contextMenuEvent(self, event):
        cursor = (self.textCursor() if event.reason() == QContextMenuEvent.Keyboard
                  else self.cursorForPosition(event.pos()))
        data = cursor.block().userData()
        if (not isinstance(data, _Record) or
                (event.reason() != QContextMenuEvent.Keyboard and
                 event.pos().y() > self.cursorRect(cursor).bottom())):
            super().contextMenuEvent(event)
            return
        # The buffer may rotate while the menu is open. Keep the immutable row, not a block ID.
        term = data.term
        menu = self.createStandardContextMenu()
        first = menu.actions()[0] if menu.actions() else None
        action = menu.addAction("纠正翻译")
        menu.insertAction(first, action)
        copies = {}
        for label, text in (("复制原文", term.source), ("复制译文", term.target),
                            ("复制双语", _bilingual(term))):
            copy = menu.addAction(label)
            menu.insertAction(first, copy)
            copies[copy] = text
        menu.insertSeparator(first)
        try:
            selected = menu.exec(event.globalPos())
            if selected is action:
                self.owner.glossary_page.correct(term)
            elif selected in copies:
                QApplication.clipboard().setText(copies[selected])
        finally:
            menu.deleteLater()


class TermEditor(GlassDialog):
    def __init__(self, page, term, *, correction, existing):
        super().__init__(page.owner)
        self.page, self.original = page, existing
        self.setObjectName("termEditor")
        self.setModal(True)
        self.setWindowTitle("纠正翻译" if correction else "编辑词条" if existing else "添加词条")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(10)
        direction = QHBoxLayout()
        self.lang_from, self.lang_to = GlassCombo(), GlassCombo()
        for combo, code, label in ((self.lang_from, term.pair[0], "原文语言"),
                                   (self.lang_to, term.pair[1], "译文语言")):
            if combo is self.lang_to:
                direction.addWidget(QLabel("→"))
            combo.setAccessibleName(label)
            for key, name in LANGUAGES.items():
                combo.addItem(name, key)
            combo.setCurrentIndex(combo.findData(code))
            combo.setEnabled(not correction)
            direction.addWidget(combo, 1)
        layout.addLayout(direction)
        self.source_edit, self.target_edit = QLineEdit(), QLineEdit()
        for editor, label, value in ((self.source_edit, "原文", term.source),
                                     (self.target_edit, "正确译文" if correction else "译文", term.target)):
            editor.setAccessibleName(label)
            editor.setPlaceholderText(f"请输入{label}")
            editor.setText(" ".join(value.splitlines()))
            editor.setClearButtonEnabled(True)
            layout.addWidget(QLabel(label))
            layout.addWidget(editor)
        self.source_edit.setReadOnly(correction)
        self.enabled = QCheckBox("启用这条翻译")
        self.enabled.setChecked(term.enabled)
        layout.addWidget(self.enabled)
        self.note = QLabel("个人译文会优先用于所选翻译方向。删除后会重新使用已启用词库中的译法。")
        self.note.setObjectName("muted")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        self.save_button = QPushButton("保存")
        self.save_button.setObjectName("primary")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.submit)
        buttons.addWidget(cancel)
        buttons.addWidget(self.save_button)
        layout.addLayout(buttons)
        self.resize(min(490, QApplication.primaryScreen().availableGeometry().width() - 40), self.sizeHint().height())
        if term.source:
            self.target_edit.setFocus()
            self.target_edit.selectAll()
        else:
            self.source_edit.setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        if QApplication.platformName() == "windows":
            set_titlebar_dark(self, self.page.owner.dark_theme)
            if self.page.owner.running:
                exclude_from_capture(self)

    def submit(self):
        try:
            term = Term(validate_pair(self.lang_from.currentData(), self.lang_to.currentData()),
                        _field(self.source_edit.text()), _field(self.target_edit.text()),
                        self.enabled.isChecked())
        except ValueError as exc:
            self.note.setText(str(exc))
            return
        terms = self.page.terms.copy()
        if self.original:
            terms.pop(self.original.key, None)
        if term.key in terms and not self.page.confirm("替换词条", "同一语言方向已有这条原文。要替换原来的译文吗？"):
            return
        terms[term.key] = term
        if self.page.commit(terms):
            self.accept()


class _TermTable(QAbstractTableModel):
    headings = ("原文", "译文", "翻译方向", "状态")

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headings)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.headings[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or role not in (Qt.DisplayRole, Qt.ToolTipRole):
            return None
        term = self.rows[index.row()]
        status = "已启用" if term.enabled else "已停用"
        if role == Qt.ToolTipRole:
            return f"{term.source}  →  {term.target}\n{_pair_label(term.pair)} · {status}"
        return (term.source, term.target, _pair_label(term.pair), status)[index.column()]

    def show_rows(self, terms, pair, query):
        self.beginResetModel()
        self.rows = [t for t in terms if (not pair or t.pair == pair)
                     and (not query or query in t.source.casefold() or query in t.target.casefold())]
        self.endResetModel()


class GlossaryPage(QTabWidget):
    def __init__(self, window, packs_widget):
        super().__init__(window)
        self.owner = window
        self.setObjectName("glossaryTabs")
        pass_wheel_to_page(self.tabBar())
        self.editor = None
        self.extended = {}
        self._extension_pair = self._extension_rows = None
        self._extension_error = ""
        self._installed = self._installed_groups()
        self.read_error = False
        self._write_error = False
        self.preferences = _Preferences()
        self.terms = {}
        key = _KEY if window.settings.contains(_KEY) else _LEGACY_KEY
        raw = window.settings.value(key, "", type=str)
        if raw or window.settings.contains(key):
            try:
                self.terms, self.preferences, legacy = _decode(raw, profile=True)
            except (ValueError, TypeError, RecursionError):
                self.read_error = True
            else:
                if legacy and key == _LEGACY_KEY:
                    try:
                        # Only touch J's key after syncing the complete new
                        # profile. Subsequent personal edits use v2 exclusively.
                        _write(window.settings, self.terms, self.preferences)
                        _keep_legacy_personal(window.settings, self.terms)
                    except (OSError, ValueError):
                        self._write_error = True

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        scroll.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(32, 18, 32, 18)
        layout.setSpacing(15)
        self.addTab(scroll, "翻译词条")
        self.addTab(packs_widget, "语言资源")

        header = QHBoxLayout()
        header.setSpacing(8)
        self.daily_switch = QCheckBox("启用日常词库")
        self.daily_switch.setToolTip("只控制内置日常词条。自定义译文和游戏词条不受影响。")
        self.daily_switch.setChecked(self.daily_enabled)
        self.daily_switch.toggled.connect(self._toggle_daily)
        header.addWidget(self.daily_switch)
        header.addStretch()
        self.more_button = QPushButton("管理")
        menu = QMenu(self.more_button)
        menu.addAction("导入个人词条…", self.import_terms)
        self.export_action = menu.addAction("导出个人词条…", self.export_terms)
        self.reset_action = menu.addAction("重置旧版停用记录…", self.reset_exclusions)
        self.more_button.setMenu(menu)
        header.addWidget(self.more_button)
        self.add_button = QPushButton("添加词条")
        self.add_button.setObjectName("primary")
        self.add_button.clicked.connect(self.add)
        header.addWidget(self.add_button)
        layout.addLayout(header)
        note = self.term_note = QLabel()
        note.setObjectName("muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        self._layout = layout
        filters = self.filters = QGridLayout()
        filters.setSpacing(12)
        self.search = QLineEdit()
        self.search.setObjectName("termSearch")
        self.search.setAccessibleName("搜索原文或译文")
        self.search.setPlaceholderText("搜索原文或译文")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_table)
        self.pairs = GlassCombo()
        self.pairs.setAccessibleName("筛选翻译方向")
        self.pairs.currentIndexChanged.connect(self.filter_table)
        layout.addLayout(filters)
        self._width_mode = None

        self.table = QTableView()
        self.table.setObjectName("termTable")
        self.table.setAccessibleName("个人词条列表")
        self.model = _TermTable(self)
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setMinimumHeight(155)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        columns = self.table.horizontalHeader()
        columns.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        columns.setMinimumSectionSize(65)
        for column in (0, 1):
            columns.setSectionResizeMode(column, QHeaderView.Stretch)
        for column, width in enumerate((164, 76), 2):
            columns.resizeSection(column, width)
        self.table.doubleClicked.connect(self.edit)
        self.table.selectionModel().selectionChanged.connect(self._selection)
        layout.addWidget(self.table, 1)
        self.empty_state = QWidget()
        empty = QVBoxLayout(self.empty_state)
        empty.setContentsMargins(10, 24, 10, 24)
        empty.setSpacing(10)
        empty.addStretch()
        self.empty_title = QLabel()
        self.empty_title.setObjectName("section")
        self.empty_hint = QLabel()
        self.empty_hint.setObjectName("muted")
        for label in (self.empty_title, self.empty_hint):
            label.setAlignment(Qt.AlignCenter)
            label.setWordWrap(True)
            empty.addWidget(label)
        self.clear_button = QPushButton("清除筛选")
        self.clear_button.clicked.connect(self.clear_filters)
        empty.addWidget(self.clear_button, 0, Qt.AlignHCenter)
        empty.addStretch()
        layout.addWidget(self.empty_state, 1)
        actions = self.footer = QHBoxLayout()
        self.count = QLabel()
        self.count.setObjectName("muted")
        actions.addWidget(self.count)
        actions.addStretch()
        self.edit_button = QPushButton("编辑")
        self.toggle_button = QPushButton("停用")
        self.delete_button = QPushButton("删除")
        for button, callback in ((self.edit_button, self.edit), (self.toggle_button, self.toggle),
                                 (self.delete_button, self.delete)):
            button.clicked.connect(callback)
            actions.addWidget(button)
        layout.addLayout(actions)
        self._fit_filters()
        self.refresh()

    def _fit_filters(self):
        narrow = self.width() < 560
        tiny = self.width() < 420
        if self._width_mode == (narrow, tiny):
            return
        self._width_mode = (narrow, tiny)
        self.footer.setSpacing(5 if narrow else 12)
        self._layout.setContentsMargins(10 if narrow else 32, 18, 10 if narrow else 32, 18)
        self.add_button.setText("添加" if narrow else "添加词条")
        self.daily_switch.setText("日常词库" if narrow else "启用日常词库")
        self.table.setColumnHidden(2, tiny)
        for widget in (self.search, self.pairs):
            self.filters.removeWidget(widget)
        self.filters.addWidget(self.search, 0, 0)
        self.filters.addWidget(self.pairs, int(tiny), int(not tiny))
        self.filters.setColumnStretch(0, 1)
        self._selection()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "delete_button"):
            self._fit_filters()

    @property
    def daily_enabled(self):
        return self.preferences.daily_enabled

    def _installed_groups(self):
        missing = getattr(self.owner, "missing_resources", ())
        return {name for name, terms in (("daily", DAILY_TERMS), ("game", GAME_TERMS))
                if terms and name not in missing}

    def reload_builtins(self):
        """Reconcile changed resource files before the owner refreshes translation."""
        reload_builtins(getattr(self.owner, "pack_root", None))
        current = self._installed_groups()
        restored = current - self._installed
        removed = self._installed - current
        self._installed = current
        settings = self.owner.settings
        if removed and settings.contains(_KEY) and not self.read_error:
            # Running J again may have repopulated its cache. Remove packaged
            # text on resource deletion, preserving J's own latest corrections.
            raw = settings.value(_LEGACY_KEY, "", type=str)
            if '"builtin"' in raw:
                try:
                    personal = decode_terms(raw)
                except (ValueError, TypeError, RecursionError):
                    pass  # Never overwrite unreadable legacy user data.
                else:
                    try:
                        _keep_legacy_personal(settings, personal)
                    except (OSError, ValueError):
                        self._write_error = True
        # Reinstalling a previously removed group restores its deleted defaults.
        # Separately disabled rows and personal vocabulary are never overwritten.
        deleted = frozenset(key for key in self.preferences.deleted if BUILTIN_GROUPS[key] not in restored)
        if deleted != self.preferences.deleted:
            preferences = replace(self.preferences, deleted=deleted)
            try:
                _write(self.owner.settings, self.terms, preferences)
            except (OSError, ValueError):
                self._write_error = True
            else:
                self.preferences = preferences
                self._write_error = False
        self.refresh()

    def _update_note(self):
        if self.read_error:
            message = "保存的个人词条无法读取。保存新词条前将询问是否覆盖。"
        elif self._write_error:
            message = "个人词条已载入，但本机设置未能写入。请检查写入权限。"
        elif self._extension_error:
            message = self._extension_error
        elif "daily" not in self._installed:
            message = "日常词库未安装，可在「语言资源」中恢复。个人词条仍可正常使用。"
        else:
            message = "这里只显示你添加、纠正或导入的个人词条。内置词库和扩展词库可在「语言资源」中管理。"
        self.term_note.setText(message)

    def set_extensions(self, pair, entries, error=""):
        # Keep the active direction in memory only. Reserve even uninstalled
        # built-in keys so an extension cannot bring a removed term back.
        if self._extension_pair != pair or self._extension_rows is not entries:
            self._extension_pair, self._extension_rows = pair, entries
            self.extended = {}
            for source, target in entries.items():
                key = (pair, _normalize(source, pair[0]))
                if not builtin_group(key):
                    self.extended[key] = Term(pair, source, target, extended=True)
        if self._extension_error != error:
            self._extension_error = error
            self._update_note()

    def active_phrases(self, pair):
        if pair != DEFAULT_PAIR:
            return set()
        return {term.source for term in self._defaults.values() if term.daily}

    def entries(self, pair):
        # Disabled personal keys still suppress the underlying default, as in
        # previous versions. Deleting the personal row releases that key.
        defaults = chain(self._defaults.items(), self.extended.items())
        result = {t.source: t.target for key, t in defaults if t.pair == pair and key not in self.terms}
        result.update((t.source, t.target) for t in self.terms.values() if t.pair == pair and t.enabled)
        return result

    def confirm(self, title, message):
        box = QMessageBox(QMessageBox.Question, title, message, parent=self)
        yes = box.addButton("确认", QMessageBox.AcceptRole)
        cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        return box.clickedButton() is yes

    def _toggle_daily(self, checked):
        if not self.commit(self.terms, preferences=replace(self.preferences, daily_enabled=checked)):
            with QSignalBlocker(self.daily_switch):
                self.daily_switch.setChecked(self.daily_enabled)

    def reset_exclusions(self):
        if self.confirm("重置旧版停用记录", "重新使用旧版中停用或删除的内置词条吗？个人词条和日常词库开关会保留。"):
            self.commit(self.terms, preferences=_Preferences(self.daily_enabled))

    def commit(self, terms, *, preferences=None):
        preferences = preferences or self.preferences
        terms = {k: t for k, t in terms.items() if not t.builtin and not t.extended}
        if self.read_error and not self.confirm("替换本地词库", "原词库无法读取。确认用当前列表覆盖原来的词库吗？"):
            return False
        try:
            _write(self.owner.settings, terms, preferences)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "无法保存词库", str(exc))
            return False
        previous, defaults = self.terms, self._defaults
        self.preferences, self.terms = preferences, terms
        self.read_error = self._write_error = False
        self.refresh()
        changes = {k: t for k, t in terms.items() if t.enabled and t != previous.get(k)}
        for key in (previous.keys() - terms.keys()) | (self._defaults.keys() - defaults.keys()):
            fallback = self._defaults.get(key) or self.extended.get(key)
            if fallback and key not in terms:
                changes[key] = fallback
        self.owner.history.apply_terms(changes)
        self.owner.refresh_glossary()
        return True

    def refresh(self):
        installed = "daily" in self._installed
        with QSignalBlocker(self.daily_switch):
            self.daily_switch.setChecked(installed and self.daily_enabled)
        self.daily_switch.setEnabled(installed)
        self.daily_switch.setToolTip("只控制内置日常词条。个人译文和游戏词条不受影响。"
                                     if installed else "请先在「语言资源」中恢复日常词库。")
        excluded = self.preferences.disabled | self.preferences.deleted
        self.reset_action.setVisible(bool(excluded))
        self._defaults = {k: t for k, t in BUILTINS.items()
                          if ("daily" if t.daily else "game") in self._installed
                          and t.active(self.daily_enabled) and (not excluded or builtin_hash(k) not in excluded)}
        self.export_action.setEnabled(bool(self.terms))
        self._update_note()
        previous = self.pairs.currentData()
        with QSignalBlocker(self.pairs):
            self.pairs.clear()
            self.pairs.addItem("全部语言")
            for pair in sorted({t.pair for t in self.terms.values()}):
                self.pairs.addItem(_pair_label(pair), pair)
                if previous == pair:
                    self.pairs.setCurrentIndex(self.pairs.count() - 1)
        if not self.terms:
            with QSignalBlocker(self.search):
                self.search.clear()
        self.pairs.setVisible(bool(self.terms))
        self.search.setVisible(bool(self.terms))
        self.filter_table()

    def clear_filters(self):
        with QSignalBlocker(self.search):
            self.search.clear()
        self.pairs.setCurrentIndex(0)
        self.filter_table()

    def filter_table(self, *_):
        self.model.show_rows(self.terms.values(), self.pairs.currentData(), self.search.text().strip().casefold())
        populated = bool(self.model.rows)
        for widget in (self.table, self.count, self.edit_button, self.toggle_button, self.delete_button):
            widget.setVisible(populated)
        self.empty_state.setVisible(not populated)
        if not populated:
            self.clear_button.setVisible(bool(self.terms))
            if self.terms:
                self.empty_title.setText("没有匹配的词条")
                self.empty_hint.setText("试试其他关键词，或更换翻译方向。")
            else:
                self.empty_title.setText("还没有个人词条")
                self.empty_hint.setText("点击上方的添加按钮，或在「翻译记录」中右键选择「纠正翻译」。")
        self._selection()

    def _selected(self):
        return [self.model.rows[i.row()] for i in self.table.selectionModel().selectedRows()]

    def _selection(self, *_):
        rows = self._selected()
        self.edit_button.setEnabled(len(rows) == 1)
        self.toggle_button.setEnabled(bool(rows))
        self.delete_button.setEnabled(bool(rows))
        self.toggle_button.setText("启用" if any(not t.enabled for t in rows) else "停用")
        count = len(self.model.rows)
        summary = f"已选 {len(rows)} / {count} 条" if rows else f"共 {count} 条"
        self.count.setToolTip(summary)
        narrow, tiny = self._width_mode
        if tiny:
            summary = str(len(rows) or count)
        elif narrow and rows:
            summary = f"已选 {len(rows)} 条"
        self.count.setText(summary)

    def _open(self, term, *, existing=None, correction=False):
        if self.editor:
            self.editor.raise_()
            return
        dialog = TermEditor(self, term, correction=correction, existing=existing)
        self.editor = dialog

        def finish(_):
            self.editor = None
            dialog.deleteLater()

        dialog.finished.connect(finish)
        dialog.open()

    def correct(self, term):
        self._open(term, existing=self.terms.get(term.key), correction=True)

    def add(self):
        self._open(Term(self.pairs.currentData() or self.owner.language_pair, "", ""))

    def edit(self, *_):
        rows = self._selected()
        if len(rows) == 1:
            self._open(rows[0], existing=rows[0])

    def toggle(self):
        rows = self._selected()
        enable = any(not t.enabled for t in rows)
        if rows:
            self.commit({**self.terms, **{t.key: replace(t, enabled=enable) for t in rows}})

    def delete(self):
        keys = {t.key for t in self._selected()}
        if keys and self.confirm("删除个人词条", f"确认删除已选的 {len(keys)} 条个人词条吗？如有可用的默认译法，删除后将重新使用。"):
            self.commit({k: t for k, t in self.terms.items() if k not in keys})

    def import_terms(self):
        filename, _ = QFileDialog.getOpenFileName(self, "导入词条", "", "译幕词库 (*.json)")
        if not filename:
            return
        try:
            with Path(filename).open("rb") as stream:
                data = stream.read(_MAX_BYTES + 1)
            _check_size(len(data))
            incoming = decode_terms(data.decode("utf-8-sig"))
        except (OSError, ValueError, RecursionError) as exc:
            QMessageBox.warning(self, "无法导入词库", f"请检查文件格式。\n{exc}")
            return
        if not incoming:
            QMessageBox.information(self, "导入个人词条", "文件中没有个人词条。内置和扩展词库可在「语言资源」中管理。")
            return
        collisions = len(incoming.keys() & self.terms.keys())
        message = f"共 {len(incoming)} 条个人词条，导入后将替换 {collisions} 条同方向的重复原文。"
        if self.confirm("导入个人词条", message):
            self.commit({**self.terms, **incoming})

    def export_terms(self):
        filename, _ = QFileDialog.getSaveFileName(self, "导出个人词条", "译幕个人词条.json", "译幕词库 (*.json)")
        if not filename:
            return
        file = QSaveFile(filename)
        data = encode_terms(self.terms).encode("utf8")
        if (not file.open(QIODevice.WriteOnly) or file.write(data) != len(data)
                or not file.commit()):
            QMessageBox.warning(self, "导出失败", "请检查目标文件夹是否可写以及磁盘可用空间。")
