"""Integrated term, navigation and resizing checks using a disposable profile."""
import json
from pathlib import Path

import pytest
from PySide6.QtCore import QSettings, QPoint
from PySide6.QtWidgets import QApplication

from linguaglass.app import MainWindow
from linguaglass.devices import Inventory
from linguaglass.displays import DisplayMixin
from linguaglass.glossary import Term
from linguaglass.lexicons import PHRASE_COUNTS
from scripts.prepare_phrases import prepare
from scripts.verify_phrase_match import variant

EN = "en", "zh"
JA = "ja", "zh"
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def window(tmp_path, monkeypatch):
    if QApplication.platformName() == "offscreen":
        # The virtual monitor has no Windows device name. Avoid losing the
        # requested test window size to the display-loss recovery timer.
        rect = QApplication.primaryScreen().geometry().getRect()
        monkeypatch.setattr(DisplayMixin, "physical_rect", lambda self: rect)
    prefs = QSettings(str(tmp_path / "L.ini"), QSettings.IniFormat)
    w = MainWindow(inventory=Inventory(), settings=prefs, auto_tune=False, register_hotkeys=False)
    w.show()
    QApplication.processEvents()
    # Qt's virtual desktop can fit the new window to its 800 px screen
    # while it is first shown. Simulate an explicit desktop resize afterwards.
    w.resize(1150, 780)
    QApplication.processEvents()
    try:
        yield w
    finally:
        w.close()


def test_resources_match_all_reviewed_sources_and_ocr_variants(window):
    assert prepare(ROOT / "lexicons", check=True) == PHRASE_COUNTS
    w = window
    for pair in (EN, JA):
        w._set_languages(*pair)
        table = json.loads((ROOT / f"lexicons/{pair[0]}.json").read_bytes())["to_zh"]
        lookup = w.pipeline._glossaries[pair]
        for source, target in table.items():
            assert lookup(source) == target, source
            actual = lookup(variant(source, pair[0]))
            assert actual and actual.rstrip("。？！…") == target.rstrip("。？！…"), (source, actual)
        assert not w.glossary_page.terms and not w.glossary_page.model.rowCount()


def test_chinese_only_readings_and_user_priority(window):
    w = window
    page = w.glossary_page
    for context in (False, True):
        w.context_switch.setChecked(context)
        english = w.pipeline._glossaries[EN]
        assert english("I’m in!") == "算我一个！"
        assert english("It's on me.") == "这次我请。"
        assert english("Keep me in the loop.") == "有新情况记得告诉我。"
        assert english("Piece of cake!") == "小菜一碟！"
    custom = Term(EN, "I'm in", "带我一个")
    assert page.commit({custom.key: custom})
    assert w.pipeline._glossaries[EN]("I’m in!") == "带我一个！"
    w.resources_changed({"lex_en"})
    assert w.pipeline._glossaries[EN]("I'm in") == "带我一个"
    assert not w.pipeline._glossaries[EN]("Keep me in the loop.")
    w.resources_changed(set())
    assert page.commit({})
    assert w.pipeline._glossaries[EN]("I'm in") == "算我一个"
    w._set_languages(*JA)
    japanese = w.pipeline._glossaries[JA]
    assert japanese("大丈夫。") == "没事。"
    assert japanese("大丈夫?") == "你还好吗？"
    assert japanese("どうしよう？") == "怎么办？"
    assert japanese("お 疲れ 様 です。") == "辛苦了。"
    assert japanese("初めまして。よろしく お願いします！") == "初次见面。请多关照！"
    w.resources_changed({"lex_ja"})
    assert not w.lexicon.phrases and JA not in w.pipeline._glossaries
    w.resources_changed(set())
    w._set_languages("ja", "en")
    assert not w.lexicon.phrases
    assert w.pipeline._glossaries[("ja","en")]("どうしよう") != "怎么办"
    w._set_languages(*EN)
    assert not page.model.rowCount()


def test_sidebar_search_jump_and_clear(window):
    w = window
    for src, target, pair in [("I'm in", "算我一个", EN), ("お疲れ様です", "辛苦了", JA),
                              ("You can count on me", "你可以放心交给我", EN)]:
        w.history.append_entry(src, target, pair)
    # A narrow window hides recent history until the sidebar is opened.
    w.resize(820, 640)
    assert w._narrow and w.recent_panel.isHidden()
    w.sidebar_toggle.click()
    assert w.recent_panel.isVisible()
    w.recent_items[1].click()
    assert w.pages.currentIndex() == 1 and w.navigation.button(1).isChecked()
    assert w.history.textCursor().block().userData().term.pair == JA
    w.history_search.setText("我")
    assert w.history.textCursor().blockNumber() == 0
    w.history_next.click()
    assert w.history.textCursor().blockNumber() == 2
    w.history_search.returnPressed.emit()
    assert w.history.textCursor().blockNumber() == 0
    w.history_search.setText("missing record")
    assert w.history_hint.text() == "未找到"
    w.history_clear.click()
    assert w.history.document().isEmpty() and w.recent_panel.isHidden()
    assert not any(b.toolTip() or b.text() for b in w.recent_items)
    w.navigation.button(0).click()
    assert w.page_title.text() == "实时翻译"


def test_responsive_and_collapsible_controls(window):
    w = window
    w.sidebar_toggle.click()
    assert w.settings.value("ui/sidebar_collapsed", type=bool)
    assert w.sidebar.width() < 80 and all(not button.text() for button in w.navigation.buttons())
    w.sidebar_toggle.click()
    assert w.sidebar.width() > 200
    for n in range(9):
        w.history.append_entry(f"Line {n}", str(n), EN)
    w.refresh_recent()
    for width, height in [(835,620), (640,550), (485,590), (360,500), (360,320), (1150,780)]:
        w.resize(width, height)
        for _ in range(4):
            QApplication.processEvents()
        assert w.workspace.horizontalScrollBar().maximum() == 0
        assert w.workspace.verticalScrollBar().maximum() == 0
        for item in (w.start_button, w.placement_combo, w.source_combo, w.target_combo,
                     w.screen_combo, w.theme_combo, w.full_button, w.custom_button, w.select_button):
            assert item.isVisible() and item.width() > 12 and item.height() > 12
            assert w.rect().contains(item.mapTo(w, QPoint(0, 0)))
            assert w.rect().contains(item.mapTo(w, item.rect().bottomRight()))
        assert w.region_label.width() > 60
    w.theme_combo.setCurrentIndex(1)
    assert w.dark_theme and not w.navigation.button(1).icon().isNull()
    w.theme_combo.setCurrentIndex(0)
    assert not w.dark_theme
    w.running = True
    w.refresh_live()
    assert not w.hero_title.isVisible() and w.preview.isVisible() and w.hide_button.isVisible()
    w.navigation.button(2).click()
    assert w.quick_stop.isVisible() and not w.metrics.isVisible()
    w.quick_stop.click()
    assert not w.running and not w.quick_stop.isVisible()

