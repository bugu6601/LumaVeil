"""Real pixels, no desktop capture or model downloads."""
import cv2
import numpy as np
import pytest

from linguaglass.ocr_decode import separate_icons
from linguaglass.page_ocr import _exclude_units
from linguaglass.types import Box, OCRLine, TranslatedLine
from linguaglass.unit_columns import UnitColumns, matches_unit, unit_text


def table(values=("10", "20", "30", "40"), dark=True):
    image = np.full((200, 352, 3), 20 if dark else 245, dtype=np.uint8)
    ink = (244,)*3 if dark else (10,)*3
    rows = []
    for i, n in enumerate(values):
        y = 32 + i * 44
        color = (31, 18, 47+i*19) if dark else (223, 243-i*7, 230)
        image[y-27:y+10, 154:340] = color
        def draw(text, x):
            w = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, .8, 2)[0][0]
            cv2.putText(image, text, (x-w, y), cv2.FONT_HERSHEY_SIMPLEX, .8,
                        ink, 2, cv2.LINE_AA)
            return x-w
        left = draw(n, 261)
        draw("MB", 318)
        rows.append(OCRLine(n+" MB", Box(left-4, y-24, 326-left, 32)))
    return image, rows


@pytest.mark.parametrize("unit, expected", [
    ("MB", "兆字节"), ("Mbps", "兆比特/秒"), ("MB/s", "兆字节/秒"),
    ("MB/秒", "兆字节/秒"), ("GB", "吉字节"), ("Mb", "兆比特"),
    ("", ""), ("0 MB/秒", ""), ("MBA", ""), ("MB.exe", ""), ("MiB", ""),
])
def test_exact_units(unit, expected):
    assert unit_text(unit) == expected


def test_padding_of_partial_ocr_can_grow_but_must_still_be_same_cell():
    u = Box(1611, 118, 39, 22)
    assert matches_unit(1548, 98.4, 1665.6, 163.2, u)
    assert matches_unit(1524, 104, 1668, 156.8, u)
    assert not matches_unit(1510, 120, 1660, 190, u)
    assert not matches_unit(1200, 99, 1650, 161, u)
    assert not matches_unit(1500, 99, 1820, 161, u)


@pytest.mark.parametrize("dark", [False, True])
def test_one_read_finds_whole_column_and_keeps_live_digits(dark):
    image, rows = table(dark=dark)
    track = UnitColumns()
    track.learn(image, rows[:1], None, first=True)
    assert track.refresh(image, None)
    assert len(track.lines) == 4
    assert all(l.source == "MB" and l.box.x > 261 for l in track.lines)
    assert not track.separate(rows, None)
    changed, _ = table(("1", "5.5", "222", "91"), dark)
    assert not track.refresh(changed, None)
    assert track.refresh(changed, {"MB": "自定义"}.get, force=True)
    assert all(l.text == "自定义" for l in track.lines)
    moved = np.roll(changed, 6, axis=0)
    y = track.lines[-1].box.y
    assert track.refresh(moved, None) and track.lines[-1].box.y == y + 6
    moved[45:90] = 40
    assert track.refresh(moved, None, force=True)
    assert len(track.lines) == 3
    assert track.refresh(np.zeros_like(image), None)
    assert not track.lines and not track.columns


def test_exclude_only_confirmed_short_readings_and_prefer_personal_term():
    image, rows = table()
    track = UnitColumns()
    track.learn(image, rows, None)
    track.refresh(image, None)
    lookup = {rows[1].text: "例外"}.get
    assert track.separate(rows, lookup) == rows[1:2]
    personal = TranslatedLine(rows[1].text, "例外", rows[1].box)
    assert len(track.append([personal])) == 4
    assert track.append([personal])[0] == personal
    b = rows[0].box
    boxes = np.array([[[x,b.y],[b.right,b.y],[b.right,b.bottom],[x,b.bottom]]
                      for x in (b.x, 0)]) * .5
    covered = []
    kept = _exclude_units(boxes, [l.box for l in track.lines], .5, covered)
    assert len(kept) == 1 and covered == [b]
    assert np.array_equal(kept[0], boxes[1])


def test_only_numbers_can_skip_and_only_temporarily():
    image, rows = table()
    track = UnitColumns()
    track.learn(image, rows, None)
    track.refresh(image, None)
    before = image[:,:,0].copy()
    track.remember(before, 1, rows+[OCRLine("Name", Box(80, 10, 85, 27))], [], 10)
    after = before.copy()
    after[24, 240] = 255
    assert track.only_values(before, after, 11)
    assert not track.only_values(before, after, 13)
    after[24, 160] = 255
    assert not track.only_values(before, after, 11)


def test_require_corroboration_and_real_gap():
    track = UnitColumns()
    frame, rows = table(("5", "6"))
    track.learn(frame, rows, None)
    assert not track.columns
    frame, rows = table()
    track.learn(frame, rows, lambda _: "personal", first=True)
    assert not track.columns
    track.learn(np.ones_like(frame), rows, None, first=True)
    assert not track.columns


def test_folder_icon_removed_only_if_separated():
    image = np.zeros((36, 260, 3), np.uint8)
    rows = [OCRLine("■App history", Box(0, 0, 230, 36))]
    assert separate_icons(image, rows) == rows
    image[7:28, 5:26] = 230
    image[7:28, 36:40] = 230
    name = separate_icons(image, rows)[0]
    assert name.text == "App history" and 26 <= name.box.x < 36
    assert name.box.right == rows[0].box.right
