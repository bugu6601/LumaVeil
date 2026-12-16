from linguaglass.anchors import AnchorTracker
from linguaglass.types import Box, TranslatedLine


def row(x=20, y=30, w=140, h=22, source="Map", text="地图"):
    return TranslatedLine(source, text, Box(x, y, w, h))


def test_pending_to_translated_keeps_edges_still_and_updates_text():
    tracker = AnchorTracker()
    tracker.update([row(text="")])
    assert tracker.update([row(21, 29, 139, 24)]) == [row()]
    assert tracker.update([row(18, 31, 142, 21, text="")]) == [row(text="")]


def test_source_replacement_and_real_movement_apply_immediately():
    tracker = AnchorTracker()
    tracker.update([row()])
    for new in (row(21, source="Exit", text="退出"), row(21), row(47, 102),
                row(47, 102, w=149), row(49, 102, w=151)):
        assert tracker.update([new]) == [new]


def test_slow_motion_cannot_drift_from_the_anchor():
    tracker = AnchorTracker()
    positions = [tracker.update([row(x)])[0].box.x for x in range(10, 17)]
    assert positions == [10, 10, 10, 13, 13, 13, 16]


def test_repeated_sources_match_nearest_once_and_preserve_input_order():
    tracker = AnchorTracker()
    tracker.update([row(10), row(80)])
    assert tracker.update([row(82), row(9), row(80)]) == [row(82), row(10), row(80)]


def test_missing_row_empty_frame_and_new_session_drop_anchors():
    tracker = AnchorTracker()
    tracker.update([row(10), row(80)])
    assert tracker.update([row(11)]) == [row(10)]
    assert tracker.update([row(81)]) == [row(81)]
    assert tracker.update([]) == []
    assert tracker.update([row(82)]) == [row(82)]
    tracker.clear()
    assert tracker.update([row(83)]) == [row(83)]
