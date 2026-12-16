"""The real data files are read only. No personal settings, network or desktop."""
import json
from itertools import permutations
from pathlib import Path

from PySide6.QtCore import QSettings
import pytest

from linguaglass import app
from linguaglass.daily import DAILY
from linguaglass.devices import Inventory
from linguaglass.languages import DEFAULT_PAIR, LANGUAGES
from linguaglass.lexicons import ActiveLexicon, COUNTS, read_table, aligned

ROOT = Path(__file__).resolve().parents[1]


def test_real_language_data_and_all_directions():
    assert set(COUNTS) == set(LANGUAGES)
    tables = {name: read_table(ROOT / "lexicons", name) for name in LANGUAGES}
    for lang, table in tables.items():
        assert len(table) >= 10000
        assert all(not any(c in v for c in "{}<>\r\n\0") for v in table.values())
    for a, b in permutations(tables, 2):
        result = aligned((a, b), tables[a], tables[b])
        assert len(result) > 5000, (a, b, len(result))
        assert " ".join(tables[a]["p00"].split()) == tables[a]["p00"]
        if tables[a]["p00"] != tables[b]["p00"]:
            assert result[tables[a]["p00"]] == tables[b]["p00"]
    assert set(p.name for p in (ROOT / "lexicons/notices").glob("*")) >= {
        "CHROMIUM-LICENSE.txt", "cldr-numbers-full-LICENSE.txt", "sources.json"}


def test_no_cross_direction_or_ambiguous_words_and_correct_meaning():
    bank = ActiveLexicon(None)
    eng = bank.select(DEFAULT_PAIR, set())
    assert eng["Japan"] == "日本" and eng["Manage search engines"] == "管理搜索引擎"
    assert eng["Hello"] == "你好"
    assert not {"Edge", "Chrome", "GoogleChrome", "Volume", "Light", "Chrome settings"} & eng.keys()
    assert bank.select(DEFAULT_PAIR, {"lex_ja"})["Hello"] == "你好"
    assert not bank.select(("ja","zh"), {"lex_ja"})
    assert not bank.select(("fr","zh"), {"lex_zh"})
    assert bank.select(("ja","zh"), set())["ありがとう"] == "谢谢"
    assert bank.select(("de","fr"), set())["Danke"] == "Merci"
    assert bank.select(("zh","es"), set())["谢谢"] == "Gracias"
    assert bank.select(("en","zh"), set())["Thank you"] == "谢谢"
    assert not aligned(DEFAULT_PAIR, {"u1":"Open here", "u2":"OPEN here"}, {"u1":"甲", "u2":"乙"})


@pytest.mark.parametrize("data", [b"bad data", b"[]", b'{"language":"en","version":1,"terms":{}}'])
def test_invalid_file_falls_back(tmp_path, data):
    bank = ActiveLexicon(tmp_path)
    bank.folder.mkdir(parents=True)
    (bank.folder / "en.json").write_bytes(data)
    assert not bank.select(DEFAULT_PAIR, set()) and bank.error


def test_real_window_correct_override_then_remove_and_restore_resource(tmp_path):
    settings = QSettings(str(tmp_path / "profile.ini"), QSettings.IniFormat)
    w = app.MainWindow(settings=settings, inventory=Inventory(), register_hotkeys=False, auto_tune=False)
    try:
        page = w.glossary_page
        assert w.match_font_switch.isChecked() and w.overlay.match_font
        assert page.entries(DEFAULT_PAIR)["Manage search engines"] == "管理搜索引擎"
        assert len(page.extended) >= 10000
        assert not page.terms and not page.model.rowCount()
        page.search.setText("Manage search engines")
        assert not page.model.rowCount()
        w.history.append_entry("Manage search engines", "管理搜索引擎", DEFAULT_PAIR)
        page.correct(w.history.document().lastBlock().userData().term)
        page.editor.target_edit.setText("我的搜索引擎管理")
        page.editor.save_button.click()
        assert page.entries(DEFAULT_PAIR)["Manage search engines"] == "我的搜索引擎管理"
        assert page.model.rowCount() == 1 and len(page.terms) == 1
        w.resources_changed({"lex_zh"})
        assert not page.extended and w.language_pair == DEFAULT_PAIR
        assert page.entries(DEFAULT_PAIR)["Manage search engines"] == "我的搜索引擎管理"
        assert page.entries(DEFAULT_PAIR)["Google Chrome"] == DAILY["Google Chrome"]
        assert "Japan" not in page.entries(DEFAULT_PAIR)
        w.resources_changed(set())
        assert page.entries(DEFAULT_PAIR)["Japan"] == "日本"
        assert page.entries(DEFAULT_PAIR)["Manage search engines"] == "我的搜索引擎管理"
        raw = settings.value("glossary/v2", type=str)
        assert not settings.contains("glossary/v1")
        assert len(json.loads(raw)["terms"]) == 1 and '"Japan"' not in raw
        assert "Google Chrome" not in raw and "Tomb Raider" not in raw
        assert page.commit({})
        assert page.entries(DEFAULT_PAIR)["Manage search engines"] == "管理搜索引擎"
        assert w.history.toPlainText().endswith("管理搜索引擎")
        assert not page.model.rowCount()
        w._set_languages("ja","zh")
        assert page.entries(("ja","zh"))["こんにちは"] == "你好"
        assert page.pairs.count() == 1 and page.model.rowCount() == 0
        assert set(w.pipeline._glossaries) == {("ja","zh")}
        assert not w.pipeline._english_context
        w._set_languages("en","zh")
        page.daily_switch.click()
        assert "Default browser" not in page.entries(DEFAULT_PAIR)
        assert "Google Chrome" not in page.entries(DEFAULT_PAIR)
        assert page.entries(DEFAULT_PAIR)["Japan"] == "日本"
        assert set(w.pipeline._glossaries) == {DEFAULT_PAIR}
    finally:
        w.close()

