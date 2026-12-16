"""Combine just the installed source and target resource. Never perform I/O in a frame."""
from __future__ import annotations

import json
import logging
from pathlib import Path
import re

from .languages import DEFAULT_PAIR, validate_pair

COUNTS = {
    "en": 13109, "zh": 13001, "ja": 13074, "ko": 13001, "fr": 13069, "de": 13061, "es": 13018,
    "ru": 12958, "it": 13080, "pt": 13040, "nl": 13121, "pl": 13091, "uk": 13029, "tr": 13132,
    "id": 13067, "ms": 12827, "sv": 13128, "da": 13004, "no": 13125, "fi": 13134,
    "cs": 13085, "ro": 12989, "hu": 13005,
}

# The specialised English rules use adjacent evidence. A browser's menu labels
# must not decide the meaning of a bare ambiguous word elsewhere on screen.
_AMBIGUOUS = frozenset(
    "edge chrome safari word excel windows teams drive zoom outlook firefox apple opera brave "
    "office volume draft statement balance thread post pitch light match charge port spring "
    "channel table cookies stream order star address current date google microsoft chromium".split())
_BROWSER = re.compile(r"\b(?:chrome|microsoft\s*edge|google\s*chrome)\b", re.I)


PHRASE_COUNTS = {"en": 2243, "ja": 1797}


def _resource(folder, code):
    if code not in COUNTS:
        raise ValueError("未知的扩展词库。")
    with (folder / (code + ".json")).open("rb") as f:
        raw = f.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("扩展词库文件过大。")
    doc = json.loads(raw)
    if not isinstance(doc, dict) or doc.get("language") != code or doc.get("version") != 1:
        raise ValueError("扩展词库语言或版本不符。")
    terms = doc.get("terms")
    if (not isinstance(terms, dict) or len(terms) != COUNTS[code] or
            any(not isinstance(v, str) or not v or len(v) > 256 for v in terms.values())):
        raise ValueError("扩展词库内容不完整。")
    phrases = doc.get("to_zh", {})
    expected = PHRASE_COUNTS.get(code, 0)
    if (not isinstance(phrases, dict) or len(phrases) != expected or
            any(not isinstance(t, str) or not t.strip() or len(t) > 256
                for row in phrases.items() for t in row)):
        raise ValueError("短句词库内容不完整。")
    return terms, phrases


def read_table(folder, code):
    return _resource(folder, code)[0]


def aligned(pair, source, target):
    """Keep curated labels and skip conflicting translations for the same UI string."""
    candidates, conflicts = {}, set()
    for uid, text in source.items():
        value = target.get(uid)
        if not value:
            continue
        key = text.casefold() if pair[0] == "en" else text
        if pair == DEFAULT_PAIR and (key in _AMBIGUOUS or _BROWSER.search(key)):
            continue
        if key in candidates:
            prev = candidates[key]
            # New parallel phrases may reuse an existing label as a target.
            # Keep the original reading when that label is the source instead.
            if value != prev[1] and not prev[2] and not uid.startswith("p"):
                conflicts.add(key)
            continue
        candidates[key] = (text, value, uid.startswith("p"))
    return {text: value for key, (text, value, _) in candidates.items()
            if key not in conflicts and text != value}


class ActiveLexicon:
    def __init__(self, release):
        self.folder = (Path(release) / "_internal" if release else Path(__file__).resolve().parents[1]) / "lexicons"
        self._key = None
        self.error = ""
        self.entries = {}
        self.phrases = set()

    def select(self, pair, missing):
        pair = validate_pair(*pair)
        state = pair, frozenset(missing)
        if self._key == state:
            return self.entries
        self.entries, self.error, self.phrases = {}, "", set()
        self._key = state
        if any("lex_" + code in missing for code in pair):
            return self.entries
        try:
            source, phrases = _resource(self.folder, pair[0])
            target = read_table(self.folder, pair[1])
            self.entries = aligned(pair, source, target)
            if pair[1] == "zh" and phrases:
                # Apply Chinese-only readings after alignment. Other targets
                # still use the original multilingual identifiers.
                if pair == DEFAULT_PAIR:
                    keys = {s.casefold() for s in phrases}
                    self.entries = {s: t for s, t in self.entries.items() if s.casefold() not in keys}
                self.entries.update(phrases)
                self.phrases = {s for uid, s in source.items() if uid.startswith("p") and s in self.entries}
                self.phrases.update(phrases)
        except (OSError, ValueError, RecursionError) as error:
            self.error = "扩展词库未能载入，已使用基础词库和模型。请检查「语言资源」。"
            logging.getLogger(__name__).warning("Optional dictionary unavailable: %s", error)
        return self.entries

