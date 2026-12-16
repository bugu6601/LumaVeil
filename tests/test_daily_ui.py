"""Local daily dictionary and H-profile migration, using only disposable settings."""
from dataclasses import replace
import json
from pathlib import Path
import shutil
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QWidget

from linguaglass import glossary as g
from linguaglass.appearance import stylesheet
from linguaglass.languages import DEFAULT_PAIR


@pytest.fixture
def create_page(tmp_path):
    windows = []

    def create(raw=None):
        w = QWidget()
        windows.append(w)
        w.settings = QSettings(str(tmp_path / "daily.ini"), QSettings.IniFormat)
        if raw is not None:
            w.settings.setValue(g._LEGACY_KEY, raw)
            w.settings.sync()
        w.language_pair = DEFAULT_PAIR
        w.refresh_glossary = Mock()
        w.history = g.TranslationHistory(w)
        w.glossary_page = p = g.GlossaryPage(w, QWidget())
        p.confirm = Mock(return_value=True)
        return p

    yield create
    for window in windows:
        window.close()
        window.deleteLater()


def legacy(terms, *, daily=None):
    # Real H/J payload shape. The new encoder never includes packaged text.
    data = {"version": 1, "terms": [
        {"from": t.pair[0], "to": t.pair[1], "source": t.source, "target": t.target,
         "enabled": t.enabled, "builtin": t.builtin} for t in terms
    ]}
    if daily is not None:
        data["daily_enabled"] = daily
    return json.dumps(data, ensure_ascii=False)


def test_h_profile_merges_daily_once_with_user_priority(create_page):
    disabled_title = replace(next(iter(g.GAME_TERMS.values())), enabled=False)
    user = g.Term(DEFAULT_PAIR, "GOOGLE  CHROME", "我的浏览器")
    disabled_user = g.Term(DEFAULT_PAIR, "Microsoft Edge", "自定义停用", enabled=False)
    p = create_page(legacy([user, disabled_user, disabled_title]))
    assert p.daily_switch.isChecked()
    assert p.terms == {user.key: user, disabled_user.key: disabled_user}
    assert p.model.rowCount() == 2 and p.reset_action.isVisible()
    assert "Minecraft" not in p.entries(DEFAULT_PAIR)
    assert "Microsoft Edge" not in p.entries(DEFAULT_PAIR)
    assert "Google Chrome" not in p.entries(DEFAULT_PAIR)
    assert p.entries(DEFAULT_PAIR)["GOOGLE  CHROME"] == "我的浏览器"
    assert "Google Drive" in p.entries(DEFAULT_PAIR)
    raw = p.owner.settings.value(g._KEY)
    assert json.loads(raw)["version"] == 2 and disabled_title.source not in raw
    assert "Google Drive" not in raw
    p2 = create_page()
    assert p2.terms == p.terms
    assert "Minecraft" not in p2.entries(DEFAULT_PAIR)
    assert disabled_title.source not in p2.entries(DEFAULT_PAIR)
    p2.reset_action.trigger()
    assert "Minecraft" in p2.entries(DEFAULT_PAIR)
    assert disabled_title.source in p2.entries(DEFAULT_PAIR)
    assert p2.terms == p.terms and not p2.reset_action.isVisible()


def test_j_compatible_snapshot_is_not_overwritten_by_k_edits(create_page):
    user = g.Term(DEFAULT_PAIR, "My nickname", "旧版昵称", enabled=False)
    raw = legacy([*g.BUILTINS.values(), user], daily=True)
    p = create_page(raw)
    settings = p.owner.settings
    old = settings.value("glossary/v1", type=str)
    assert json.loads(old)["version"] == 1 and "daily_enabled" not in json.loads(old)
    assert g.decode_terms(old) == {user.key: user}
    assert "Google Chrome" not in old and "古墓丽影" not in old
    assert p.commit({})
    assert settings.value("glossary/v1", type=str) == old
    assert json.loads(settings.value("glossary/v2", type=str))["terms"] == []
    assert not create_page().terms


def test_migration_removes_legacy_default_only_snapshot(create_page):
    p = create_page(legacy(g.BUILTINS.values(), daily=False))
    assert not p.owner.settings.contains("glossary/v1")
    assert not p.terms and "Google Drive" not in p.entries(DEFAULT_PAIR)
    assert not create_page().daily_enabled
    assert "Google Drive" not in p.owner.settings.value("glossary/v2")


def test_failed_migration_leaves_v1_intact(create_page, monkeypatch):
    raw = legacy(g.BUILTINS.values(), daily=True)
    monkeypatch.setattr(g, "_write", Mock(side_effect=OSError("no permissions")))
    p = create_page(raw)
    assert not p.owner.settings.contains("glossary/v2")
    assert p.owner.settings.value("glossary/v1") == raw
    assert "写入" in p.term_note.text()


def test_removing_resource_after_revisiting_j_clears_only_j_bundled_rows(create_page):
    p = create_page(legacy(g.BUILTINS.values(), daily=True))
    own = g.Term(DEFAULT_PAIR, "My term", "新版")
    assert p.commit({own.key: own})
    j_term = replace(own, target="旧版")
    p.owner.settings.setValue(g._LEGACY_KEY, legacy([j_term, *g.BUILTINS.values()], daily=True))
    p.owner.missing_resources = {"daily", "game"}
    p.reload_builtins()
    assert p.terms == {own.key: own} and p.entries(DEFAULT_PAIR) == {"My term": "新版"}
    old = p.owner.settings.value(g._LEGACY_KEY)
    assert g.decode_terms(old) == {j_term.key: j_term} and "Google Chrome" not in old
    assert create_page().terms == {own.key: own}


def test_j_profile_preserves_disabled_and_deleted_even_without_pack_files(create_page, tmp_path):
    title = g.Term(DEFAULT_PAIR, "Tomb Raider", "我的标题")
    disabled = replace(g.DAILY_TERMS[(DEFAULT_PAIR, "google chrome")], enabled=False)
    original = legacy([title, disabled, *[t for t in g.BUILTINS.values()
                                         if t.key not in (title.key, disabled.key)
                                         and t.source != "Minecraft"]], daily=True)
    try:
        g.reload_builtins(tmp_path)
        assert not g.BUILTINS
        p = create_page(original)
        p.owner.pack_root = tmp_path
        assert p.terms == {title.key: title}
        assert not p.daily_switch.isEnabled() and "未安装" in p.term_note.text()
        raw = p.owner.settings.value(g._KEY)
        assert "Google Chrome" not in raw and "Shadow of the Tomb Raider" not in raw
        assert len(json.loads(raw)["terms"]) == 1
        assert len(json.loads(raw)["disabled"]) == len(json.loads(raw)["deleted"]) == 1
        p.set_extensions(DEFAULT_PAIR, {"Google Chrome": "不可回流", "Minecraft": "不可回流"})
        assert p.entries(DEFAULT_PAIR) == {"Tomb Raider": "我的标题"}
        folder = tmp_path / "_internal" / "lexicons"
        folder.mkdir(parents=True)
        for file in ("game.json", "daily.json"):
            shutil.copyfile(Path(__file__).resolve().parents[1] / "lexicons" / file, folder / file)
        p.reload_builtins()
        assert p.daily_switch.isEnabled() and p.daily_switch.isChecked()
        assert p.entries(DEFAULT_PAIR)["Tomb Raider"] == "我的标题"
        assert p.entries(DEFAULT_PAIR)["Minecraft"] == "我的世界"
        assert "Google Chrome" not in p.entries(DEFAULT_PAIR)
        assert p.model.rowCount() == 1
        p.table.selectRow(0)
        p.delete_button.click()
        assert p.entries(DEFAULT_PAIR)["Tomb Raider"] == "古墓丽影"
        assert not p.model.rowCount() and not create_page().terms
    finally:
        g.reload_builtins()


def test_daily_toggle_does_not_change_personal_vocabulary_or_exports(create_page, tmp_path, monkeypatch):
    filename = tmp_path / "daily.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(filename), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(filename), ""))
    p = create_page()
    assert not p.model.rowCount() and not p.reset_action.isVisible()
    assert p.pairs.count() == 1 and not hasattr(p, "category")
    assert not any("删除" in a.text() or "恢复" in a.text() for a in p.more_button.menu().actions())
    personal = g.Term(DEFAULT_PAIR, "Google Chrome", "我的浏览器")
    p.commit({personal.key: personal})
    p.daily_switch.click()
    assert "Google Drive" not in p.entries(DEFAULT_PAIR)
    assert p.entries(DEFAULT_PAIR)["Google Chrome"] == personal.target
    assert p.entries(DEFAULT_PAIR)["Tomb Raider"] == "古墓丽影"
    assert p.model.rowCount() == 1 and p.model.index(0, 3).data() == "已启用"
    p.export_terms()
    exported = json.loads(filename.read_text(encoding="utf8"))
    assert len(exported["terms"]) == 1 and "daily_enabled" not in exported
    q = create_page()
    assert not q.daily_switch.isChecked()
    q.daily_switch.click()
    q.commit({})
    assert q.entries(DEFAULT_PAIR)["Google Chrome"] == g.DAILY["Google Chrome"]
    q.import_terms()
    assert q.daily_enabled and q.terms == {personal.key: personal}
    assert q.entries(DEFAULT_PAIR)["Google Chrome"] == personal.target
    assert q.entries(DEFAULT_PAIR)["Google Drive"] == g.DAILY["Google Drive"]


def test_import_old_backup_ignores_defaults_and_switch(create_page, tmp_path, monkeypatch):
    filename = tmp_path / "old.json"
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(filename), ""))
    info = Mock()
    monkeypatch.setattr(QMessageBox, "information", info)
    p = create_page()
    personal = g.Term(("en", "fr"), "News", "Actualités")
    old = [*g.BUILTINS.values(), g.Term(DEFAULT_PAIR, "Historic bundled title", "旧标题", builtin=True)]
    filename.write_text(legacy([*old, personal], daily=False), encoding="utf8")
    p.import_terms()
    assert p.terms == {personal.key: personal} and p.daily_switch.isChecked()
    assert p.pairs.count() == 2 and p.pairs.itemData(1) == personal.pair
    filename.write_text(legacy(old, daily=False), encoding="utf8")
    p.import_terms()
    info.assert_called_once()
    assert p.terms == {personal.key: personal} and p.daily_switch.isChecked()


def test_j_reset_exclusions_is_optional_and_keeps_customized_disabled_rows(create_page):
    disabled = replace(g.DAILY_TERMS[(DEFAULT_PAIR, "google chrome")], enabled=False)
    custom = g.Term(DEFAULT_PAIR, "Tomb Raider", "我的标题", enabled=False)
    p = create_page(legacy([custom, disabled], daily=False))
    assert not p.daily_switch.isChecked()
    p.confirm.return_value = False
    p.reset_action.trigger()
    assert "Minecraft" not in p.entries(DEFAULT_PAIR) and p.reset_action.isVisible()
    p.confirm.return_value = True
    p.reset_action.trigger()
    assert "Minecraft" in p.entries(DEFAULT_PAIR) and not p.daily_enabled
    assert "Tomb Raider" not in p.entries(DEFAULT_PAIR)
    p.daily_switch.click()
    assert "Google Chrome" in p.entries(DEFAULT_PAIR)
    assert p.terms == {custom.key: custom}


@pytest.mark.parametrize("flag", [None, 1, "false", []])
def test_reject_invalid_switch_without_overwriting_profile(create_page, flag):
    raw = json.dumps({"version": 1, "daily_enabled": flag, "terms": []})
    p = create_page(raw)
    assert p.read_error and p.daily_switch.isChecked()
    p.confirm.return_value = False
    p.daily_switch.click()
    assert p.daily_switch.isChecked()
    assert p.owner.settings.value(g._LEGACY_KEY) == raw
    assert not p.owner.settings.contains(g._KEY)


@pytest.mark.parametrize("dark", [True, False])
def test_small_and_large_screens_keep_filters_inside_viewport(create_page, dark):
    p = create_page()
    p.owner.setStyleSheet(stylesheet(dark))
    p.owner.show()
    p.show()
    for width in (272, 445, 920, 360):
        p.resize(width, 380)
        p.table.selectAll()
        QApplication.processEvents()
        assert not p.widget(0).horizontalScrollBar().isVisible()
        assert not p.search.isVisible() and not p.pairs.isVisible()
        assert p.empty_state.isVisible() and not p.table.isVisible()
        assert "个人词条" in p.empty_title.text()
        assert p.empty_hint.width() <= p.widget(0).viewport().width()
        assert p.daily_switch.geometry().right() < p.more_button.geometry().left()
    personal = g.Term(DEFAULT_PAIR, "Term", "词条")
    assert p.commit({personal.key: personal})
    for width in (272, 445, 920, 360):
        p.resize(width, 430)
        p.table.selectAll()
        QApplication.processEvents()
        assert p.search.isVisible() and p.pairs.isVisible()
        assert p.search.width() > 40 and p.pairs.width() > 90
        assert not p.widget(0).horizontalScrollBar().isVisible()
        assert not p.empty_state.isVisible() and p.table.isVisible()
