"""Regression cases for whole-line dialogue, using synthetic OCR and no user settings."""
import threading

import pytest

from linguaglass.pipeline import _term_lookup
from test_pipeline_glossary import AREA, lines, live


EN = ("en", "zh")
JA = ("ja", "zh")
ENGLISH = {"I'm new here": "我刚来，还不太熟悉", "What's new?": "最近有什么新鲜事？",
           "Have a seat": "请坐", "I'm good, thanks": "我挺好的，谢谢", "Deal!": "成交！"}
JAPANESE = {"初めまして": "初次见面", "よろしくお願いします": "请多关照",
            "メッセージ届いた？": "收到消息了吗？", "お名前を伺ってもよろしいですか": "请问您怎么称呼？",
            "これ、何て読むの？": "这个怎么读？", "ゲームを始めよう": "开始游戏吧",
            "DMを送りました": "私信已发", "ドラッグ＆ドロップで追加": "拖放到此处添加",
            "Wi-Fiのパスワードを教えてください": "请告诉我 Wi-Fi 密码"}


@pytest.mark.parametrize("text,expected", [
    ("I’m new here", "我刚来，还不太熟悉"),
    ("  i  ’ M   new  HERE  ! ", "我刚来，还不太熟悉！"),
    ("Iʼm new here…", "我刚来，还不太熟悉……"),
    ("“I’m new here.”", "“我刚来，还不太熟悉。”"),
    ("‘What’s new?’", "‘最近有什么新鲜事？’"),
    ("Ｉ＇ｍ　ｎｅｗ　ｈｅｒｅ！", "我刚来，还不太熟悉！"),
    ("What's new", "最近有什么新鲜事？"),
    ("I’m good ,thanks.", "我挺好的，谢谢。"),
    ("Deal！", "成交！"),
])
def test_english_utterance_variants(text, expected):
    assert _term_lookup(EN, ENGLISH, phrases=ENGLISH)(text) == expected


@pytest.mark.parametrize("text,expected", [
    (" よろしく　お 願い   します 。", "请多关照。"),
    ("「 初 め まし て 」", "「初次见面」"),
    ("『メッセージ 届い た?』", "『收到消息了吗？』"),
    ("ﾒｯｾｰｼﾞ 届いた?", "收到消息了吗？"),
    ("ｹ ﾞｰﾑを 始め よう！", "开始游戏吧！"),
    ("お名 前を 伺 って も よ ろしいです か。", "请问您怎么称呼？"),
    ("これ 、 何て 読む の ?", "这个怎么读？"),
    ("Ｄ Ｍ を 送りまし た。", "私信已发。"),
    ("ドラッグ & ドロップ で 追加", "拖放到此处添加"),
    ("Ｗ ｉ － Ｆ ｉ の パ ス ワ ー ド を 教 え て く だ さ い。", "请告诉我 Wi-Fi 密码。"),
])
def test_japanese_ocr_width_dakuten_and_script_spacing(text, expected):
    assert _term_lookup(JA, JAPANESE, phrases=JAPANESE)(text) == expected


def test_join_only_complete_known_clauses_and_keep_authored_sentence_priority():
    lookup = _term_lookup(EN, ENGLISH, phrases=ENGLISH)
    assert lookup("I’m new here. What’s new?") == "我刚来，还不太熟悉。最近有什么新鲜事？"
    assert lookup("I’m new here, have a seat!") == "我刚来，还不太熟悉，请坐！"
    assert lookup("I'm good, thanks. Have a seat!") == "我挺好的，谢谢。请坐！"
    assert lookup("I'm good, thanks. Unknown sentence!") is None
    custom = {**ENGLISH, "I'm new here. What's new?": "我刚来，有什么新鲜事？"}
    assert _term_lookup(EN, custom, phrases=custom)("I’m new here. What’s new?") == "我刚来，有什么新鲜事？"
    japanese = _term_lookup(JA, JAPANESE, phrases=JAPANESE)
    assert japanese("初めまして、よろしくお願いします。") == "初次见面，请多关照。"
    assert japanese("初めまして。よろしく お願いします！") == "初次见面。请多关照！"
    assert japanese("初めまして。今日はいい天気ですね。") is None
    assert japanese("初めまして。" * 5) is None


def test_no_substring_guessing_or_ambiguous_single_word_composition():
    entries = {**ENGLISH, "Post": "帖子", "Open": "打开", "Table": "表格"}
    lookup = _term_lookup(EN, entries, phrases={**ENGLISH, "Open": "打开"})
    assert lookup("Open") == "打开"
    for text in ("Open?", "Deal", "Table!", "Post.", "I am not new here.", "I'm new here, maybe.",
                 "I'm new here, Open", "Have a seat. Open", "Have a seat. Post", "You should have a seat.",
                 "I’m new here.com", "I'm new here: Have a seat!", "I'm new here... too late."):
        assert lookup(text) is None, text
    jp = _term_lookup(JA, JAPANESE, phrases=JAPANESE)
    assert jp("よろしくお願いしません。") is None
    assert jp("よろしくお願いします田中さん") is None


def test_curated_abbreviations_only_match_whole_labels():
    table = {"WYD": "在干嘛？", "VSync": "垂直同步"}
    lookup = _term_lookup(EN, table, phrases=table)
    assert lookup("WYD?") == "在干嘛？"
    assert lookup("VSync.") == "垂直同步。"
    assert lookup("Please enable VSync.") is None


def test_conflicting_aliases_fall_back_unless_the_exact_reading_is_available():
    terms = {"You did it": "你做到了", "You did it?": "是你干的吗？"}
    lookup = _term_lookup(EN, terms, phrases=terms)
    assert lookup("You did it") == "你做到了"
    assert lookup("You did it？") == "是你干的吗？"
    assert lookup("You did it!") is None


def test_disabled_personal_variant_and_missing_defaults_cannot_be_resurrected():
    disabled = {"I’m new here!": None}
    lookup = _term_lookup(EN, ENGLISH, phrases=ENGLISH, personal=disabled)
    for text in ("I'm new here", "I’m new here!", "I’m new here?", "I’m new here, have a seat!"):
        assert lookup(text) is None, text
    assert lookup("Have a seat!") == "请坐！"
    removed = _term_lookup(EN, {"Still installed": "尚未删除"}, phrases=ENGLISH)
    assert removed("I’m new here!") is None
    assert removed("I'm new here") is None
    assert removed("Still installed!") is None
    assert _term_lookup(EN, {}, phrases=ENGLISH) is None
    corrected = {"I’m new here!": "我才来"}
    active = _term_lookup(EN, {**ENGLISH, **corrected}, phrases=ENGLISH, personal=corrected)
    assert active("I'm new here") == "我才来"
    assert active("I’m new here!") == "我才来"
    assert active("I’m new here. Have a seat!") == "我才来。请坐！"


@pytest.mark.parametrize("enabled", [False, True])
def test_context_switch_does_not_gate_or_resurrect_dialogue(live, enabled):
    # No worries is also available through the older DailyContext punctuation path.
    phrases = {**ENGLISH, "No worries": "没事儿"}
    live.pages[1] = lines("I’m new here!", "No worries!")
    p = live.pipe
    p.set_glossary(EN, phrases, phrases=phrases, context=enabled)
    p.start(AREA, 25)
    live.expect("我刚来，还不太熟悉！", "没事儿！")
    assert not live.opens
    p.set_glossary(EN, phrases, phrases=phrases, personal={"No worries!": None}, context=enabled)
    live.expect("我刚来，还不太熟悉！", "模型 No worries!")
    p.set_glossary(EN, phrases, phrases=phrases, context=enabled)
    live.expect("我刚来，还不太熟悉！", "没事儿！")
    assert live.translated == [["No worries!"]]


def test_japanese_direction_isolation_and_model_cache_restored_on_deletion(live):
    p = live.pipe
    live.pages[1] = lines("初めまして。よろしく お願いします！", "よく知らない台詞")
    p.start(AREA, 25, source="ja")
    live.expect("模型 初めまして。よろしく お願いします！", "模型 よく知らない台詞")
    p.set_glossary(JA, JAPANESE, phrases=JAPANESE, retain_other_pairs=False)
    live.expect("初次见面。请多关照！", "模型 よく知らない台詞")
    correction = {"よろしく お願いします！": "请多指教"}
    p.set_glossary(JA, {**JAPANESE, **correction}, phrases=JAPANESE, personal=correction)
    live.expect("初次见面。请多指教！", "模型 よく知らない台詞")
    p.set_glossary(JA, {})
    live.expect("模型 初めまして。よろしく お願いします！", "模型 よく知らない台詞")
    assert len(live.translated) == 1
    p.set_glossary(("ja", "en"), JAPANESE, phrases=JAPANESE, retain_other_pairs=False)
    p.start(AREA, 25, source="ja", target="en")
    live.wait(lambda: len(live.translated) == 2)
    live.expect("模型 初めまして。よろしく お願いします！", "模型 よく知らない台詞")
    assert p._english_context is None and set(p._glossaries) == {("ja", "en")}


def test_late_model_result_and_unknown_clause_fallback(live):
    entered, release = threading.Event(), threading.Event()
    sentence = "I’m new here!"
    unknown = "I’m new here. Something unexpected."
    live.pages[1] = lines(sentence, unknown)
    p = live.pipe

    def slow(batch):
        entered.set()
        release.wait(4)
        return ["原模型 " + item for item in batch]

    live.translate = slow
    p.start(AREA, 25)
    try:
        live.wait(entered.is_set)
        p.set_glossary(EN, ENGLISH, phrases=ENGLISH)
        live.expect("我刚来，还不太熟悉！", "")
    finally:
        release.set()
    live.expect("我刚来，还不太熟悉！", "原模型 " + unknown)
    p.set_glossary(EN, {})
    live.expect("原模型 " + sentence, "原模型 " + unknown)
    assert live.translated == [[sentence, unknown]]


def test_no_repeat_normalization_on_cached_hits_or_misses(monkeypatch):
    from linguaglass import phrase_match
    active = {**ENGLISH, **{f"Long dialog number {n}": str(n) for n in range(10_000)}}
    lookup = _term_lookup(EN, active, phrases=active)
    recorded = []
    normalize = phrase_match._normalized
    monkeypatch.setattr(phrase_match, "_normalized", lambda s, en: recorded.append(s) or normalize(s, en))
    for _ in range(60):
        assert lookup("I’m new here!") == "我刚来，还不太熟悉！"
        assert lookup("Have another seat!") is None
    assert len(recorded) == 2
