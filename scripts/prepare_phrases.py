"""Build Chinese-only phrase sections without changing the multilingual alignment."""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from linguaglass.glossary import builtin_group
from linguaglass.lexicons import aligned


def read_phrases(code, source, zh):
    pair = (code, "zh")
    def key(text):
        text = " ".join(text.split())
        return text.casefold() if code == "en" else text
    original = {key(s): t for s, t in aligned(pair, source, zh).items()}
    phrases, added = {}, set()
    path = ROOT / f"scripts/phrases_{code}.tsv"
    for index, line in enumerate(path.read_text("utf-8-sig").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        left, right = line.split("\t")
        if any(not s or len(s) > 256 or s != " ".join(s.split()) or
               any(c in s for c in "{}<>\0") for s in (left, right)) or left == right:
            raise ValueError(f"{path.name}:{index} invalid text {line!r}")
        normalized = key(left)
        # A Chromium confirmation button and CLDR emoji descriptions have
        # unrelated meanings in ordinary dialogue. Prefer the reviewed reading.
        override = ((code == "en" and normalized == "i'm in" and original.get(normalized) == "保存")
                    or (code == "ja" and left in {"どうしよう", "眠い", "疲れた", "我慢", "祈り",
                                                    "笑顔", "寝る", "びっくり", "ぽかーん", "しらけた"}))
        if builtin_group((pair, normalized)) or (normalized in original and not override) or normalized in added:
            raise ValueError(f"{path.name}:{index} duplicate key {left!r} ({original.get(normalized)})")
        added.add(normalized)
        phrases[left] = right
    return phrases


def prepare(folder, check=False):
    zh = json.loads((folder / "zh.json").read_bytes())["terms"]
    loaded = {}
    for code in ("en", "ja"):
        path = folder / (code + ".json")
        doc = json.loads(path.read_bytes())
        doc["to_zh"] = read_phrases(code, doc["terms"], zh)
        loaded[code] = doc
    for code, doc in loaded.items():
        path = folder / (code + ".json")
        data = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf8")
        if check:
            if path.read_bytes() != data:
                raise ValueError(f"Stale resource: {path.name}")
        else:
            path.write_bytes(data)
    return {k: len(v["to_zh"]) for k, v in loaded.items()}


if __name__ == "__main__":
    print(prepare(ROOT / "lexicons", "--check" in sys.argv))

