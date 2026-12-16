"""Plain-text timed cues for sidecar files and local video text tracks."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from html import unescape
from pathlib import Path
import re


MAX_BYTES = 8 * 1024 * 1024
MAX_CUES = 80_000
MAX_TIME = 100 * 3_600_000  # Fits a Qt slider at millisecond precision.
_STAMP = r"(?:\d{1,2}:)?[0-5]?\d:[0-5]\d[.,]\d{1,3}"
_TIMES = re.compile(rf"^({_STAMP})\s*-->\s*({_STAMP})(?:\s+.*)?$")
_TAGS = re.compile(rf"<(?:/?(?:b|i|u|s|br|font|c|v|ruby|rt|lang)(?:[ .\t][^<>]{{0,256}})?/?|{_STAMP})>", re.I)
_OVERRIDE = re.compile(r"\{\\[^{}\r\n]{1,2048}\}")


def clean_text(text):
    text = _OVERRIDE.sub("", text).replace(r"\N", " ").replace(r"\n", " ").replace(r"\h", " ")
    text = _TAGS.sub(lambda m: " " if m.group().lower().startswith("<br") else "", text)
    return " ".join(unescape(text).replace("\x00", "").split())[:1024]


def _ms(text):
    whole, millis = text.replace(",", ".").split(".")
    total = 0
    for field in whole.split(":"):
        total = total * 60 + int(field)
    return total * 1000 + int(millis.ljust(3, "0"))


@dataclass(frozen=True, slots=True)
class Cue:
    start: int
    end: int
    text: str


def _srt_vtt(text):
    for block in re.split(r"\n[ \t]*\n", text):
        lines = [line.strip() for line in block.strip().splitlines()]
        if not lines or lines[0].split(maxsplit=1)[0] in {"NOTE", "STYLE", "REGION"}:
            continue
        timecodes = [(i, match.groups()) for i, line in enumerate(lines) if (match := _TIMES.match(line))]
        for k, (i, (begin, end)) in enumerate(timecodes):
            stop = timecodes[k+1][0] if k+1 < len(timecodes) else len(lines)
            if stop < len(lines) and stop > i+2 and lines[stop-1].isdecimal():
                stop -= 1
            yield Cue(_ms(begin), _ms(end), clean_text(" ".join(lines[i+1:stop])))


def _ass(text):
    fields = ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
    for line in text.splitlines():
        if len(line) > 32768:
            continue
        kind, sep, content = line.partition(":")
        if not sep:
            continue
        kind = kind.strip().lower()
        if kind == "format":
            fmt = [part.strip().lower() for part in content.split(",")]
            if len(fmt) <= 64 and fmt[-1] == "text" and {"start", "end"} <= set(fmt):
                fields = fmt
        elif kind == "dialogue":
            values = dict(zip(fields, content.split(",", len(fields) - 1)))
            if "text" not in values:
                continue
            begin, end = values["start"].strip(), values["end"].strip()
            if re.fullmatch(_STAMP, begin) and re.fullmatch(_STAMP, end):
                raw = values["text"]
                # ASS drawings contain paths such as "m 0 0 l 20 0", not dialogue.
                if not re.search(r"\\p[1-9]\d*\b", raw):
                    yield Cue(_ms(begin), _ms(end), clean_text(raw))


class Timeline:
    """A sorted series of disjoint half-open display intervals, seekable in O(log n)."""

    def __init__(self, cues):
        events = []
        for i, cue in enumerate(cues):
            if i >= MAX_CUES:
                raise ValueError("字幕超过 8 万条，请分段导入。")
            if cue.text and 0 <= cue.start < cue.end <= MAX_TIME:
                events.extend(((cue.start, 1, i, cue.text), (cue.end, 0, i, "")))
        rows, active = [], {}
        last = 0
        total = 0
        for at, start, key, text in sorted(events):
            if at > last and active:
                line = " ".join(dict.fromkeys(active.values()))[:1024]
                if rows and rows[-1].end == last and rows[-1].text == line:
                    rows[-1] = Cue(rows[-1].start, at, line)
                else:
                    total += len(line)
                    if total > MAX_BYTES * 2:
                        raise ValueError("叠加字幕过多，请选择单一字幕轨。")
                    rows.append(Cue(last, at, line))
            if start:
                active[key] = text
                if len(active) > 32:
                    raise ValueError("同时出现的字幕过多，请先移除特效轨。")
            else:
                active.pop(key, None)
            last = at
        if not rows:
            raise ValueError("未找到有效时间轴，请检查字幕格式或文件编码。")
        self.rows = tuple(rows)
        self.starts = tuple(row.start for row in rows)
        self.duration = rows[-1].end

    def at(self, ms):
        i = bisect_right(self.starts, ms)
        now = self.rows[i-1].text if i and ms < self.rows[i-1].end else ""
        return now, tuple(row.text for row in self.rows[i:i+3] if row.text != now)


def parse_subtitles(data: bytes, suffix: str) -> Timeline:
    if len(data) > MAX_BYTES:
        raise ValueError("字幕文件大于 8 MiB，请分段导入。")
    encodings = ("utf-16",) if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030", "cp1252")
    for encoding in encodings:
        try:
            text = data.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
            break
        except UnicodeError:
            continue
    else:
        raise ValueError("无法读取字幕编码，请另存为 UTF-8。")
    if suffix.lower() in (".ass", ".ssa"):
        return Timeline(_ass(text))
    if suffix.lower() in (".srt", ".vtt"):
        return Timeline(_srt_vtt(text))
    raise ValueError("请选择 SRT、ASS、SSA 或 VTT 字幕。")


def read_tracks(path: Path):
    if not path.is_file():
        raise ValueError("未找到字幕文件。")
    with path.open("rb") as stream:
        if path.suffix.lower() in (".mp4", ".m4v", ".mov"):
            from .video_track_mp4 import read_mp4
            return read_mp4(stream)
        return [("外挂字幕", parse_subtitles(stream.read(MAX_BYTES + 1), path.suffix))]
