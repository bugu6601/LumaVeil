"""Vertical tracking, strip recognition, cache reuse and stale results."""
import threading
import time

import cv2
import numpy as np
import pytest

from linguaglass.pipeline import Pipeline
from linguaglass.scroll import Viewport, displacement, thumbnail
from linguaglass.types import Box, CaptureRegion, OCRLine


HEIGHT, WIDTH = 440, 640
HEADER = OCRLine("Pinned", Box(12, 4, 130, 28))
SIDEBAR = OCRLine("Side", Box(510, 162, 90, 28))


def frame(offset=0):
    """Repeated text with a small distinguishing number, header and side rail."""
    page = np.full((HEIGHT, WIDTH, 3), 249, dtype=np.uint8)
    for i in range(40):
        y = 57 + i * 48 - offset
        cv2.putText(page, f"Read chapter {i:02d} and follow the signs.", (15, y + 21),
                    cv2.FONT_HERSHEY_DUPLEX, .65, (22, 42, 65), 1, cv2.LINE_AA)
    page[:40] = 219
    page[:, 490:] = 229
    for row in (HEADER, SIDEBAR):
        b = row.box
        cv2.putText(page, row.text, (b.x, b.y + 21), 0, .7, (10, 10, 10), 1, cv2.LINE_AA)
    return page


def rows(offset=0):
    return [HEADER, SIDEBAR] + [
        OCRLine(f"Chapter {i}", Box(15, 57 + i * 48 - offset, 438, 28))
        for i in range(40) if 40 <= 57 + i * 48 - offset <= HEIGHT - 28
    ]


def initial():
    tracker = Viewport()
    tracker.observe(thumbnail(frame()), WIDTH, 0, 0)
    assert tracker.commit(tracker.plan(0), rows())
    return tracker


@pytest.mark.parametrize("step", [1, 2, 8, 48, 101, 192])
def test_scroll_matches_both_directions_and_keeps_pinned_elements(step):
    tracker = initial()
    a, b = thumbnail(frame()), thumbnail(frame(step))
    assert displacement(a, b) == -step
    assert displacement(b, a) == step
    assert tracker.observe(b, WIDTH, -step, 1)
    assert HEADER in tracker.lines and SIDEBAR in tracker.lines
    chapter = next(row for row in tracker.lines if row.text == "Chapter 5")
    assert chapter.box.y == 57 + 5 * 48 - step
    assert tracker.plan(1.08) is None
    assert tracker.observe(a, WIDTH, step, 1.1)
    assert tracker.plan(1.5) is None
    assert set(tracker.lines) == set(rows())


def test_new_content_uses_physical_coordinates_and_discards_clipped_rows():
    tracker = initial()
    tracker.observe(thumbnail(frame(96)), WIDTH, -96, 1)
    scan = tracker.plan(1.3)
    assert scan.partial and 0 < scan.top < HEIGHT and scan.bottom == HEIGHT
    fresh = OCRLine("Chapter 9", Box(15, 393 - scan.top, 438, 28))
    partial = OCRLine("Truncated", Box(15, HEIGHT - scan.top - 8, 255, 8))
    assert tracker.commit(scan, [fresh, partial])
    by_text = {line.text: line.box for line in tracker.lines}
    assert by_text["Chapter 9"].y == 393
    assert "Truncated" not in by_text
    assert "Chapter 0" not in by_text
    assert HEADER in tracker.lines
    tracker.observe(thumbnail(frame()), WIDTH, 96, 1.5)
    assert tracker.plan(1.9) is None
    assert set(tracker.lines) == set(rows())


def test_stale_scan_and_navigation_never_restore_old_positions():
    tracker = initial()
    tracker.observe(thumbnail(frame(96)), WIDTH, -96, 1)
    stale = tracker.plan(1.3)
    tracker.observe(thumbnail(frame(144)), WIDTH, -48, 1.4)
    active = list(tracker.lines)
    assert not tracker.commit(stale, rows(96))
    assert tracker.lines == active
    tracker.observe(np.zeros_like(tracker.image), WIDTH, 0, 1.45)
    assert not tracker.lines and not tracker.views
    assert not tracker.plan(1.5).partial


def test_clipped_row_is_revisited_when_only_whitespace_scrolls_into_view():
    tracker = Viewport()
    blank = np.full((220, 320), 249, dtype=np.uint8)
    tracker.observe(blank, 320, 0, 0)
    tracker.commit(tracker.plan(0), [])
    edge = blank.copy()
    edge[202:220, 15:155] = 20
    tracker.observe(edge, 320, -40, 1)
    scan = tracker.plan(1.3)
    tracker.commit(scan, [OCRLine("Clipped", Box(15, 202 - scan.top, 140, 18))])
    assert not tracker.lines
    shifted = blank.copy()
    shifted[182:200] = edge[202:220]
    tracker.observe(shifted, 320, -20, 2)
    second = tracker.plan(2.3)
    assert second is not None and second.partial
    tracker.commit(second, [OCRLine("Complete", Box(15, 182 - second.top, 140, 18))])
    assert tracker.lines[0].text == "Complete"


def test_scrollbar_fade_does_not_force_full_scan():
    tracker = initial()
    current = thumbnail(frame(144))
    tracker.observe(current, WIDTH, -144, 1)
    fading = current.copy()
    fading[:, -4:] = 100
    tracker.observe(fading, WIDTH, 0, 1.05)
    assert tracker.plan(1.10) is None
    assert tracker.plan(1.3).partial


def test_hover_reverting_restores_line_without_another_scan():
    tracker = initial()
    tracker.observe(thumbnail(frame(48)), WIDTH, -48, 1)
    normal = thumbnail(frame())
    tracker.observe(normal, WIDTH, 48, 1.1)
    hover = normal.copy()
    hover[65:73, 20:40] = 120
    tracker.observe(hover, WIDTH, 0, 1.2)
    assert len(tracker.lines) < len(rows())
    tracker.observe(normal, WIDTH, 0, 1.25)
    assert set(tracker.lines) == set(rows())
    assert tracker.plan(1.6) is None


def test_initial_page_jump_before_first_scroll_clears_stale_text():
    tracker = initial()
    tracker.observe(np.zeros_like(tracker.image), WIDTH, 0, 1)
    assert not tracker.lines
    assert not tracker.plan(1.1).partial


def test_still_and_unrelated_frames_are_not_scrolls():
    a = thumbnail(frame())
    assert displacement(a, a.copy()) is None
    assert displacement(a, np.zeros_like(a)) == 0
    assert displacement(a, 255 - a) == 0
    tracker = initial()
    tracker.observe(a, WIDTH, None, 5)
    assert tracker.plan(5) is None


def test_returning_to_changed_text_does_not_restore_previous_ink():
    tracker = initial()
    tracker.observe(thumbnail(frame(144)), WIDTH, -144, 1)
    changed = frame()
    changed[57:85, 15:440] = 249
    cv2.putText(changed, "Read chapter 99 and follow the signs.", (15, 78),
                cv2.FONT_HERSHEY_DUPLEX, .65, (22, 42, 65), 1, cv2.LINE_AA)
    tracker.observe(thumbnail(changed), WIDTH, 144, 1.1)
    assert "Chapter 0" not in {line.text for line in tracker.lines}
    assert tracker.plan(1.4) is not None


def test_translation_arrives_during_scroll_and_uses_current_geometry(qt_application):
    started, resume = threading.Event(), threading.Event()
    requests = []

    class Capture:
        image = frame()

        def grab(self, _):
            return self.image

        def close(self):
            pass

    class Translate:
        def translate(self, texts):
            requests.extend(texts)
            started.set()
            resume.wait(4)
            return ["第六章" for _ in texts]

    def wait(predicate):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            qt_application.processEvents()
            if predicate():
                return
            time.sleep(.005)
        pytest.fail("Timed out waiting for pipeline")

    capture = Capture()
    original = next(r for r in rows() if r.text == "Chapter 5")
    received = []
    pipeline = Pipeline(ocr_factory=lambda: lambda image: [original] if len(image) == HEIGHT else [],
                        translator_factory=Translate, capture_factory=lambda: capture)
    pipeline.lines_ready.connect(received.append)
    try:
        pipeline.start(CaptureRegion(0, 0, WIDTH, HEIGHT), 100)
        wait(started.is_set)
        capture.image = frame(48)
        wait(lambda: received[-1] and received[-1][0].box.y == original.box.y - 48)
        resume.set()
        wait(lambda: received[-1] and received[-1][0].text == "第六章")
        assert received[-1][0].box.y == original.box.y - 48
        assert requests == ["Chapter 5"]
    finally:
        resume.set()
        pipeline.shutdown()


def test_small_scroll_updates_screen_preview_and_pip_without_duplicate_history(
        qt_application, monkeypatch, tmp_path):
    from PySide6.QtCore import QSettings
    from linguaglass import app
    from linguaglass.devices import Inventory
    from linguaglass.types import TranslatedLine

    settings = QSettings(str(tmp_path / "scroll.ini"), QSettings.IniFormat)
    monkeypatch.setattr(app, "QSettings", lambda *_: settings)
    monkeypatch.setattr(app.GlobalHotkeys, "start", lambda *_: [])
    monkeypatch.setattr(app.MainWindow, "physical_rect", lambda *_: (0, 0, 1920, 1080))
    window = app.MainWindow(inventory=Inventory())
    try:
        window.running = True
        window.pipeline._view = initial()
        window.overlay.resize(960, 650)
        window.overlay.region = Box(100, 125, WIDTH / 2, HEIGHT / 2)
        window.pip.transparent = False
        monkeypatch.setattr(window, "current_screen",
                            lambda: type("Screen", (), {"devicePixelRatio": lambda _: 2})())
        for scroll in (0, 1, 2, 96, 0):
            tracker = window.pipeline._view
            current = thumbnail(frame(scroll))
            tracker.observe(current, WIDTH, displacement(tracker.image, current), 2)
            window.on_lines([TranslatedLine(row.text, "中文", row.box) for row in tracker.lines])
            line = next(r for r in window.pip.lines if r.source == "Chapter 5")
            assert line.box.y == 297 - scroll
            for overlay in (window.overlay, window.pip.overlay, window.preview.overlay):
                box = next(b for l, b in overlay.placed if l.source == "Chapter 5")
                assert box.y == 125 + (297 - scroll) / 2
        assert window.history.toPlainText().count("Chapter 0") == 1
    finally:
        window.close()
