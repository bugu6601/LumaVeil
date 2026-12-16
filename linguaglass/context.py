"""Local English UI disambiguation. Neighbour decisions never enter the text-only cache."""
from __future__ import annotations

from functools import lru_cache
import re

from .daily import DAILY, PRODUCTS
from .types import Box, OCRLine


def _key(s):
    return " ".join(s.split()).casefold()


# Match named applications only at word boundaries, outside URLs, filenames and email.
# Long names win so GitHub Desktop cannot become GitHub + Desktop.
_STOP = {".": "。", "?": "？", "!": "！", "…": "…"}
_PREFIXES = ("fyi", "btw", "tbh", "imo", "imho", "ngl", "afaik", "iirc", "tl;dr", "til")
_INTRO = re.compile(r"^(" + "|".join(_PREFIXES) + r")\s*([,:，：])\s*(?=\S)", re.I)
_LEFT, _RIGHT = r"(?<![\w@./\\=?#&%-])", r"(?![\w@/\\=#&%-]|[.?]\w)"
@lru_cache(maxsize=4)
def _patterns(product_names):
    expression = "|".join(re.escape(s).replace(r"\ ", r"\s+")
                          for s in sorted(product_names, key=len, reverse=True))
    names = re.compile(_LEFT + r"(?:" + (expression or "(?!)") + r")" + _RIGHT, re.I)
    return names, frozenset(s.split()[0] for s in product_names)


_TOKEN = re.compile(r"[a-zA-Z0-9]+")
_BROWSER = r"browsers?|browsing|extensions?|bookmarks?|incognito|new tab|address bar|default apps|web store|web pages?|web history|inprivate|search engine|firefox|google\s*chrome|microsoft\s*edge"
_OFFICE = r"microsoft 365|office apps|microsoft office|office documents"
# These aliases are never global substitutions. Only a compact UI phrase or a
# nearby label with the corresponding cue can turn "Edge" into a browser.
_SHORT = {
    "edge": ("microsoft edge", _BROWSER),
    "chrome": ("google chrome", _BROWSER),
    "firefox": ("mozilla firefox", _BROWSER),
    "safari": ("apple safari", _BROWSER),
    "opera": ("opera browser", _BROWSER),
    "brave": ("brave browser", _BROWSER),
    "word": ("microsoft word", _OFFICE + r"|documents?|docx|word processor"),
    "excel": ("microsoft excel", _OFFICE + r"|workbooks?|spreadsheets?|xlsx"),
    "teams": ("microsoft teams", _OFFICE + r"|video meetings?|meeting id|conference call"),
    "outlook": ("microsoft outlook", _OFFICE + r"|mailbox|inbox|calendar|email"),
    "drive": ("google drive", r"google docs|google workspace|shared with me|google sheets"),
    "zoom": ("zoom meetings", r"meeting id|join a meeting|video conference"),
    "office": ("microsoft office", _OFFICE + r"|word|excel|powerpoint"),
}

# Only isolated ambiguous labels are interpreted here, never substrings of prose.
_CUES = {
    "volume": (("音量", "sound|audio|speaker|mute|microphone|headphones"),
               ("卷", "disk|storage|partition|file system|drives?")),
    "draft": (("草稿", "inbox|email|compose|sent mail|outbox"), ("选秀", "nba|basketball|players?|league")),
    "statement": (("对账单", "bank|balance|transactions?|account activity"), ("声明", "privacy|policy|legal")),
    "balance": (("余额", "wallet|billing|account|payment|funds"), ("平衡", "exercise|posture|stability")),
    "thread": (("讨论串", "replies|comments?|forum|messages?"), ("线程", "cpu|processor|cores?|process")),
    "post": (("发布", "share|write|audience|what's on your mind"), ("帖子", "comments?|replies|forum"),
             ("邮寄", "parcel|postage|shipping")),
    "pitch": (("音高", "audio|music|voice|semitones?"), ("球场", "football|soccer|stadium")),
    "light": (("浅色", "theme|appearance|dark|color mode"), ("灯光", "bulbs?|lighting|lamp")),
    "match": (("比赛", "team|scores?|league|football"), ("匹配项", "search|results?|find next")),
    "charge": (("充电", "battery|power|charger"), ("费用", "billing|receipt|payment|invoice")),
    "port": (("端口", "tcp|udp|server|ip address|network"), ("港口", "ship|ferry|cruise")),
    "spring": (("春季", "winter|autumn|summer|seasons?"), ("弹簧", "coil|suspension|shock absorber")),
    "channel": (("频道", "youtube|subscribers?|videos?|tv"), ("声道", "stereo|audio|mono")),
    "table": (("表格", "insert|rows?|columns?|spreadsheet"), ("餐桌", "restaurant|reservation|guests?")),
    "cookies": (("Cookie", "privacy|consent|preferences|tracking|browser"), ("曲奇饼干", "bake|bakery|recipe|dessert")),
    "stream": (("直播", "live|broadcast|viewers?|twitch"), ("溪流", "river|lake|valley|hiking")),
    "order": (("订单", "checkout|orders|payment|tracking|shipping|cart"), ("顺序", "sort|ascending|descending")),
    "star": (("收藏", "repository|github|bookmark"), ("恒星", "galaxy|astronomy|universe")),
    "address": (("地址", "shipping|delivery|city|street"), ("网址", "browser|website|url")),
    "current": (("电流", "voltage|ampere|resistance"), ("水流", "river|ocean|sea")),
    "date": (("日期", "calendar|time|month|year|schedule"), ("约会", "dating|romance|single")),
    "edge": (("边缘", "shape|border|geometry|surface|vertices|corner"),),
    "chrome": (("铬", "metals?|plating|alloy|steel|chromium|nickel|polished|wheels?|rims?|coating|finish"),),
    "windows": (("Windows", "microsoft|operating system|macos|linux|windows update"), ("窗户", "doors|curtains|glass")),
    "zoom": (("缩放", "magnification|fit to screen|actual size"),),
}


def _cue(pattern):
    return re.compile(r"\b(?:" + pattern + r")\b", re.I)


_RULES = {word: tuple((value, _cue(cue)) for value, cue in options)
          for word, options in _CUES.items()}
for _word, (_name, _pattern) in _SHORT.items():
    _RULES[_word] = (*_RULES.get(_word, ()), (_name, _cue(_pattern)))

# OCR can remove the word space, insert spaces within a word or mistake l for
# I/1 and o for 0. Accept those variations only for these complete names.
_BRANDS = {"chrome": "Google Chrome", "edge": "Microsoft Edge"}
_SPLIT_NAMES = {**_BRANDS, "cn": "TRAE CN"}
_BRAND_OCR = re.compile(
    _LEFT + r"(?:(?P<chrome>g\s*[o0]\s*[o0]\s*g\s*[li1]\s*e\s*-?\s*c\s*h\s*r\s*[o0]\s*m\s*e)"
    r"|(?P<edge>m\s*[il1]\s*c\s*r\s*[o0]\s*s\s*[o0]\s*f\s*t\s*-?\s*e\s*d\s*g\s*e))" + _RIGHT, re.I)
_CHROME = re.compile(_LEFT + r"(?<!google )chrome(?!\s+(?:web\s*store|os)\b)" + _RIGHT, re.I)
_CHROME_UI = _cue(_BROWSER + r"|(?:un|re)?install(?:ing|ed|er|ation)?|download(?:ing|ed)?|"
                  r"set up|setup|settings|configur(?:e|ation|ing)|sign in|profiles?|"
                  r"launch|relaunch|restart|update|up to date|out of date|customize and control|"
                  r"windows|macos|android|open in|open with|switch to|browse the web|google search")
_RULES["chrome"] = (_RULES["chrome"][0], ("google chrome", _CHROME_UI))
_CHROME_TITLE = re.compile(r"\s*(?:Chrome|CHROME)[.!?…]*\s*")
_BROWSER_SUFFIX = re.compile(r"\{\}\s*(\(\d{1,4}\)|[™®]|\(?(?:x64|x86|(?:32|64)[ -]?bit)\)?)")
_COMPACT_UI = re.compile(r"(?:(install|download|open|configure|update)\s*)?"
                         r"(google\s*chrome|microsoft\s*edge|chrome)"
                         r"(?:\s*(setup|settings|installer|download|configuration))?")
_WINDOW_TITLE = re.compile(r"^(new tab|settings)\s*[-–—|]\s*(?=(?:google\s*)?chrome|microsoft\s*edge)")


def join_browser_labels(rows, lookup):
    """Join only the two pieces of one label. Never mutate tracked OCR boxes."""
    parts = {}
    for i, row in enumerate(rows):
        if len(row.text) in (2, 4, 6, 8, 9):
            key = row.text.casefold()
            if key in ("google", "chrome", "microsoft", "edge", "trae", "cn"):
                parts.setdefault(key, []).append(i)
            elif key in ("e chrome", "t edge") and not lookup(row.text):
                # Overlapping OCR crops sometimes repeat the final letter.
                parts.setdefault(key[2:], []).append(i)
    merged, used = {}, set()
    for word, brand in _SPLIT_NAMES.items():
        head = brand.split()[0].lower()
        if head not in parts or word not in parts or not lookup(brand) or lookup(word):
            continue
        if (title := lookup(head)) and head not in getattr(lookup, "split_heads", ()) and not (
                head == "trae" and title == "TRAE"):
            continue
        for i in parts[head]:
            left = rows[i]
            a = left.box
            candidates = []
            for j in parts[word]:
                if j in used:
                    continue
                b = rows[j].box
                h = min(a.h, b.h)
                if h <= 0 or max(a.h, b.h) > h * 1.6:
                    continue
                gap = b.x - a.right
                repeated = len(rows[j].text) != len(word)
                if repeated and gap >= 0:
                    continue
                if head == "trae" and not (-.2 * h <= gap <= .8 * h):
                    continue
                if abs(a.y + a.h / 2 - b.y - b.h / 2) <= .35 * h and -.6 * h <= gap <= 1.5 * h:
                    candidates.append((gap, j))
                elif (not repeated and -.2 * h <= b.y - a.bottom <= .3 * h
                      and abs(a.x + a.w / 2 - b.x - b.w / 2) <= .45 * h):
                    # A two-line desktop shortcut is centred under the icon.
                    candidates.append((2 * h, j))
            if candidates:
                _, j = min(candidates)
                right = rows[j]
                b = right.box
                x, y = min(a.x, b.x), min(a.y, b.y)
                box = Box(x, y, max(a.right, b.right) - x, max(a.bottom, b.bottom) - y)
                label = left.text + " " + right.text[-len(word):]
                merged[i] = OCRLine(label, box, min(left.confidence, right.confidence))
                used.add(j)
    return [merged.get(i, row) for i, row in enumerate(rows) if i not in used] if used else rows


# Common high-confidence prompts avoid the model entirely. The source must
# match all the way to the end. Replacements use the current user's product name.
_PROMPTS = {
    "open in {}": "在{}中打开", "open with {}": "用{}打开", "open {}": "打开{}",
    "open link in {}": "在{}中打开链接", "open this link in {}": "在{}中打开此链接",
    "open this page in {}": "在{}中打开此页", "open this file in {}": "用{}打开此文件",
    "continue in {}": "在{}中继续", "switch to {}": "切换到{}", "about {}": "关于{}",
    "download {}": "下载{}", "download {} for windows": "下载 Windows 版{}",
    "install {}": "安装{}", "get {}": "获取{}", "launch {}": "启动{}",
    "installing {}": "正在安装{}", "uninstall {}": "卸载{}", "reinstall {}": "重新安装{}",
    "install {} on your computer": "在电脑上安装{}", "{} is now installed": "{}已安装",
    "{} installer": "{}安装程序", "{} installation": "{}安装", "{} download": "{}下载",
    "get {} for windows": "获取 Windows 版{}", "set up {}": "设置{}", "{} setup": "{}设置",
    "configure {}": "配置{}", "{} configuration": "{}配置", "welcome to {}": "欢迎使用{}",
    "customize and control {}": "自定义及控制{}", "{} installation failed": "{}安装失败",
    "{} is not responding": "{}没有响应", "{} can't open this page": "{}无法打开此页",
    "{} profile": "{}个人资料", "customize {}": "自定义{}", "new tab - {}": "新建标签页 - {}",
    "settings - {}": "设置 - {}", "{} - settings": "{} - 设置", "{} - download": "{} - 下载",
    "update {}": "更新{}", "restart {}": "重启{}", "relaunch {}": "重新启动{}",
    "use {}": "使用{}", "add to {}": "添加至{}", "remove from {}": "从{}中移除",
    "{} settings": "{}设置", "go to {} settings": "打开{}设置",
    "sign in to {}": "登录{}", "sign in with {}": "使用{}登录",
    "continue with {}": "使用{}继续", "share on {}": "分享到{}",
    "{} is up to date": "{}已是最新版本", "{} is out of date": "{}版本过旧",
    "make {} your default browser": "将{}设为默认浏览器",
    "make {} my default browser": "将{}设为默认浏览器",
    "set {} as your default browser": "将{}设为默认浏览器",
    "set {} as default browser": "将{}设为默认浏览器",
    "select {} as your default browser": "将{}设为默认浏览器",
    "{} is your default browser": "{}是你的默认浏览器",
    "{} is not your default browser": "{}不是你的默认浏览器",
    "{} extensions": "{}扩展程序", "extensions for {}": "{}扩展程序",
    "watch on {}": "在{}上观看", "view on {}": "在{}上查看",
}
_BROWSER_NAMES = {name for name, cue in _SHORT.values() if cue == _BROWSER}
_ALIAS_WORD = re.compile(r"\b(?:" + "|".join(_SHORT) + r")\b")
_VERBS = {"open {}", "open in {}", "open with {}", "open link in {}", "open this link in {}",
          "open this page in {}", "open this file in {}", "download {}", "install {}",
          "update {}", "add to {}", "remove from {}", "launch {}", "sign in to {}",
          "restart {}", "relaunch {}"}


def _browser_prompt(prompt, label, punctuation):
    if prompt in ("{}", "{} browser", "{} web browser"):
        return label + punctuation
    if suffix := _BROWSER_SUFFIX.fullmatch(prompt):
        return label + " " + re.sub(r"[ -]?bit", " 位", suffix[1]) + punctuation


def _adjacent(box, other):
    """Bound adjacency by physical text height and column, independent of monitor DPI."""
    h = max(box.h, other.h, 1)
    dx = max(0., box.x - other.right, other.x - box.right)
    dy = max(0., box.y - other.bottom, other.y - box.bottom)
    if dy == 0 and dx <= 5 * h:
        return dx / h
    if dx == 0 and dy <= 2.4 * h and abs(box.x - other.x) <= 6 * h:
        return dy / h + .5
    return None


def _nearby(rows, index, labels):
    box = rows[index].box
    options = []
    for j, other in enumerate(rows):
        if index != j:
            score = _adjacent(box, other.box)
            if score is not None:
                options.append((score, j))
    return "\n".join(labels[j] for _, j in sorted(options)[:4])


# Recognise actual model outputs only if the exact product was present in English.
# Keep the full input to the translator so word order, punctuation and negation survive.
_VARIANTS = {
    "nvidia": r"(?:N\s*V\s*[il1]\s*D\s*[il1]\s*A|恩维迪亚|英伟达)",
    "trae cn": r"TRAE\s*CN",
    "microsoft edge": r"(?:微软|Microsoft)\s*(?:边缘|边沿|棱边|边界|Edge)(?:\s*浏览器)?",
    "google chrome": r"(?:谷歌|谷哥|Google)\s*(?:镀?铬|颜色|色调|色彩|克罗姆|Chrome|浏览器)(?:\s*浏览器)?",
    "mozilla firefox": r"Mozilla\s*(?:火狐|Firefox)(?:\s*浏览器)?",
    "microsoft word": r"(?:微软|Microsoft)\s*(?:Word|单词|文字)",
    "google drive": r"(?:谷歌|Google)\s*(?:Drive|驱动器|云端硬盘)",
    "microsoft teams": r"(?:微软|Microsoft)\s*(?:Teams|团队)",
    "microsoft outlook": r"(?:微软|Microsoft)\s*(?:Outlook|展望)",
    "google maps": r"(?:谷歌|Google)\s*(?:Maps|地图)",
}


@lru_cache(maxsize=256)
def _translated_name(key, original):
    variants = [_VARIANTS[key]] if key in _VARIANTS else []
    variants.extend(re.escape(v).replace(r"\ ", r"\s*") for v in (key, original))
    return re.compile(r"(?<![a-z0-9_])(?:" + "|".join(variants) + r")(?![a-z0-9_])", re.I)


class DailyContext:
    def __init__(self, daily, enabled):
        self.daily = daily
        # Capture one snapshot so removing/restoring a resource cannot change
        # an in-flight translation. Recognise personal aliases even without the pack.
        self._original = {_key(s): t for s, t in PRODUCTS.items()}
        self._original.update((name, name) for name, _ in _SHORT.values() if name not in self._original)
        self.products = {k: v for k, v in daily.items() if k in self._original}
        self._names, self._first = _patterns(tuple(self._original))
        self.intros = {k: daily[k] for k in _PREFIXES if k in daily}
        self.signature = tuple(sorted(self.products.items())) + tuple(self.intros.items())
        self.enabled = enabled
        self._repair = lru_cache(maxsize=2048)(self._repair_labels)
        self._matches = lru_cache(maxsize=2048)(self._find)
        self._prompt = lru_cache(maxsize=2048)(self._classify)

    def _repair_labels(self, source):
        # Only normalise the text sent to the matcher/model. The source in
        # history, the cache key and the user's whole-line corrections stay intact.
        letters = source.casefold().replace(" ", "").replace("0", "o")
        if "chrome" not in letters and "edge" not in letters:
            return source

        def canonical(match):
            name = _BRANDS[match.lastgroup]
            return name if name.lower() in self.products else match.group()

        text = _BRAND_OCR.sub(canonical, source)
        if ("google chrome" in self.products and _CHROME.search(text)
                and not _RULES["chrome"][0][1].search(text) and _CHROME_UI.search(text)):
            text = _CHROME.sub("Google Chrome", text)
        return text

    def _find(self, text):
        if not any(w.group().lower() in self._first for w in _TOKEN.finditer(text)):
            return ()
        return tuple((m.start(), m.end(), key) for m in self._names.finditer(text)
                     if (key := _key(m.group())) in self.products)

    def _intro(self, text):
        match = _INTRO.match(text)
        if match and (label := self.intros.get(match[1].casefold())):
            separator = "：" if match[2] in ":：" else "，"
            return label.rstrip("，：,:") + separator, text[match.end():]
        return "", text

    def contains(self, text):
        return (bool(self._intro(text)[0]) or
                (_key(text) not in self.products and bool(self._matches(self._repair(text)))))

    def _classify(self, source):
        prefix, body = self._intro(source)
        if prefix:
            value = self.daily.get(_key(body))
            if value:
                return prefix + value, None, None
            prompt = self._classify_body(body)
            if prompt and prompt[0] is not None:
                return prefix + prompt[0], None, None
            return None
        return self._classify_body(body)

    def _classify_body(self, source):
        raw = _key(self._repair(source)).replace("’", "'")
        if raw == "firefox" and "mozilla firefox" in self.products:
            return self.products["mozilla firefox"], None, None
        text = raw.rstrip(".!?…")
        punctuation = _STOP.get(raw[-1:], "")
        if "chrome" in text or "edge" in text:
            text = _WINDOW_TITLE.sub(r"\1 - ", text)
            if compact := _COMPACT_UI.fullmatch(text):
                before, label, after = compact.groups()
                if before or after:
                    key = label.replace(" ", "")
                    name = "microsoft edge" if key == "microsoftedge" else "google chrome"
                    text = " ".join(s for s in (before, name, after) if s)
        if "’" in source and raw in self.daily:
            return self.daily[raw], None, None
        if punctuation and text in self.daily:
            label = self.daily[text]
            return label + ("" if label.endswith(("。", "！", "？", "…")) else punctuation), None, None
        matches = self._matches(text)
        if len(matches) == 1:
            a, b, name = matches[0]
            prompt = text[:a] + "{}" + text[b:]
            if name in _BROWSER_NAMES:
                if label := _browser_prompt(prompt, self.products[name], punctuation):
                    return label, None, None
            template = _PROMPTS.get(prompt)
            if template:
                return template.format(self.products[name]) + punctuation, None, None
        if not self.enabled and text == "chrome" and _CHROME_TITLE.fullmatch(source):
            if name := self.products.get("google chrome"):
                return name + punctuation, None, None
        if len(text) > 90 or (not self.enabled and "chrome" not in text and "browser" not in text):
            return None
        if text in _RULES:
            return (None, text, "{}" + punctuation) if self.enabled else None
        alias = _ALIAS_WORD.search(text)
        if not alias:
            return None
        word = alias.group()
        if not self.enabled and word != "chrome" and not (word == "edge" and "browser" in text):
            return None
        name = _SHORT[word][0]
        if name not in self.products:
            return None
        prompt = text[:alias.start()] + "{}" + text[alias.end():]
        if name in _BROWSER_NAMES:
            if label := _browser_prompt(prompt, self.products[name], punctuation):
                return label, None, None
        template = _PROMPTS.get(prompt)
        if not template:
            return None
        if ((word == "chrome" and ("Chrome" in source or "CHROME" in source))
                or "browser" in prompt or "extensions" in prompt or prompt in _VERBS):
            return template.format(self.products[name]) + punctuation, None, None
        return (None, word, template + punctuation) if self.enabled else None

    def resolve(self, rows):
        values = {}
        labels = None
        for i, row in enumerate(rows):
            match = self._prompt(row.text)
            if match is None:
                continue
            target, word, template = match
            if target is not None:
                values[i] = target
                continue
            if labels is None:
                labels = [_key(r.text) for r in rows]
            around = _nearby(rows, i, labels)
            choices = {self.products.get(name) if name in self._original else name
                       for name, cue in _RULES[word] if cue.search(around)}
            choices.discard(None)
            if len(choices) == 1:
                values[i] = template.format(choices.pop())
            elif (not choices and word == "chrome" and _CHROME_TITLE.fullmatch(row.text)
                  and "google chrome" in self.products):
                values[i] = template.format(self.products["google chrome"])
        return values

    def translate(self, texts, run):
        # Keep every item in its original batch. A chat prefix must not create
        # a second translation job, or shift other rows in the result.
        items = [self._intro(self._repair(t)) for t in texts]
        results = list(run([body for _, body in items]))
        for i, ((prefix, source), output) in enumerate(zip(items, results)):
            if prefix:
                results[i] = prefix + output
            if not self._matches(source):
                continue
            names = dict.fromkeys(key for a, b, key in self._matches(source))
            # Work on the unmodified output, so a custom name containing another
            # brand or a backslash is never interpreted as a new match.
            edits = []
            for key in names:
                for match in _translated_name(key, self._original[key]).finditer(output):
                    edits.append((match.start(), match.end(), key))
            if edits:
                end, parts = 0, []
                for a, b, key in sorted(edits, key=lambda item: (item[0], -item[1])):
                    if a >= end:
                        parts.extend((output[end:a], self.products[key]))
                        end = b
                results[i] = prefix + "".join((*parts, output[end:]))
        return results


def make_context(entries, context=False):
    keys = {_key(text) for text in DAILY}
    keys.update(name for name, _ in _SHORT.values())
    items = {key: value for text, value in entries.items() if (key := _key(text)) in keys}
    return DailyContext(items, context) if items or context else None

