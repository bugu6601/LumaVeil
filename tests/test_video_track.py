"""Synthetic timelines, generated local MP4 boxes and mock player samples only."""
import io
from queue import Queue
import struct
from unittest.mock import Mock

import pytest
from PySide6.QtTest import QTest

from linguaglass import video_track
from linguaglass.video_track import TrackPanel
from linguaglass.video_track_data import Cue, MAX_BYTES, Timeline, parse_subtitles, read_tracks
from linguaglass.video_track_mp4 import read_mp4
from linguaglass.video_track_session import Sample


SRT = """1
00:00:00,000 --> 00:00:01,000
<i>Open</i> the door
to continue.
2
00:00:02,000 --> 00:00:03,500
On my way.

3
00:00:04,000 --> 00:00:06,200
On your left.
"""


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "gb18030"])
def test_srt_bom_newlines_and_instant_seek(encoding):
    data = SRT.replace("left.", "left. 宝箱").replace("\n", "\r\n").encode(encoding)
    timeline = parse_subtitles(data, ".SRT")
    assert timeline.duration == 6200
    assert timeline.at(0) == ("Open the door to continue.", ("On my way.", "On your left. 宝箱"))
    assert timeline.at(1000) == ("", ("On my way.", "On your left. 宝箱"))
    assert timeline.at(2000) == ("On my way.", ("On your left. 宝箱",))
    assert timeline.at(3550)[0] == ""
    assert timeline.at(6200) == ("", ())
    assert timeline.at(4)[0] == "Open the door to continue."


def test_vtt_comments_captions_settings_and_html():
    timeline = parse_subtitles(b"""WEBVTT

NOTE transcript
00:00.100 --> 00:03.000
Omit this comment.

id-23
00:01.150 --> 00:02.220 align:start position:15%
<v James>Nice &amp; <c.yellow>easy</c><00:01.500> now.

00:02.220 --> 00:05.220
<i>One<br/>more</i>
""", ".vtt")
    assert timeline.rows == (Cue(1150, 2220, "Nice & easy now."), Cue(2220, 5220, "One more"))


def test_ass_skips_templates_and_handles_commas_and_overrides():
    data = r"""[Events]
Format: Layer, Start, End, Style, Text
Comment: 0,0:00:00.00,0:00:04.00,Default,Test
Dialogue: 0,0:00:00.01,0:00:04.00,Default,{\pos(12,6)}Hello,\Nworld!
Dialogue: 0,0:00:00.01,0:00:04.00,Default,{\p1}m 0 0 l 50 80
"""
    assert parse_subtitles(data.encode(), ".ass").rows == (Cue(10, 4000, "Hello, world!"),)


def test_partial_overlap_is_seekable_duplicate_subtitles_are_merged():
    t = Timeline([Cue(200, 400, "A"), Cue(0, 300, "A"), Cue(100, 150, "B")])
    assert t.rows == (Cue(0, 100, "A"), Cue(100, 150, "A B"), Cue(150, 400, "A"))


@pytest.mark.parametrize("bad", [
    b"WEBVTT\n\n01:66.200 --> 02:33.000\nText",
    b"00:09.500 --> 00:08.000\nOops",
    b"00:00.000 --> 00:00.200\n<i></i>", b"",
])
def test_malformed_files_do_not_produce_phantom_cues(bad):
    with pytest.raises(ValueError):
        parse_subtitles(bad, ".vtt")


def test_rejects_oversized_input():
    with pytest.raises(ValueError, match="MiB"):
        parse_subtitles(b"x"*(MAX_BYTES+1), ".srt")


def _box(name, data):
    return struct.pack(">I4s", len(data)+8, name) + data


def _uint(*items):
    return struct.pack(">"+"I"*len(items), *items)


def _make_mp4(kind=b"tx3g", offset=8, corrupt_size=False):
    def sample(text):
        if kind == b"wvtt":
            return _box(b"vttc", _box(b"payl", text))
        return struct.pack(">H", len(text)) + text
    first = sample(b"Hello!")
    second = sample(b"Next line")
    media = _box(b"mdat", first + second)
    header = _uint(0, 0, 0, 1000, 4000) + b"\x15\xc7\x00\x00"
    desc = _box(b"stsd", _uint(0, 1) + _box(kind, b"\0"*8))
    timing = _box(b"stts", _uint(0, 1, 2, 2000))
    layout = _box(b"stsc", _uint(0, 1, 1, 2, 1))
    sizes = _box(b"stsz", _uint(0, 0, 2, len(first), 0xFFFFFFFF if corrupt_size else len(second)))
    pos = _box(b"stco", _uint(0, 1, offset))
    table = _box(b"stbl", desc + timing + layout + sizes + pos)
    mdia = _box(b"mdia", _box(b"mdhd", header) + _box(b"hdlr", _uint(0, 0)+b"sbtl") + _box(b"minf", table))
    edit = _box(b"edts", _box(b"elst", _uint(0, 2, 1000, 0xFFFFFFFF, 65536, 4000, 0, 65536)))
    return media + _box(b"moov", _box(b"mvhd", header) + _box(b"trak", mdia + edit))


@pytest.mark.parametrize("kind", [b"wvtt", b"tx3g"])
def test_local_mp4_with_leading_edit(tmp_path, kind):
    video = tmp_path / "示例.mp4"
    data = _make_mp4(kind)
    video.write_bytes(data)
    tracks = read_tracks(video)
    assert "eng" in tracks[0][0]
    assert tracks[0][1].rows == (Cue(1000, 3000, "Hello!"), Cue(3000, 5000, "Next line"))
    assert data == video.read_bytes()


@pytest.mark.parametrize("data", [b"", _make_mp4(b"enca"), _make_mp4(offset=0), _make_mp4(offset=20_000),
                                  _make_mp4(corrupt_size=True), _make_mp4() + _box(b"moof", b"")])
def test_mp4_rejects_malformed_unsupported_or_out_of_bounds(data):
    with pytest.raises(ValueError, match="MP4"):
        read_mp4(io.BytesIO(data))


def _wait(panel):
    for _ in range(100):
        QTest.qWait(15)
        if panel._reader is None:
            return
    pytest.fail("Subtitle read did not finish")


@pytest.fixture
def panel(tmp_path, monkeypatch):
    clock = [1.]
    monkeypatch.setattr(video_track, "monotonic", lambda: clock[0])
    path = tmp_path / "测试.srt"
    path.write_text(SRT, "utf8")
    widget = TrackPanel()
    events, loaded = [], []
    widget.changed.connect(lambda text, upcoming: events.append((text, upcoming)))
    widget.loadedChanged.connect(loaded.append)
    widget.load_file(path)
    _wait(widget)
    assert widget.loaded and loaded == [True]
    assert not events and not widget._timer.isActive()
    yield widget, events, loaded, clock
    widget.shutdown()
    widget.deleteLater()


def test_clock_play_pause_speed_scrub_offset_and_cue_gaps(panel):
    widget, events, loaded, clock = panel
    widget.start_requested.connect(lambda: widget.set_active(True))
    widget.toggle.click()
    assert events == [("Open the door to continue.", ("On my way.", "On your left."))]
    clock[0] += .9
    widget._tick()
    assert len(events) == 1
    clock[0] += .1
    widget._tick()
    assert events[-1][0] == ""
    widget.speed.setCurrentIndex(widget.speed.findData(2.0))
    clock[0] += .5
    widget._tick()
    assert events[-1][0] == "On my way."
    widget.toggle.click()
    clock[0] += 100
    widget._tick()
    assert widget.position() == 2000 and events[-1][0] == "On my way."
    widget.later.click()
    assert events[-1][0] == ""
    widget.earlier.click()
    assert events[-1][0] == "On my way."
    widget.progress.setValue(5600)
    assert events[-1] == ("On your left.", ())
    widget.toggle.click()
    clock[0] += 1
    widget._tick()
    assert events[-1] == ("", ()) and not widget._timer.isActive()
    widget.toggle.click()
    assert events[-1][0] == "Open the door to continue."
    widget.unload()
    assert loaded == [True, False] and events[-1] == ("", ())
    assert not widget.loaded and not widget._timer.isActive()


def test_failed_import_cannot_destroy_last_clock(panel, tmp_path):
    widget, events, _, _ = panel
    widget.set_active(True)
    widget.seek(4500)
    widget.load_file(tmp_path/"missing.srt")
    _wait(widget)
    assert widget.loaded and events[-1] == ("On your left.", ())
    assert "已保留" in widget.info.text()
    widget.set_active(False)
    assert not widget._timer.isActive() and events[-1] == ("", ())
    widget.set_active(True)
    assert events[-1] == ("On your left.", ())


def test_opt_in_windows_media_clock_follow_seek_pause_rate_and_unavailable(panel, monkeypatch):
    widget, events, _, clock = panel
    remote = Mock(samples=Queue())
    factory = Mock(return_value=remote)
    monkeypatch.setattr(video_track, "MediaClock", factory)
    widget.follow.setChecked(True)
    factory.assert_not_called()
    widget.set_active(True)
    factory.assert_called_once()
    assert widget._timer.isActive() and not widget.progress.isEnabled()
    remote.samples.put(Sample(1500, True, 2., clock[0]))
    clock[0] += .25
    widget._tick()
    assert events[-1][0] == "On my way."
    remote.samples.put(Sample(4100, False, 1., clock[0]))
    clock[0] += 8
    widget._tick()
    assert events[-1][0] == "On your left." and widget.position() == 4100
    remote.samples.put(Sample(50, True, 1., clock[0]))
    widget._tick()
    assert events[-1][0] == "Open the door to continue."
    remote.samples.put(None)
    widget._tick()
    assert not widget.follow.isChecked() and widget.progress.isEnabled()
    assert "未获取到" in widget.note.text()
    remote.close.assert_called_once()



def test_refresh_for_new_language_keeps_the_paused_cue(panel):
    widget, events, _, clock = panel
    widget.set_active(True)
    widget.seek(2800)
    widget.toggle.click()
    events.clear()
    clock[0] += 20
    widget.refresh()
    assert events == [("On my way.", ("On your left.",))]
    assert widget.position() == 2800 and not widget._timer.isActive()


def test_loading_while_active_can_be_cancelled_and_restarted(panel, tmp_path):
    widget, events, _, clock = panel
    widget.set_active(True)
    path = tmp_path/"next.vtt"
    path.write_bytes(b"WEBVTT\n\n00:00.000 --> 00:01.200\nOK")
    widget.load_file(path)
    widget.unload()
    widget.load_file(path)
    _wait(widget)
    assert events[-1] == ("OK", ()) and widget._timer.isActive()
    clock[0] += 2
    widget._tick()
    assert events[-1] == ("", ()) and not widget._timer.isActive()


def test_multi_track_selection_keeps_time_and_drops_old_text(monkeypatch):
    panel = TrackPanel()
    try:
        events = []
        panel.changed.connect(lambda *args: events.append(args))
        choices = [("Track 1", Timeline([Cue(0, 6000, "Old")])),
                   ("Track 2", Timeline([Cue(3200, 3900, "New")]))]
        monkeypatch.setattr(video_track, "read_tracks", lambda path: choices)
        panel.load_file("movie.mp4")
        _wait(panel)
        panel.set_active(True)
        panel.seek(3500)
        panel.toggle.click()
        panel.track_combo.setCurrentIndex(1)
        assert events == [("Old", ()), ("New", ())]
        assert 3500 <= panel.position() < 3800
    finally:
        panel.shutdown()
        panel.deleteLater()
