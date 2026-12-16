"""Page motion measured in physical rows, including fractional browser compositing."""
import cv2
import numpy as np
import pytest

from linguaglass.scroll import Viewport, displacement, thumbnail
from linguaglass.types import Box, OCRLine


W, H = 1120, 680
PINNED = (OCRLine("Menu", Box(10, 12, 155, 32)), OCRLine("Rail", Box(30, 223, 110, 32)))
BODY = tuple(OCRLine(str(i), Box(198, 102 + 34 * i, 795, 30)) for i in range(17))


def _page():
    image = np.full((H * 2, W), 247, np.uint8)
    for i in range(35):
        cv2.putText(image, f"Chapter {i:02d}. On this page, article no. {i * 1307:05d} was published.",
                    (205, 124 + 34 * i), cv2.FONT_HERSHEY_DUPLEX, .76, 21, 1, cv2.LINE_AA)
    return image


PAGE = _page()


def _sample(y, page=PAGE):
    start = int(y)
    blend = y - start
    slice_ = page[start:start + H + 1]
    image = cv2.addWeighted(slice_[:-1], 1 - blend, slice_[1:], blend, 0)
    image[:78] = 240
    image[:, :180] = 222
    for line in PINNED:
        cv2.putText(image, line.text, (line.box.x, line.box.y + 24),
                    cv2.FONT_HERSHEY_DUPLEX, .8, 15, 1, cv2.LINE_AA)
    image[120 + start // 2:240 + start // 2, -11:] = 130
    return thumbnail(cv2.cvtColor(image, cv2.COLOR_GRAY2BGR))


def _start():
    view = Viewport()
    view.observe(_sample(0), W, 0, 0)
    assert view.commit(view.plan(0), [*PINNED, *BODY])
    return view


@pytest.mark.parametrize('step', [.25, 3.25, 8.625, 35, 109.25])
def test_scroll_round_trip_stays_within_half_a_physical_row(step):
    view = _start()
    down = [i * step for i in range(1, min(45, int(451 / step)))]
    for i, y in enumerate([*down, *down[-2::-1], 0], 1):
        sample = _sample(y)
        delta = displacement(view.image, sample)
        assert delta
        view.observe(sample, W, delta, i * .02)
        assert isinstance(view.offset, int)
        assert abs(view.offset + y) <= .5
        assert set(PINNED).issubset(view.lines)
        actual = {line.text: line.box.y for line in view.lines}
        for row in BODY:
            if row.box.y - y >= 78:
                assert abs(actual[row.text] + y - row.box.y) <= .5
        assert view.plan(i * .02) is None
    assert view.plan(i * .02 + .3) is None
    assert set(view.lines) == set(PINNED + BODY)


def test_fractional_scroll_rejects_an_edited_number_and_reuses_unchanged_rows():
    edited = PAGE.copy()
    y = BODY[6].box.y
    edited[y:y + 30, 307:362] = 247
    cv2.putText(edited, "99", (311, y + 22), cv2.FONT_HERSHEY_DUPLEX, .76, 21, 1, cv2.LINE_AA)
    view = _start()
    sample = _sample(13.375, edited)
    dy = displacement(view.image, sample)
    assert dy == pytest.approx(-13.375, abs=.02)
    view.observe(sample, W, dy, .05)
    assert {row.text for row in view.lines} == {row.text for row in PINNED + BODY} - {"6"}
    assert view.plan(.3) is not None


def test_late_fractional_scan_follows_verified_text_and_does_not_claim_coverage():
    view = Viewport()
    view.observe(_sample(0), W, 0, 0)
    job = view.plan(0)
    sample = _sample(16.25)
    sample[298, 178] ^= 255
    view.observe(sample, W, displacement(view.image, sample), .03)
    assert view.commit(job, [*PINNED, *BODY])
    valid = {line.text: line.box.y for line in view.lines}
    assert valid['9'] == BODY[9].box.y - 16 and '6' not in valid
    sample = _sample(19.625)
    view.observe(sample, W, displacement(view.image, sample), .05)
    assert next(r for r in view.lines if r.text == '9').box.y == BODY[9].box.y - 20
    assert not view.views and not view.plan(.4).partial


def test_fractional_motion_scans_only_the_new_strip_after_settling():
    view = _start()
    sample = _sample(111.25)
    view.observe(sample, W, displacement(view.image, sample), .01)
    assert view.plan(.1) is None
    scan = view.plan(.3)
    assert scan.partial and H - 185 < scan.top < H - 55 and scan.bottom == H


def test_continuous_scroll_retries_once_body_disappears_despite_sticky_toolbar():
    view = Viewport()
    view.observe(_sample(0), W, 0, 0)
    view.commit(view.plan(0), [*PINNED, *BODY[:3]])
    attempts = []
    for i in range(1, 91):
        sample = _sample(i * 4)
        now = i * .02
        view.observe(sample, W, -4, now)
        scan = view.plan(now)
        if scan:
            assert not scan.partial and set(view.lines) == set(PINNED)
            attempts.append(now)
            if len(attempts) == 2:
                row = BODY[12]
                y = row.box.y - 4 * i
                late = OCRLine(row.text, Box(row.box.x, y, row.box.w, row.box.h))
                view.observe(_sample((i + 1) * 4), W, -4, now + .02)
                assert view.commit(scan, [*PINNED, late])
                assert next(r for r in view.lines if r.text == "12").box.y == y - 4
                break
    assert len(attempts) == 2
    assert attempts[0] >= view.MOTION_RETRY
    assert attempts[1] - attempts[0] >= view.MOTION_RETRY


def test_always_fixed_subtitles_do_not_trigger_periodic_recognition():
    view = Viewport()
    view.observe(_sample(0), W, 0, 0)
    view.commit(view.plan(0), PINNED)
    for i in range(1, 45):
        view.observe(_sample(i * 3), W, -3, i * .05)
        assert set(view.lines) == set(PINNED)
        assert view.plan(i * .05) is None
