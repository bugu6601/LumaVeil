"""Synthetic idle pages. No live capture, models or GUI are used."""
import cv2
import numpy as np
import pytest

from linguaglass.scroll import Viewport, displacement
from linguaglass.types import Box, OCRLine


TITLE = OCRLine("Open the gates", Box(21, 90, 232, 32))
SECOND = OCRLine("Profile", Box(24, 210, 96, 30))


def screen(kind="", color=238, title=TITLE):
    raw = np.full((320, 480), 238, np.uint8)
    if kind == "hover":
        raw[90:122, 21:253] = color
    elif kind == "caret":
        raw[93:114, 244:246] = color
    elif kind == "noise":
        raw[160, 200] = color
    elif kind == "motion":
        raw[70:144, 280:424] = color
    for row in (title, SECOND):
        cv2.putText(raw, row.text, (row.box.x + 6, row.box.y + 23),
                    0, .75, 24, 2, cv2.LINE_AA)
    return raw


def start(title=TITLE):
    view = Viewport()
    view.observe(screen(title=title), 480, 0, 0)
    assert view.commit(view.plan(0), [title, SECOND])
    return view


def local(job, row):
    b = row.box
    return OCRLine(row.text, Box(b.x, b.y - job.top, b.w, b.h))


@pytest.mark.parametrize("kind", ["hover", "caret", "noise", "motion"])
def test_stationary_clocks_and_hover_never_flash_or_reread_the_page(kind):
    view, calls = start(), 0
    for i in range(1, 21):
        sample = screen(kind, 238 if i % 2 == 0 else 201)
        now = i * .12
        view.observe(sample, 480, displacement(view.image, sample), now)
        assert view.lines == [TITLE, SECOND]
        job = view.plan(now)
        if job:
            calls += 1
            assert job.partial
            assert view.commit(job, [])  # simulate a missed label in the crop
            assert view.lines == [TITLE, SECOND]
    assert calls == 0 if kind == "noise" else 0 < calls < 10


def test_animation_coalesces_but_final_new_word_is_read_even_if_screen_stops():
    view = start()
    view.observe(screen("motion", 65), 480, 0, .02)
    first = view.plan(.02)
    assert first.partial and view.commit(first, [])
    label = OCRLine("Next", Box(305, 79, 90, 32))
    new = screen("motion", 182)
    cv2.putText(new, label.text, (310, 100), 0, .75, 21, 2)
    view.observe(new, 480, 0, .04)
    assert view.plan(.04) is None
    last = view.plan(.15)
    assert last.partial and view.commit(last, [local(last, label)])
    assert set(view.lines) == {TITLE, SECOND, label}


def test_two_distant_status_indicators_share_a_bounded_refresh():
    view, calls = start(), 0
    for i in range(1, 21):
        frame = screen()
        frame[2:17, 4:25] = i * 14 % 220
        frame[-26:-2, -44:-6] = i * 13 % 232
        view.observe(frame, 480, 0, i * .1)
        if job := view.plan(i * .1):
            calls += 1
            assert view.commit(job, [])
        assert view.lines == [TITLE, SECOND]
    assert 0 < calls < 10
    if view.dirty:
        assert view.plan(2.2) is not None


def test_after_scroll_old_coverage_does_not_cancel_a_stationary_recovery():
    view = start()
    initial = np.roll(screen(), 22, 0)
    view.observe(initial, 480, 22, .5)
    view.plan(.9)
    changed = OCRLine("Close the gates", TITLE.box)
    view.observe(np.roll(screen(title=changed), 22, 0), 480, 0, 1.1)
    job = view.plan(1.1)
    box = Box(21, 112, 232, 32)
    assert view.commit(job, [local(job, OCRLine(changed.text, box))])
    back = initial.copy()
    back[-5:, -7:] = 128
    view.observe(back, 480, 0, 1.6)
    assert view.recovery_pending
    job = view.plan(1.6)
    restored = OCRLine(TITLE.text, box)
    assert job and view.commit(job, [local(job, restored)])
    assert restored in view.lines


def test_static_full_scan_cannot_replace_exact_ink_with_jitter_or_ocr_noise():
    view = start()
    sample = screen()
    sample[:, 274:] = 42
    view.observe(sample, 480, 0, .1)
    job = view.plan(.1)
    assert not job.partial
    wrong = OCRLine("0pen th3 gates", Box(22, 87, 231, 32))
    assert not view.preview(job, [wrong])
    assert view.commit(job, [wrong])
    assert view.lines == [TITLE, SECOND]


def test_hover_with_a_changed_digit_gets_new_result_immediately():
    old = OCRLine("Chapter 18", TITLE.box)
    new = OCRLine("Chapter 19", TITLE.box)
    view = start(old)
    sample = screen("hover", 199, new)
    assert view.observe(sample, 480, 0, .01)
    assert view.lines == [SECOND] and view.recovery_pending
    job = view.plan(.01)
    assert job and view.commit(job, [local(job, new)])
    assert view.lines == [new, SECOND]


def test_unchanged_prefix_does_not_hide_new_words_to_its_right():
    view = start()
    current = screen()
    cv2.putText(current, "now", (267, 113), 0, .75, 24, 2)
    view.observe(current, 480, 0, .1)
    job = view.plan(.1)
    longer = OCRLine("Open the gates now", Box(21, 90, 330, 32))
    assert job.partial and view.commit(job, [local(job, longer)])
    assert view.lines == [longer, SECOND]


def test_small_fade_steps_cannot_keep_an_old_digit_forever():
    old = OCRLine("Chapter 18", TITLE.box)
    new = OCRLine("Chapter 19", TITLE.box)
    view = start(old)
    a, b = screen(title=old), screen(title=new)
    for step in range(1, 4):
        weight = step * .04
        image = cv2.addWeighted(a, 1 - weight, b, weight, 0)
        view.observe(image, 480, 0, .03 * step)
        job = view.plan(.03 * step)
        if job:
            break
    assert job and old not in view.lines


def test_caret_like_new_character_is_rechecked_and_can_replace_old_text():
    view = start()
    view.observe(screen("caret", 21), 480, 0, .01)
    assert TITLE in view.lines
    job = view.plan(.01)
    updated = OCRLine("Open the gates I", TITLE.box)
    assert job.partial and view.commit(job, [local(job, updated)])
    assert view.lines == [updated, SECOND]


def test_blinking_caret_with_a_distant_clock_survives_full_scan_misses():
    view = start()
    for i in range(1, 11):
        frame = screen("caret", 201 if i % 2 else 238)
        frame[-25:-5, -50:-5] = 32 + i * 20
        view.observe(frame, 480, 0, i * .5)
        job = view.plan(i * .5)
        assert not job.partial
        assert view.commit(job, [SECOND] if i % 2 else [TITLE, SECOND])
        assert view.lines == [TITLE, SECOND]
