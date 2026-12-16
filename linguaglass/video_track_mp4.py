"""Read-only extraction of unencrypted tx3g and wvtt text samples.

Only the user's chosen file is opened. No player, URLs, external data references,
video or audio decoders are used. Fragmented or compressed tracks fall back to OCR.
"""
import io
import struct

from .video_track_data import Cue, MAX_BYTES, MAX_CUES, Timeline, clean_text


def _read(f, n):
    data = f.read(n)
    if len(data) != n:
        raise ValueError
    return data


def _boxes(f, span):
    start, end = span
    count = 0
    while start + 8 <= end:
        count += 1
        if count > 4096:
            raise ValueError
        f.seek(start)
        size, name = struct.unpack(">I4s", _read(f, 8))
        if size == 1:
            size, = struct.unpack(">Q", _read(f, 8))
        elif size == 0:
            size = end - start
        start += size
        if start < f.tell() or start > end:
            raise ValueError
        yield name, (f.tell(), start)


def _payload(f, span, cap=2_000_000):
    start, end = span
    if end - start > cap:
        raise ValueError
    f.seek(start)
    return _read(f, end - start)


def _scale(header):
    i = 20 if header[0] else 12
    value, = struct.unpack_from(">I", header, i)
    if value == 0:
        raise ValueError
    return value


def _rows(payload, fmt):
    count, = struct.unpack_from(">I", payload, 4)
    if count > MAX_CUES or len(payload) != 8 + count * struct.calcsize(fmt):
        raise ValueError
    return struct.iter_unpack(fmt, payload[8:])


def _samples(f, table):
    sizes = _payload(f, table[b"stsz"])
    fixed, count = struct.unpack_from(">II", sizes, 4)
    if not 0 < count <= MAX_CUES:
        raise ValueError
    if fixed:
        sizes = [fixed] * count
    else:
        sizes = [n for n, in _rows(sizes[4:], ">I")]
    if sum(sizes) > MAX_BYTES:
        raise ValueError
    deltas = []
    for n, delta in _rows(_payload(f, table[b"stts"]), ">II"):
        if n + len(deltas) > count:
            raise ValueError
        deltas.extend([delta] * n)
    if len(deltas) != count:
        raise ValueError
    mapping = list(_rows(_payload(f, table[b"stsc"]), ">III"))
    if not mapping or mapping[0][0] != 1:
        raise ValueError
    if b"stco" in table:
        offsets = _rows(_payload(f, table[b"stco"]), ">I")
    else:
        offsets = _rows(_payload(f, table[b"co64"]), ">Q")
    entry = sample = 0
    for chunk, (offset,) in enumerate(offsets, 1):
        if entry + 1 < len(mapping) and mapping[entry+1][0] == chunk:
            entry += 1
        _, n, description = mapping[entry]
        if n + sample > count or description != 1:
            raise ValueError
        for _ in range(n):
            yield offset, sizes[sample], deltas[sample]
            offset += sizes[sample]
            sample += 1
    if sample != count:
        raise ValueError


def _decode(sample, kind):
    if kind == b"tx3g":
        length, = struct.unpack_from(">H", sample)
        if len(sample) < 2 + length:
            raise ValueError
        text = sample[2:2+length]
        return text.decode("utf-16" if text.startswith((b"\xfe\xff", b"\xff\xfe")) else "utf8")
    source = io.BytesIO(sample)
    return " ".join(_payload(source, span, MAX_BYTES).decode("utf8")
                    for box, data in _boxes(source, (0, len(sample))) if box == b"vttc"
                    for tag, span in _boxes(source, data) if tag == b"payl")


def _extract(f, track, movie_scale, media):
    boxes = dict(_boxes(f, track))
    mdia = dict(_boxes(f, boxes[b"mdia"]))
    handler = _payload(f, mdia[b"hdlr"], 4096)
    if handler[8:12] not in (b"text", b"sbtl", b"subt"):
        return
    info = dict(_boxes(f, mdia[b"minf"]))
    table = dict(_boxes(f, info[b"stbl"]))
    desc = _payload(f, table[b"stsd"])
    kind = desc[12:16]
    if kind not in (b"tx3g", b"wvtt") or b"ctts" in table:
        return
    header = _payload(f, mdia[b"mdhd"])
    scale = _scale(header)
    lang, = struct.unpack_from(">H", header, 32 if header[0] else 20)
    code = "".join(chr(96 + (lang >> i & 31)) for i in (10, 5, 0))
    if not code.isalpha() or code == "und":
        code = kind.decode("ascii")
    delay = ticks = 0
    if b"edts" in boxes:
        edits = dict(_boxes(f, boxes[b"edts"]))
        if b"elst" in edits:
            data = _payload(f, edits[b"elst"])
            seen = False
            for duration, start, speed in _rows(data, ">QqI" if data[0] else ">IiI"):
                if speed != 65536 or seen:
                    raise ValueError
                if start == -1:
                    delay += duration * 1000 // movie_scale
                else:
                    ticks = -start
                    seen = True
    rows = []
    for pos, size, delta in _samples(f, table):
        start = delay + ticks * 1000 // scale
        ticks += delta
        end = delay + ticks * 1000 // scale
        if size and end > 0:
            if not any(lo <= pos and pos+size <= hi for lo, hi in media):
                raise ValueError
            f.seek(pos)
            text = clean_text(_decode(_read(f, size), kind))
            if text:
                rows.append(Cue(max(0, start), end, text))
    if rows:
        return code, Timeline(rows)


def read_mp4(f):
    result = []
    try:
        top = list(_boxes(f, (0, f.seek(0, 2))))
        media = [span for kind, span in top if kind == b"mdat"]
        if not 0 < len(media) <= 128 or b"moof" in dict(top):
            raise ValueError
        movie = list(_boxes(f, dict(top)[b"moov"]))
        movie_scale = _scale(_payload(f, dict(movie)[b"mvhd"]))
        tracks = [span for kind, span in movie if kind == b"trak"]
        for i, span in enumerate(tracks[:32], 1):
            try:
                data = _extract(f, span, movie_scale, media)
            except (IndexError, KeyError, ValueError, struct.error):
                continue
            if data:
                code, track = data
                result.append((f"轨道 {i} · {code} · {len(track.rows)} 条", track))
                if len(result) == 8:
                    break
    except (IndexError, KeyError, ValueError, struct.error):
        pass
    if not result:
        raise ValueError("没有找到可读的 MP4 文字轨。请导入外挂字幕，或改用视频画面识别。")
    return result
