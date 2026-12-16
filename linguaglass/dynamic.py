"""Cheap whole-row plans for telemetry and unambiguous variable UI strings.

No image state or model output is kept here. The caller resolves a personal
override for the whole line first, then looks up/translates only plan.parts.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re
from unicodedata import normalize

from .technical import filename, identifier


@dataclass(frozen=True, slots=True)
class Plan:
    skip: bool
    key: str
    parts: tuple[str, ...]
    prefix: str
    suffix: str = ""

    def render(self, values: tuple[str, ...]) -> str:
        if len(values) != len(self.parts):
            raise ValueError("动态文字片段数量不匹配")
        return self.prefix + "".join(values) + self.suffix


_DIGIT = re.compile(r"\d")
_SIZE = {prefix + unit for prefix in ("k", "K", "M", "G", "T", "P", "E", "Z", "Y")
         for unit in ("B", "iB", "B/s", "iB/s", "bps", "Bps", "bit/s")}
_BARE = _SIZE | {"Hz", "kHz", "KHz", "MHz", "GHz", "THz", "FPS", "RPM", "°C", "°F",
                 "CPU", "GPU", "NPU", "RAM", "VRAM", "SSD", "HDD"}
_UNITS = {unit.lower() for unit in _BARE} | {
    "b", "bit", "bits", "byte", "bytes", "bps", "kb", "mb", "gb", "tb", "kbit", "mbit", "gbit", "tbit",
    "ms", "μs", "ns", "s", "m", "h", "px", "dpi", "ppi", "rpm", "iops", "db",
    "mw", "kw", "w", "wh", "kwh", "mah", "ma", "mv", "v", "°c", "°f",
    "dram", "x",
}
# Every non-numeric run must be a known token. This handles nested, grouped
# and adjacent quantities in a single pass without repeated optional groups.
_TOKENS = re.compile(r"[^\d\s.,٫٬:;%‰+\-−–—~±<>≤≥≈×=*/|()'\[\]’↑↓→←]+")
_CLOCK = re.compile(r"(?:0?[1-9]|1[0-2]):[0-5]\d(?::[0-5]\d)? ?[AP]M", re.I)
_HARDWARE = re.compile(
    r"(?:(?:NVIDIA )?(?:GeForce )?(?:RTX|GTX) *\d{3,4}(?: *Ti)?(?: *SUPER)?(?: Laptop)?(?: GPU)?"
    r"|(?:AMD )?(?:Radeon )?RX *\d{3,4}(?: *XTX?)?"
    r"|(?:Intel(?:\(R\))? )?(?:Core(?:\(TM\))? )?i[3579][- ]\d{4,5}[A-Z]{0,3}"
    r"|(?:AMD )?Ryzen [3579] \d{4}[A-Z0-9]{0,4})", re.I | re.ASCII)
_PATH = re.compile(r"(?:[a-zA-Z]:[\\/]|\\\\[^\\/\s]+[\\/])(?:[^\\/\n]+[\\/])*(?:\S+|[^\\/\n]+\.\w{1,12})?")
_LABEL_KEYS = {s.casefold() for s in (
    "Memory", "Available", "Used", "Free", "In use", "Committed", "Cached", "Speed",
    "CPU usage", "GPU usage", "Memory usage", "Disk usage", "Download speed", "Upload speed",
    "Read speed", "Write speed", "Temperature", "CPU temperature", "GPU temperature",
    "Download", "Upload", "Latency", "Ping", "Progress", "Score", "Health", "Time remaining",
    "内存", "可用", "已用", "速度", "温度", "下载速度", "上传速度", "延迟", "进度", "得分", "剩余时间",
)}
_RATE_LABEL_KEYS = _LABEL_KEYS | {s.casefold() for s in (
    "Network speed", "Transfer speed", "Copy speed", "Current speed", "Average speed", "Peak speed",
    "Download rate", "Upload rate", "Transfer rate", "Receive", "Send", "Read", "Write", "Bandwidth",
    "Read rate", "Write rate", "Receive rate", "Send rate", "Disk transfer rate", "Network",
    "下载", "上传", "接收", "发送", "网速", "网络速度", "带宽", "传输速度", "读取速度", "写入速度",
)}
_RATE_SENTENCE = re.compile(
    r"(?:the )?(?:(download|upload|read|write|transfer|network) )?(?:speed|rate) is\s*", re.I)


def _metric(value):
    # A metric or a separator between metrics may contain these tokens.
    # Normalize for validation only, keeping the original OCR spelling.
    if not value.isascii():
        value = normalize("NFKC", value).replace("° ", "°")
    for token in _TOKENS.finditer(value):
        word = token[0]
        if word == "D" and value.startswith("GPU") and value[token.start() - 1] == "3":
            continue
        if word.lower() not in _UNITS and word not in {"A", "K"}:
            return False
    return True


def _label_name(before, labels=_LABEL_KEYS):
    # A colon is a strong label boundary. With no separator only accept a
    # known short UI label, never split e.g. "Do not exceed 20 GB".
    label = before.rstrip(" \t:：-+−=~≤≥<>([（")
    if not label or len(label) > 48:
        return None
    explicit = before[len(label):].lstrip().startswith((":", "："))
    if label.casefold() in labels or (explicit and len(label.split()) <= 4 and label[0].isalpha()):
        return label
    return None


def _label(text, number, pair):
    label = _label_name(text[:number])
    if not label or not _metric(text[number:]):
        return None
    rest = text[len(label):]
    if rest[0].isdecimal() and pair[1] not in ("zh", "ja"):
        rest = " " + rest
    return Plan(False, "label:" + label.casefold(), (label,), "", rest)


# Normalize only one-to-one characters. split_rate returns the *original*
# surrounding text; NFKC could change offsets (e.g. a ligature before a rate).
_WIDTH = {i: i - 0xfee0 for i in range(0xff01, 0xff5f)}
_WIDTH.update(str.maketrans("　∕⁄", " //"))
_SCALE = dict(zip("kmgtpezy", "千兆吉太拍艾泽尧"))
_LONG_SCALE = dict(zip("kilo mega giga tera peta exa zetta yotta".split(), _SCALE))
_LONG_SCALE.update(dict(zip("kibi mebi gibi tebi pebi exbi zebi yobi".split(), (x + "i" for x in _SCALE))))
_GAP = r"[ \t\u00a0\u202f]{0,8}"
_NUMBER = r"(?:\d{1,3}(?:[ \u00a0\u202f'’]\d{3}){1,5}|\d{1,18})(?:[.,٫٬]\d{1,12}){0,5}"
_UNIT = (
    rf"(?:(?:(?P<scale>{'|'.join(_LONG_SCALE)}|[kmgtpezy](?:{_GAP}i)?){_GAP})?"
    r"(?P<symbol>bytes?|bits?|b)|(?P<chinese>(?:二进制)?[千兆吉太拍艾泽尧]?(?:字节|比特|位)))"
)
_SECOND = rf"(?:/{_GAP}(?:s(?:ec(?:ond)?s?)?|(?:每{_GAP})?秒钟?)|p{_GAP}s|per{_GAP}sec(?:ond)?s?|每{_GAP}秒钟?)"
_RATE = re.compile(
    r"(?<![a-z\d_@./\\])(?<!\d[,٫٬])(?<![\de][+\-−])"
    rf"(?P<every>每{_GAP}秒钟?{_GAP})?(?P<number>[+−-]?{_NUMBER}){_GAP}{_UNIT}"
    rf"(?(every)(?:{_GAP}{_SECOND})?|{_GAP}{_SECOND})(?![a-z\d_@/\\²³^]|\.[a-z\d])", re.I)
_RATE_HEADER = re.compile(rf"{_UNIT}{_GAP}{_SECOND}", re.I)
_RATE_HINT = re.compile("[bBｂＢ字比位]")
_TIME_HINT = re.compile("[秒/／∕⁄pPｐＰ]")


def _rate_zh(match):
    if match["chinese"]:
        unit = match["chinese"]
    else:
        scale = "".join((match["scale"] or "").lower().split())
        scale = _LONG_SCALE.get(scale, scale)
        # The case of B/b is meaningful even when "ps" or the prefix was
        # uppercased by OCR. IEC prefixes never silently become decimal ones.
        symbol = match["symbol"]
        base = "字节" if symbol == "B" or symbol.lower().startswith("byte") else "比特"
        unit = ("二进制" if scale.endswith("i") else "") + _SCALE.get(scale[:1], "") + base
    return unit + "/秒"


def split_rate(text: str) -> tuple[str, str, str] | None:
    """Isolate exactly one numeric transfer rate. Leave prose and spacing intact."""
    if (len(text) > 2000 or not _TIME_HINT.search(text) or not _RATE_HINT.search(text)
            or "://" in text or "\\" in text):
        return None
    matches = _RATE.finditer(text if text.isascii() else text.translate(_WIDTH))
    match = next(matches, None)
    if not match or next(matches, None):
        return None
    return text[:match.start()], match["number"] + " " + _rate_zh(match), text[match.end():]


def _rate_plan(text, pair, digit):
    if not _TIME_HINT.search(text) or not _RATE_HINT.search(text):
        return None
    value = text if text.isascii() else text.translate(_WIDTH)
    local = pair == ("en", "zh")
    if not digit:
        header = value.strip("()[] \t")
        match = _RATE_HEADER.fullmatch(header)
        if not match:
            return None
        at = value.index(header)
        result = text[:at] + _rate_zh(match) + text[at + len(header):]
        return (Plan(False, "rate:unit", (), result) if local and result != text
                else Plan(True, "", (), text))
    offset = 0
    if digit.start() and text[:digit.start()].casefold() in _RATE_LABEL_KEYS:
        # OCR may join a known label to a value. Keep the strict identifier
        # boundaries in split_rate, where arbitrary prose can surround it.
        offset = digit.start()
    matches = list(_RATE.finditer(value[offset:]))
    if not matches:
        return None
    before = text[:offset + matches[0].start()]
    if local and len(matches) == 1 and (sentence := _RATE_SENTENCE.fullmatch(before)):
        rest = text[offset + matches[0].end():]
        if rest in ("", ".", "。", "!"):
            field = (sentence[1] or "").lower()
            prefix = {"download": "下载", "upload": "上传", "read": "读取", "write": "写入",
                      "transfer": "传输", "network": "网络", "": ""}[field]
            value = matches[0]["number"] + " " + _rate_zh(matches[0])
            return Plan(False, "rate:" + field, (), prefix + "速率为 " + value + {"": "", "!": "！"}.get(rest, "。"))
    label = "" if _metric(before) else _label_name(before, _RATE_LABEL_KEYS)
    if label is None:
        return None
    # Only accept complete readings. "Do not exceed 2 MB/s" and "2 MB/s
    # remaining" still need sentence context; never drop unmatched words.
    end = len(label)
    chunks = []
    for match in matches:
        start = offset + match.start()
        gap = text[end:start]
        if not _metric(gap):
            return None
        chunks.append(gap)
        end = offset + match.end()
        chunks.append(match["number"] + " " + _rate_zh(match) if local else text[start:end])
    # A mixed-language monitor may place its Chinese field name last.
    # Retain it verbatim; ordinary trailing clauses still need the model.
    trailing = text[end:]
    if not _metric(trailing) and not (local and trailing.strip() in _RATE_LABEL_KEYS
                                       and re.fullmatch(r"[\u3400-\u9fff]+", trailing.strip())):
        return None
    chunks.append(trailing)
    tail = "".join(chunks)
    key = "label:" + label.casefold() if label else "rate:value"
    if label and not (local and re.fullmatch(r"[\u3400-\u9fff]+", label)):
        if tail[0].isdecimal() and pair[1] not in ("zh", "ja"):
            tail = " " + tail
        return Plan(False, key, (label,), "", tail)
    result = label + tail
    return Plan(False, key, (), result) if local and result != text else Plan(True, "", (), text)


# Restrict free-standing counts to nouns with known classifiers and inflection.
# Unrecognised nouns, modifiers and complete sentences go to the normal model.
_COUNTERS = {
    "hamburger": "个汉堡", "burger": "个汉堡包", "apple": "个苹果", "orange": "个橙子",
    "file": "个文件", "folder": "个文件夹", "item": "个物品", "message": "条消息",
    "notification": "条通知", "comment": "条评论", "player": "名玩家", "user": "名用户",
    "coin": "枚硬币", "star": "颗星", "point": "分", "second": "秒",
    "minute": "分钟", "hour": "小时", "day": "天",
}
_EN_NOUN = {form: noun for noun in _COUNTERS for form in (noun, noun + "s")}
_ZH_NOUN = {zh: en for en, zh in _COUNTERS.items()}
_ZH_NOUN.update({"个玩家": "player", "个用户": "user", "个汉堡包": "hamburger"})
_EN_COUNT = re.compile(r"(?:(you have|i have) )?(\d{1,12}|[a-z]+(?:[ -][a-z]+)?) ([a-z]+)([.!]?)")
_ZH_COUNT = re.compile(r"(你有|我有)?(\d{1,12}|[零〇一二两三四五六七八九十百千]{1,9}) *(\S+?)([。！!]?)")
_SMALL = dict(zip("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                  "fourteen fifteen sixteen seventeen eighteen nineteen".split(), range(20)))
_TENS = dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10)))
_ZH_DIGITS = "零一二三四五六七八九"


def _zh_value(word):
    # Require a positional expression. Ranges ("三四"), approximations and
    # colloquial elision ("一百二") have different meanings and must fall back.
    word = word.replace("〇", "零").replace("两", "二")
    if len(word) == 1 and word in _ZH_DIGITS:
        return _ZH_DIGITS.index(word)
    if word.startswith("十"):
        word = "一" + word
    value = 0
    last = 0
    for digit, unit in re.findall(r"(零?[一二三四五六七八九])([千百十]?)", word):
        rank = {"千": 1000, "百": 100, "十": 10, "": 1}[unit]
        if (last and rank >= last) or (last > 10 * rank) != digit.startswith("零"):
            return None
        last = rank
        value += _ZH_DIGITS.index(digit[-1]) * rank
        word = word.removeprefix(digit + unit)
    return value if not word else None


def _en_value(word):
    if word in _SMALL:
        return _SMALL[word]
    ten, _, unit = word.replace("-", " ").partition(" ")
    if ten in _TENS and (not unit or 1 <= _SMALL.get(unit, 0) <= 9):
        return _TENS[ten] + _SMALL.get(unit, 0)
    return None


def _quantity(text, english):
    match = _EN_COUNT.fullmatch(text) if english else _ZH_COUNT.fullmatch(text)
    if not match:
        return None
    lead, number, word, stop = match.groups()
    noun = (_EN_NOUN if english else _ZH_NOUN).get(word)
    if noun is None:
        return None
    n = int(number) if number.isdecimal() else (_en_value(number) if english else _zh_value(number))
    if n is None:
        return None
    if english:
        if (n == 1) != (word == noun):
            return None
        intro = {None: "", "you have": "你有", "i have": "我有"}[lead]
        unit = _COUNTERS[noun]
        result = intro + str(n) + unit + {"": "", ".": "。", "!": "！"}[stop]
    else:
        intro = {None: "", "你有": "You have ", "我有": "I have "}[lead]
        result = intro + str(n) + " " + noun + ("" if n == 1 else "s")
        result += {"": "", "。": ".", "！": "!", "!": "!"}[stop]
    return Plan(False, f"count:{intro}:{noun}", (), result)


_WELCOME = re.compile(r"Welcome, +(@?[\w-]{1,32})([!.]?)")
_PLAYER = re.compile(r"Player ([\w-]{1,32}) (joined|left)(?: the game)?([!.]?)")
_ITEM = re.compile(r"Obtained:? ([A-Z][a-z]+(?: [A-Z][a-z]+){0,2})([!.]?)")
_FILE = re.compile(r"Downloading (?:(file) )?([\w.-]{1,80})( *\(?\d{1,3}[%％]\)?)?")


def _event(text):
    # Preserve identifiers and filenames exactly. Only simple title-case item
    # names are variable text; other forms may be ordinary clause fragments.
    if text.startswith("Welcome, ") and (m := _WELCOME.fullmatch(text)):
        if m[1][0].isupper() or m[1].startswith("@"):
            return Plan(False, "welcome", (), "欢迎，" + m[1] + ("！" if m[2] else ""))
    if (text.startswith("Player ") and (m := _PLAYER.fullmatch(text))
            and m[1].casefold() not in {"not", "never", "has", "just", "already"}):
        verb = "加入" if m[2] == "joined" else "离开"
        return Plan(False, "player:" + m[2], (), f"玩家 {m[1]} {verb}了游戏")
    if text.startswith("Obtained ") or text.startswith("Obtained: "):
        if (m := _ITEM.fullmatch(text)) and not {"No", "Not", "Nothing"} & set(m[1].split()):
            return Plan(False, "obtained", (m[1],), "获得了", "！" if m[2] == "!" else "")
    if text.startswith("Downloading ") and (m := _FILE.fullmatch(text)):
        name = m[2]
        if (m[1] and (len(name) == 1 or name.isdecimal())) or re.search(r"\.\w{1,12}$", name):
            return Plan(False, "download", (), "正在下载" + ("文件 " if m[1] else " ") + name + (m[3] or ""))
    return None


@lru_cache(maxsize=2048)
def classify(text: str, pair: tuple[str, str]) -> Plan | None:
    """Classify one normalized OCR row; None keeps the existing translation path."""
    if not text or len(text) > 256:
        return None
    if pair == ("en", "zh") and text[0] in "Tt" and (title := identifier(text)):
        return Plan(False, "identifier", (), title)
    if (filename(text) or (("\\" in text or ":/" in text) and _PATH.fullmatch(text))
            or (text.startswith(("https://", "http://")) and len(text.split()) == 1)):
        return Plan(True, "", (), text)
    digit = _DIGIT.search(text)
    if (digit or len(text) <= 32) and (rate := _rate_plan(text, pair, digit)):
        return rate
    if text.strip("()[]（）") in _BARE:
        return Plan(True, "", (), text)
    if digit:
        if _metric(text) or _HARDWARE.fullmatch(text) or (":" in text and _CLOCK.fullmatch(text)):
            return Plan(True, "", (), text)
        if digit.start() and (plan := _label(text, digit.start(), pair)):
            return plan
    if pair == ("en", "zh"):
        first = text.partition(" ")[0].partition("-")[0].lower()
        if text[0].isdecimal() or first in _SMALL or first in _TENS or first in ("you", "i"):
            return _quantity(text.lower(), True)
        if first in ("welcome,", "player", "obtained", "obtained:", "downloading"):
            return _event(text)
    elif pair == ("zh", "en") and (text[0].isdecimal() or text[0] in "你我〇两十" + _ZH_DIGITS):
        return _quantity(text, False)
    return None
