"""Build aligned, independently removable offline language files from saved resources."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import tarfile
import unicodedata
import xml.etree.ElementTree as XML

from fetch_lexicons import CACHE, BUNDLES, ROOT, TRANS, RELEASE, LANGUAGES, PACKAGES
from everyday_parallel import ROWS, TOPICS, _BRANDS, _BRANDS_ZH


def clean(text):
    if not text or any(c in text for c in "{}<>|\n\r\ufffd") or re.search(r"%[a-z0-9]|\$\d", text):
        return ""
    text = re.sub(r"\s*[（(]&\w[)）]", "", text)
    text = re.sub(r"(?<!&)&(?=\w)", "", text).replace("&&", "&")
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    text = unicodedata.normalize("NFC", " ".join(text.split()))
    if not 1 <= len(text) <= 220 or not any(c.isalpha() for c in text):
        return ""
    return text


def chromium():
    result = {}
    for code in LANGUAGES:
        data = result[code] = {}
        for prefix in BUNDLES:
            table = XML.parse(CACHE / f"{prefix}-{code}.xtb").getroot()
            assert table.attrib["lang"] == TRANS.get(code, code)
            for part in table:
                if len(part) or part.tag != "translation":
                    continue
                phrase = clean(part.text)
                if phrase:
                    key = ("u" if prefix in ("browser", "web") else "a") + part.attrib["id"]
                    if key.startswith("a") and "u" + part.attrib["id"] in data:
                        continue
                    data[key] = phrase
    return result


def cldr(data, destination):
    license_bytes = None
    for package in PACKAGES:
        with tarfile.open(CACHE / (package + ".tgz"), "r|gz") as archive:
            for member in archive:
                if member.name == "package/LICENSE":
                    license_text = archive.extractfile(member).read()
                    assert b"Unicode" in license_text and b"Permission" in license_text
                    if license_bytes is not None and license_bytes != license_text:
                        raise ValueError("A CLDR package needs separate attribution")
                    license_bytes = license_text
                    if package not in ("cldr-units-full", "cldr-dates-full"):
                        (destination / (package + "-LICENSE.txt")).write_bytes(license_bytes)
                    continue
                parts = member.name.split("/")
                if len(parts) != 4 or not member.isfile() or parts[0] != 'package':
                    continue
                code, category = parts[2], Path(parts[3]).stem
                if code not in data or category not in ("territories", "languages", "currencies", "annotations",
                                                        "units", "dateFields", "ca-gregorian", "timeZoneNames"):
                    continue
                doc = json.load(archive.extractfile(member))
                if category == "units":
                    for key, unit in doc["main"][code]["units"]["long"].items():
                        if "displayName" in unit and "-" in key:
                            data[code]["q" + key] = clean(unit["displayName"])
                elif category == "ca-gregorian":
                    calendar = doc["main"][code]["dates"]["calendars"]["gregorian"]
                    for item in ("months", "days", "quarters"):
                        for key, value in calendar[item]["stand-alone"]["wide"].items():
                            data[code]["d" + item + key] = clean(value)
                elif category == "dateFields":
                    for period, row in doc["main"][code]["dates"]["fields"].items():
                        if "-" not in period:
                            for suffix, value in row.items():
                                if suffix.startswith("relative-type-"):
                                    data[code]["d" + period + suffix[13:]] = clean(value)
                elif category == "timeZoneNames":
                    zones = doc["main"][code]["dates"]["timeZoneNames"]["metazone"]
                    for key, row in zones.items():
                        for kind, value in row.get("long", {}).items():
                            data[code]["z" + key + kind] = clean(value)
                elif category == "annotations":
                    for emoji, row in doc["annotations"]["annotations"].items():
                        # Single pictograms for activities, transport, nature, objects and food.
                        key = emoji.strip("\ufe0f")
                        if (len(key) == 1 and (0x1f300 <= ord(key) <= 0x1f5ff or
                                0x1f680 <= ord(key) <= 0x1f6ff or 0x1f940 <= ord(key) <= 0x1f9ff)
                                and row.get("tts")):
                            data[code]["n" + str(ord(key))] = clean(row["tts"][0])
                        elif (len(key) == 1 and (0x2600 <= ord(key) <= 0x27bf or
                              0x1f600 <= ord(key) <= 0x1f64f or 0x1fa70 <= ord(key) <= 0x1faff)
                              and row.get("tts")):
                            data[code]["e" + str(ord(key))] = clean(row["tts"][0])
                elif category == "currencies":
                    for key, row in doc["main"][code]["numbers"]["currencies"].items():
                        if re.fullmatch("[A-Z]{3}", key) and key not in ("XXX", "XTS"):
                            data[code]["m" + key] = clean(row.get("displayName"))
                else:
                    for key, text in doc["main"][code]["localeDisplayNames"][category].items():
                        if re.fullmatch(r"[A-Za-z]{2,3}|\d{3}", key) and key not in ("ZZ", "XA", "XB", "und", "zxx"):
                            data[code][category[0] + key] = clean(text)


def build():
    output = ROOT / "lexicons"
    output.mkdir(exist_ok=True)
    docs = output / "notices"
    docs.mkdir(exist_ok=True)
    data = chromium()
    cldr(data, docs)
    counts = Counter(k for table in data.values() for k, v in table.items() if v)
    english = data["en"]
    # Use aligned IDs, never row order or an on-the-fly pivot language.
    valid = {k for k, v in english.items() if counts[k] >= 2 and v and len(v) >= 2 and
             not re.fullmatch(r"[A-Z]{1,3}|YYYY|[0-9./ -]+", v) and
             not v.startswith(("http:", "https:", "chrome:"))}
    assert set(ROWS) == set(data)
    topics = {"apps": {code: _BRANDS_ZH if code == "zh" else _BRANDS for code in data}, **TOPICS}
    for topic, phrases in topics.items():
        assert set(phrases) == set(data), topic
        for code, line in phrases.items():
            parts = line.split("|")
            assert len(parts) == 20 and all(clean(v) == v for v in parts), (topic, code, len(parts))
    report = {}
    for code, table in data.items():
        phrases = ROWS[code].split("|")
        assert len(phrases) == 33 and all(phrases)
        clean_table = {f"p{i:02d}": text for i, text in enumerate(phrases)}
        # A few existing browser UI entries preserve a Latin product name on
        # both sides. Give these intentionally localised names precedence.
        clean_table.update((f"papps{i:02d}", v) for i, v in enumerate(topics["apps"][code].split("|")))
        clean_table.update((k, table[k]) for k in sorted(valid) if k[0] in "lmntu" and table.get(k))
        # Retain original mappings. A new term already present in one language
        # can still pair with another language, but cannot displace an existing
        # source translation with a different sense in the same language.
        # Different foreign phrases can legitimately share one Chinese label
        # (e.g. a task and a quest). Keep the aligned IDs on the target side.
        for topic, lines in TOPICS.items():
            for i, v in enumerate(lines[code].split("|")):
                clean_table[f"p{topic}{i:02d}"] = v
        normalize = str.casefold if code == "en" else str
        seen = set(map(normalize, clean_table.values()))
        for k in sorted(valid):
            if k[0] in "adeqz" and table.get(k) and normalize(table[k]) not in seen:
                clean_table[k] = table[k]
                seen.add(normalize(table[k]))
        report[code] = dict(total=len(clean_table), unique=len(set(clean_table.values())),
                            sections=Counter(k[0] for k in clean_table))
        assert len(clean_table) >= 8000 and len(clean_table) < 20000, report[code]
        payload = json.dumps(dict(version=1, language=code, terms=clean_table),
                             ensure_ascii=False, separators=(",", ":"))
        (output / (code + ".json")).write_bytes(payload.encode("utf8"))
    from prepare_phrases import prepare
    for code, count in prepare(output).items():
        report[code]["to_zh"] = count
        report[code]["total"] += count
    (docs / "CHROMIUM-LICENSE.txt").write_bytes((CACHE / "CHROMIUM-LICENSE").read_bytes())
    sources = {"cldr": RELEASE, "cldr_packages": PACKAGES,
               "cldr_license": "cldr-annotations-full-LICENSE.txt (identical in all five packages)",
               "cldr_url": "https://registry.npmjs.org/{package}/-/{package}-" + RELEASE + ".tgz",
               "chromium_url": "https://chromium.googlesource.com/chromium/src/+/main/",
               "original_parallel_phrases": 33 + len(topics) * 20,
               "chromium_files": BUNDLES, "locales": TRANS,
               "source_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                 for p in sorted(CACHE.iterdir()) if p.suffix in (".xtb", ".tgz")}}
    (docs / "sources.json").write_text(json.dumps(sources, indent=2), encoding="utf8")
    (ROOT / "artifacts").mkdir(exist_ok=True)
    (ROOT / "artifacts/AB-dictionary.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    print({k: v["total"] for k, v in report.items()})
    print("Total", sum(v['total'] for v in report.values()), "Unique", sum(v['unique'] for v in report.values()))


if __name__ == "__main__":
    build()

