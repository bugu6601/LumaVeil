"""Conservative whole-utterance matching for installed English/Japanese dialogue.

The caller supplies a snapshot of the active direction. No scanning, fuzzy
substring replacement, file access or extra translation requests per line.
"""
from __future__ import annotations

import re
from unicodedata import normalize


# Limit compatibility folding to full-width ASCII and half-width kana. General
# NFKC would also collapse unrelated characters such as circled numbers.
_WIDTH = re.compile(r"[\uff01-\uff5e\uff61-\uff9f]+")
_MARKS = str.maketrans({"’": "'", "‘": "'", "ʼ": "'", "“": '"', "”": '"', "。": ".", "、": ","})
_ELISION = re.compile(r"(?<=[a-z]) *' *(?=[a-z])")
_PUNCT_SPACE = re.compile(r" (?=[.,?!;…])|(?<=[,;]) ")
_JP = r"\u3005-\u3007\u3041-\u30ff\u3400-\u9fff\uf900-\ufaff"
_JP_GAP = re.compile(rf"(?<=[{_JP}]) (?=[{_JP}a-zA-Z0-9&])|(?<=[a-zA-Z0-9&]) (?=[{_JP}])")
_SPACED_WORD = re.compile(r"(?<![A-Za-z])[A-Za-z](?: [A-Za-z]){1,11}(?![A-Za-z])")
_HYPHEN = re.compile(r"(?<=[A-Za-z]) ?- ?(?=[A-Za-z])")
_JA_TEXT = re.compile(rf"[{_JP}]")
_EN_TEXT = re.compile(r"[a-z]+(?:'[a-z]+)*")
_FIRST_WORD = re.compile("[a-z]+")
_QUOTES = {'"': ('"', '“', '”'), "'": ("'", "‘", "’"), "「": ("」", "「", "」"), "『": ("』", "『", "』")}
_END = ".?!…"
_STOP = re.compile(r"([.!?…]+)")
_SEPARATOR = re.compile(r"([.!?…]+|[,;])")
_CHINESE = str.maketrans(".,;?!", "。，；？！")
_CONFLICT = object()
_LIMIT = 512


def _normalized(key, english):
    # Whitespace has already been collapsed by the ordinary glossary key.
    if not key.isascii():
        key = _WIDTH.sub(lambda m: normalize("NFKC", m[0]), key).translate(_MARKS)
    if english:
        if "'" in key and " " in key:
            key = _ELISION.sub("'", key)
    else:
        if " " in key:
            key = _JP_GAP.sub("", key)
            if " " in key and not key.isascii():
                # OCR can insert a gap after each glyph in DM or Wi-Fi. Keep
                # full words separate, e.g. New York is not the token NewYork.
                key = _SPACED_WORD.sub(lambda m: m[0].replace(" ", ""), key)
                if "-" in key:
                    key = _HYPHEN.sub("-", key)
        key = normalize("NFC", key)
    return _PUNCT_SPACE.sub("", key) if " " in key else key


def _utterance(source, base, english):
    # Never derive new readings for isolated UI words such as Edge or Post.
    if english:
        abbreviation = (2 <= len(source) <= 8 and source.isascii()
                        and source.isalpha() and source[:2].isupper())
        return abbreviation or len(_EN_TEXT.findall(base)) >= 2 or base in {"thanks", "sorry", "hello", "goodbye"}
    return len(_JA_TEXT.findall(base)) >= 2


def _known_compound(stem, known):
    parts = _SEPARATOR.split(stem, maxsplit=4)
    return 3 <= len(parts) <= 7 and all(part.strip() in known for part in parts[::2])


def _render(target, ending):
    if not ending:
        return target
    # Preserve an intentional question in the translation, e.g. a Japanese
    # request ending in か。 whose idiomatic Chinese equivalent ends with ？.
    if ending not in (",", ";") and target.endswith(("？", "?", "！", "!", "…")):
        return target
    mark = "……" if ending in ("…", "……", "...") else ending.translate(_CHINESE)
    return target.rstrip("。，；！？….,;!?") + mark


class _Forms:
    """Distinct questions/statements can coexist. Ambiguous variants fall through."""

    def __init__(self):
        self.exact = {}
        self.stems = {}

    def add(self, text, value, loose=True):
        if self.exact.setdefault(text, value) != value:
            self.exact[text] = _CONFLICT
        base = text.rstrip(_END)
        if loose and self.stems.setdefault(base, value) != value:
            self.stems[base] = _CONFLICT

    def get(self, base, ending):
        value = self.exact.get(base + ending, self.stems.get(base))
        # A plain final stop preserves the declarative reading when there is
        # also a separate question. Other ambiguous endings stay unresolved.
        if value is _CONFLICT and ending == "." and base + ending not in self.exact:
            return self.exact.get(base, _CONFLICT)
        return value


class PhraseMatcher:
    """Index only enabled phrase sources, with explicit personal edits taking precedence."""

    def __init__(self, english, index, phrases, personal):
        self.english = english
        self.index = index
        self.bundled = _Forms()
        self.private = _Forms()
        self.overrides = set()
        self.disabled = set()
        self.suppressed = set()
        self.starts = set()
        known = set()
        for source, key in phrases:
            if len(key) > _LIMIT:
                continue
            text = _normalized(key, english)
            stem = text.rstrip(_END)
            loose = _utterance(source, stem, english)
            if loose:
                known.add(stem)
            # Never read the translation from the source file. A missing
            # active entry can mean its pack or built-in group was disabled.
            if key in index and key not in personal:
                self.bundled.add(text, index[key], loose)
            if english and (first := _FIRST_WORD.match(text)):
                self.starts.add(first[0])
        for key, target in personal.items():
            if target is None:
                self.disabled.add(key)
            elif key in index:
                self.overrides.add(key)
            if len(key) > _LIMIT:
                continue
            text = _normalized(key, english)
            stem = text.rstrip(_END)
            if stem not in known and not _known_compound(stem, known):
                continue
            if target is None:
                self.suppressed.add(stem)
            elif key in index:
                self.private.add(text, index[key])

    def _whole(self, base, ending, direct=None):
        if base in self.suppressed or not base or len(ending) > 3:
            return _CONFLICT
        value = self.private.get(base, ending)
        if value is None:
            if direct is not None:
                return direct
            value = self.bundled.get(base, ending)
        return _render(value, ending) if isinstance(value, str) else value

    def _joined(self, base, ending):
        # Prefer whole sentences (which can contain their own commas), then
        # try shorter clauses. Do not splice partial hits into model output.
        for delimiter in (_STOP, _SEPARATOR):
            parts = delimiter.split(base, maxsplit=4)
            if not 3 <= len(parts) <= 7:
                continue
            translated = []
            for clause, mark in zip(parts[::2], parts[1::2] + [ending]):
                clause = clause.strip()
                if clause not in self.bundled.stems and clause not in self.private.stems:
                    break
                value = self._whole(clause, mark)
                if value is _CONFLICT:
                    return None
                if value is None:
                    break
                translated.append(value)
            else:
                return "".join(translated)
        return None

    def match(self, key):
        """Return the translation and whether an English context rule is blocked."""
        direct = self.index.get(key)
        if key in self.disabled:
            return None, True
        if (len(key) > _LIMIT or key in self.overrides or
                (direct is not None and not self.private.stems and not self.suppressed)):
            return direct, False
        # ASCII word boundaries survive punctuation and contraction folding.
        # Skip most unmatched prose without normalizing or splitting the line.
        if (self.english and key.isascii() and (first := _FIRST_WORD.match(key))
                and first[0] not in self.starts):
            return direct, False
        text = _normalized(key, self.english)
        left = right = ""
        if len(text) > 2 and (pair := _QUOTES.get(text[0])) and text.endswith(pair[0]):
            if direct is not None:
                return direct, False
            text, left, right = text[1:-1].strip(), pair[1], pair[2]
        base = text.rstrip(_END)
        ending = text[len(base):]
        value = self._whole(base, ending, direct)
        if value is _CONFLICT:
            return None, True
        # A trailing full stop on a complete UI label is common in OCR.
        # Don't admit a short label as a clause or reinterpret a question.
        if (value is None and self.english and ending == "." and base.isalpha()
                and base not in self.disabled and base in self.bundled.exact
                and base in self.index):
            value = _render(self.index[base], ending)
        if value is None and _SEPARATOR.search(base):
            value = self._joined(base, ending)
        if value is not None:
            return left + value + right, False
        return None, False
