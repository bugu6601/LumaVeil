"""Keep hand-authored entries distinct before Python merges the dictionaries."""
import json
from collections import Counter
from pathlib import Path

from linguaglass import daily
from linguaglass.glossary import DAILY_TERMS, GAME_TERMS


def test_daily_entries_unique_in_source_and_after_normalization():
    def check_unique(pairs):
        assert len(pairs) == len(dict(pairs))
        return dict(pairs)

    data = json.loads((Path(__file__).parents[1] / "lexicons/daily.json").read_text("utf8"),
                      object_pairs_hook=check_unique)
    keys = [*data["products"], *data["phrases"]]
    counts = Counter(" ".join(key.split()).casefold() for key in keys)
    assert not [key for key, count in counts.items() if count > 1]
    assert set(keys) == set(daily.DAILY)
    assert len(DAILY_TERMS) == len(daily.DAILY) >= 450
    assert not set(DAILY_TERMS).intersection(GAME_TERMS)
    assert daily.PRODUCTS.items() <= daily.DAILY.items()
    for source, target in daily.DAILY.items():
        for text in (source, target):
            assert text and text == " ".join(text.split()) and text.isprintable()


def test_ambiguous_words_and_model_examples_are_not_fixed_translations():
    excluded = (
        "Edge Chrome Safari Word Excel Windows Teams Drive Zoom Outlook Firefox Apple Opera "
        "Brave Office Volume Draft Statement Balance Thread Post Pitch Light Match Charge "
        "Port Spring Channel Table Cookies Stream Order Star Address Current Date"
    ).split()
    excluded += ["Open the door to continue.", "Find the key.", "The northern gate is locked."]
    assert set(map(str.casefold, excluded)).isdisjoint(map(str.casefold, daily.DAILY))


def test_named_products_and_whole_line_phrases():
    assert daily.PRODUCTS["Google Chrome"] == "谷歌浏览器"
    assert daily.PRODUCTS["Microsoft Edge"] == "微软 Edge 浏览器"
    assert daily.PRODUCTS["Mozilla Firefox"] == "火狐浏览器"
    phrases = {
        "Open link in new tab": "在新标签页中打开链接",
        "Privacy policy": "隐私政策",
        "Add to cart": "加入购物车",
        "No results found": "未找到结果",
        "Do not disturb": "勿扰模式",
        "FYI": "供你参考",
        "Touch grass": "少上点网，出去走走吧",
        "Long time no see": "好久不见",
        "Boarding pass": "登机牌",
    }
    assert phrases.items() <= daily.DAILY.items()
    assert set(phrases).isdisjoint(daily.PRODUCTS)


def test_reserved_key_fingerprints_match_the_real_removable_groups():
    from linguaglass.glossary import BUILTIN_GROUPS, builtin_hash, builtin_group
    assert len(BUILTIN_GROUPS) == len(DAILY_TERMS) + len(GAME_TERMS)
    for name, terms in (("game", GAME_TERMS), ("daily", DAILY_TERMS)):
        for key in terms:
            assert builtin_group(key) == BUILTIN_GROUPS[builtin_hash(key)] == name
            assert builtin_group((("de", "zh"), key[1])) is None
