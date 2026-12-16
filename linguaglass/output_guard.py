"""Conservative checks for decoder loops, never applied to user translations."""
import re
from functools import lru_cache

from .dynamic import split_rate


_LOOP = re.compile(r"(.{2,32}?)\1{3,}")
_ECHO = re.compile(r"([\u3400-\u9fff]{2,16})(?:[,，、\s]+\1){2,}[。.!！]?")
_NOTE = re.compile(r"[（(]\s*([^()（）\n]{1,22}?)\s*[)）]")
_EVIDENCE = {
    "美国": r"\b(?:u\.?s\.?a?|united states|america[n]?)\b|美国|美國|米国|アメリカ",
    "英国": r"\b(?:uk|britain|british|united kingdom)\b|英国|英國|イギリス",
    "中国": r"\b(?:cn|china|chinese)\b|中国|中國",
    "中国大陆": r"\b(?:mainland|china|cn)\b|大陆|大陸",
    "台湾": r"\b(?:tw|taiwan)\b|台湾|台灣|臺灣",
    "香港": r"\b(?:hk|hong kong)\b|香港",
    "日本": r"\b(?:jp|japan|japanese)\b|日本",
    "韩国": r"\b(?:kr|korea|korean)\b|韩国|韓国",
    "加拿大": r"\b(?:ca|canada|canadian)\b|加拿大",
    "澳大利亚": r"\b(?:au|australia|australian)\b|澳大利亚",
    "法国": r"\b(?:fr|france|french)\b|法国|フランス",
    "德国": r"\b(?:de|germany|german)\b|德国|ドイツ",
    "印度": r"\b(?:india|indian)\b|印度|インド",
    "俄罗斯": r"\b(?:ru|russia|russian)\b|俄罗斯|ロシア",
    "中文": r"\b(?:chinese|zh|hans|hant|mandarin|cantonese)\b|中文|汉语|中国語|漢語",
    "英文": r"\b(?:english|en)\b|英文|英语|英語",
    "日文": r"\b(?:japanese|ja)\b|日文|日语|日本語",
    "韩文": r"\b(?:korean|ko)\b|韩文|韩语|韓国語",
    "法语": r"\b(?:french|fr)\b|法语|法文|フランス語",
    "德语": r"\b(?:german|de)\b|德语|德文|ドイツ語",
    "西班牙语": r"\b(?:spanish|es)\b|西班牙语|スペイン語",
    "俄语": r"\b(?:russian|ru)\b|俄语|俄文|ロシア語",
    "那瓦加": r"\b(?:navaga|nawaga)\b|那瓦加",
}
_ALIASES = {"美國": "美国", "美利坚合众国": "美国", "美国英语": "美国", "美国英文": "美国",
            "us": "美国", "usa": "美国", "unitedstates": "美国", "uk": "英国", "英國": "英国",
            "english": "英文", "英语": "英文", "英語": "英文", "日语": "日文", "日語": "日文",
            "韩语": "韩文", "汉语": "中文", "chinese": "中文", "中国語": "中文",
            "简体中文": "中文", "繁体中文": "中文", "中文简体": "中文", "中文繁体": "中文",
            "简体": "中文", "繁体": "中文", "中國": "中国", "台灣": "台湾", "臺灣": "台湾"}


def _remove_notes(source, result):
    def clean(match):
        note = "".join(match[1].casefold().split())
        if len(note) == 1 and note.isascii() and note.isalpha():
            if (note == source[:1].casefold() and source.isalpha() and len(source) >= 4
                    and match.start() and match.end() == len(result)):
                return ""
            return match[0]
        if not note.isascii() and note in source.casefold():
            return match[0]
        pattern = _EVIDENCE.get(_ALIASES.get(note, note))
        if pattern and not re.search(pattern, source, re.I | re.ASCII):
            return ""
        return match[0]

    # Guard the model boundary only. Do not strip numbers, product details,
    # attribution supplied in the source, or user/lexicon translations.
    fixed = _NOTE.sub(clean, result).strip()
    if fixed == result:
        return result
    if not source.endswith((".", "。")) and fixed.endswith((".", "。")):
        fixed = fixed[:-1].rstrip()
    return re.sub(r" {2,}", " ", fixed) or source


@lru_cache(maxsize=256)
def _rate(source):
    value = split_rate(source)
    if value:
        before, localized, after = value
        number = localized.rsplit(" ", 1)[0]
        if number not in before and number not in after:
            return before, number, localized, after
    return None


def model_input(source, pair):
    # One normal sentence pass with the numeric value in place. A model
    # should never have to expand the unit abbreviation as an English word.
    if pair == ("en", "zh") and re.search(r"\d", source) and (rate := _rate(source)):
        return rate[0] + rate[1] + rate[3]
    return source


def checked_result(source, result, pair=("en", "zh")):
    if pair[1] == "zh":
        if "(" in result or "（" in result:
            result = _remove_notes(source, result)
        if (len(result) < 160 and len(source.split()) <= 2 and source.isascii()
                and not re.search("[,;]", source) and (echo := _ECHO.fullmatch(result))):
            result = echo[1]
        if pair[0] == "en" and re.search(r"\d", source) and (rate := _rate(source)):
            before, number, localized, after = rate
            value = re.compile(r"(?<!\d)" + re.escape(number) + r"(?!\d)")
            if len(value.findall(result)) == 1 and not split_rate(result):
                result = value.sub(lambda _: localized, result, count=1)
            else:
                result = before + localized + after
    if len(result) < 32 or len(result) <= len(source) * 2:
        return result
    if len(result) > max(96, 9 * len(source) + 24):
        return source
    # A real repeated quotation may exist in the source as well.
    if _LOOP.search(result[:512]) and not _LOOP.search(source[:512]):
        return source
    return result
