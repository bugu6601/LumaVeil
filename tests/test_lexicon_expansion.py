"""Check directed translation coverage, not just the number of source records."""
import json
from pathlib import Path

import pytest

from linguaglass.languages import LANGUAGES
from linguaglass.lexicons import aligned, read_table
from scripts.everyday_parallel import TOPICS


FOLDER = Path(__file__).resolve().parents[1] / "lexicons"


@pytest.fixture(scope="module")
def tables():
    return {code: read_table(FOLDER, code) for code in LANGUAGES}


def previous(table):
    # Reconstruct the original categories without depending on a local backup.
    return {uid: value for uid, value in table.items()
            if uid[0] in "lmntu" or (uid[0] == "p" and uid[1:].isdigit())}


@pytest.mark.parametrize("code", [code for code in LANGUAGES if code != "zh"])
def test_new_meaningful_coverage_in_every_chinese_direction(tables, code):
    old = aligned((code, "zh"), previous(tables[code]), previous(tables["zh"]))
    new = aligned((code, "zh"), tables[code], tables["zh"])
    assert old.keys() <= new.keys()
    assert len(new) - len(old) >= 1200
    if code != "en":  # en->zh uses the specialised browser context rules
        assert new["Google Chrome"] == "谷歌浏览器"
        assert new["Microsoft Edge"] == "微软 Edge 浏览器"
    assert new["Mozilla Firefox"] == "火狐浏览器"
    for topic, lines in TOPICS.items():
        pairs = list(zip(lines[code].split("|"), lines["zh"].split("|"), strict=True))
        assert len(pairs) == 20
        # Existing context-specific menu spellings take priority if duplicated.
        assert sum(new.get(source) == target for source, target in pairs) >= 16, topic


def test_spot_check_localised_meanings(tables):
    for code, source, target in (
        ("ja", "ニューゲーム", "新游戏"),
        ("ko", "게임 불러오기", "读取存档"),
        ("es", "Misión secundaria", "支线任务"),
        ("de", "Als Administrator ausführen", "以管理员身份运行"),
        ("fr", "Tu me manques", "我想你了"),
        ("ru", "Посадочный талон", "登机牌"),
        ("hu", "Fizethetek kártyával?", "可以刷卡吗？"),
    ):
        assert aligned((code, "zh"), tables[code], tables["zh"])[source] == target


def test_distribution_documents_new_sources_and_existing_license_text():
    notices = FOLDER / "notices"
    sources = json.loads((notices / "sources.json").read_text("utf-8"))
    for name in ("cldr-dates-full", "cldr-units-full"):
        assert name in sources["cldr_packages"]
        assert len(sources["source_sha256"][name + ".tgz"]) == 64
    for group in ("accessibility", "ui"):
        for code in LANGUAGES:
            assert len(sources["source_sha256"][f"{group}-{code}.xtb"]) == 64
    assert "Unicode" in (notices / "cldr-annotations-full-LICENSE.txt").read_text("utf-8")
