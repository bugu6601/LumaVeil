"""Resolve bounded hardware and application labels from *active* vocabulary.

Never search and replace arbitrary prose or translate a model identifier.
Personal whole-line translations have already had priority.
"""
import re


_PREFIX = re.compile(
    r"(?P<name>n\s*v\s*[il1]\s*d\s*[il1]\s*a|intel|amd|trae\s*cn)"
    r"(?:\s*(?:®|™|\((?:R|TM)\)))?(?=$|[\s（(®™:-]|GeForce|RTX|GTX|App|Graphics|Control Panel|芯片|显卡|驱动)",
    re.I | re.ASCII)
_COUNT = re.compile(r"^(.*?)\s*([（(]\s*\d{1,4}\s*[)）])$")
_TRADEMARK = re.compile(r"\s*(?:®|™|\((?:R|TM)\))", re.I)
_GRAPHICS = re.compile(
    r"(?:(?:GeForce\s*)?(?:RTX|GTX|MX|GT)\s*(?:[A-Z]?\d{2,5}[A-Z]{0,3})?"
    r"(?:\s*(?:Ti|SUPER|Max-Q|Max-P|Ada|Generation|Series|Laptop|Desktop|GPU|\d{1,2}\s*GB))*"
    r"|(?:GeForce|Quadro|TITAN|Tesla|GRID)(?:\s+[A-Z]?\d{2,5}[A-Z]?)?"
    r"|(?:CUDA|DLSS|G-SYNC|PhysX|Reflex|RTX|Optimus|NVENC)(?:\s+\d+(?:\.\d+)*)?)", re.I | re.ASCII)
_CHIP = re.compile(
    r"(?:Core(?:\s+Ultra)?\s*(?:i?[3579]|m[357])?|Xeon|Pentium|Celeron|Ryzen(?:\s+Threadripper)?"
    r"|Radeon(?:\s+(?:RX|Pro|Vega))?|Arc(?:\s+Pro)?|Iris(?:\s+Xe)?|U?HD)"
    r"(?:[\s-]+(?:[A-Z]{0,2}\d{1,5}[A-Z0-9]{0,5}|PRO|MAX|Ultra|CPU|GPU|Graphics|XT|XTX|Series|"
    r"Processor|with|Radeon|Vega|Ryzen|Mobile|Laptop))*", re.I | re.ASCII)
_WELL_KNOWN = re.compile(r"TRAE(?:\s*CN)?", re.I | re.ASCII)
_BINARY = re.compile(r"[\w@+().-]+(?: [\w@+().-]+){0,5}\.(?:exe|dll|sys|msi|lnk|bat|cmd)", re.I)
_COUNTED_APP = re.compile(r"(.{2,70}?)\s*([（(]\s*\d{1,4}\s*[)）])")

# Only complete process titles, including the common OCR join between words.
# The role can be localized, but an opaque product name is not a country.
_PROCESS_ROLES = {
    "node.js javascript runtime": "Node.js JavaScript 运行时",
    "nodejs javascript runtime": "Node.js JavaScript 运行时",
    "wps presentation": "WPS 演示",
    "wps writer": "WPS 文字",
    "wps spreadsheets": "WPS 表格",
    "prome cef subprocess": "Prome CEF 子进程",
    "webview2 manager": "WebView2 管理器",
    "microsoft edge webview2 manager": "微软 Edge WebView2 管理器",
    "ms-wx-file-watcher": "ms-wx 文件监视器",
    "sakuracat": "SakuraCat",
    "aha doctor": "Aha Doctor",
    "application frame host": "应用程序框架宿主",
    "background task host": "后台任务宿主",
    "com surrogate": "COM 代理",
    "ctf loader": "CTF 加载程序",
    "shell infrastructure host": "Shell 基础结构主机",
    "start menu experience host": "开始菜单体验宿主",
    "system settings broker": "系统设置代理",
    "text input host": "文本输入宿主",
    "usermode font driver host": "用户模式字体驱动程序宿主",
    "windows logon application": "Windows 登录应用程序",
    "windows session manager": "Windows 会话管理器",
    "windows start-up application": "Windows 启动应用程序",
    "windows search indexer": "Windows 搜索索引器",
    "microsoft windows search protocol host": "微软 Windows 搜索协议宿主",
    "microsoft windows search filter host": "微软 Windows 搜索筛选器宿主",
    "windows error reporting": "Windows 错误报告",
    "wmi provider host": "WMI 提供程序主机",
}
_PROCESS_TITLES = {k.replace(" ", ""): v for k, v in _PROCESS_ROLES.items()}
_PROCESS_BITS = re.compile(
    r"[（(]\s*(32|64)\s*(?:位|-?\s*bit)?\s*(?:[)）]|(?:\.{2,3}|…+)\s*[)）]?)$",
    re.I | re.ASCII)


def _process_label(raw, index):
    # Both keys belong to the removable daily pack, not the language table.
    if ("windows processes" not in index or "background processes" not in index
            or not 6 <= len(raw) <= 100 or not raw[0].isalpha()):
        return None
    name, suffix = raw, ""
    if "(" in name or "（" in name:
        if match := _COUNTED_APP.fullmatch(name):
            name, suffix = match[1], " " + match[2]
        if bits := _PROCESS_BITS.search(name):
            # A clipped architecture field such as "(32 ..." must stay
            # clipped. Never invent the rest of a truncated process label.
            name = name[:bits.start()].rstrip()
            suffix = " " + re.sub(r"\s*-?\s*bit", " 位", bits[0], flags=re.I) + suffix
    key = name.casefold()
    title = _PROCESS_TITLES.get(key.replace(" ", ""))
    if title or suffix:
        title = index.get(key, title)
        if title:
            return title + suffix
    return None


def identifier(text):
    """Protect short app edition codes from invented locale expansions."""
    if len(text) <= 36 and _WELL_KNOWN.fullmatch(text):
        return "TRAE CN" if text.upper().replace(" ", "") == "TRAECN" else "TRAE"
    return None


def filename(text):
    return "." in text and _BINARY.fullmatch(text) and not text.lower().startswith(
        ("open ", "run ", "execute ", "install ", "download ", "launch ", "downloading ", "delete "))


def technical_label(raw, index):
    if not 2 <= len(raw) <= 156:
        return None
    if raw.endswith((")", "）")) and (m := _COUNTED_APP.fullmatch(raw)):
        title = index.get(m[1].casefold())
        if title:
            return title + " " + m[2]
    if title := _process_label(raw, index):
        return title
    if raw[0] not in "NnIiAaTt":
        return None
    m = _PREFIX.match(raw)
    if not m:
        return None
    key = m["name"].casefold().replace(" ", "")
    key = "nvidia" if key.startswith("n") else "trae cn" if key == "traecn" else key
    brand = index.get(key)
    if not brand:
        return None
    tail = _TRADEMARK.sub("", raw[m.end():]).strip()
    count = ""
    if tail.endswith((")", "）")) and (m := _COUNT.fullmatch(tail)):
        tail, count = m[1].strip(), " " + m[2]
    if not tail:
        return brand + count
    if title := index.get(key + " " + tail.casefold()):
        return title + count
    if re.fullmatch(r"[\u3400-\u9fff ]+", tail):
        return brand + tail + count
    if key == "nvidia" and _GRAPHICS.fullmatch(tail):
        tail = re.sub(r"\bLaptop\s+GPU\b", "笔记本电脑显卡", tail, flags=re.I)
        tail = re.sub(r"\bDesktop\s+GPU\b", "台式机显卡", tail, flags=re.I)
        tail = re.sub(r"\bSeries\b", "系列", tail, flags=re.I)
    elif key in {"intel", "amd"} and _CHIP.fullmatch(tail):
        if key == "intel":
            tail = re.sub(r"^Core\b", "酷睿", tail, flags=re.I)
        else:
            tail = re.sub(r"^Ryzen\b", "锐龙", tail, flags=re.I)
        tail = re.sub(r"\bGraphics\b", "显卡", tail, flags=re.I)
    else:
        return None
    return brand + " " + tail + count
