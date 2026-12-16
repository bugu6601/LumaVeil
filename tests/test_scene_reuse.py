"""Exercise screen reuse on the real capture, OCR and translation clocks."""
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import numpy as np
import pytest

from linguaglass.languages import DEFAULT_PAIR
from linguaglass.pipeline import Pipeline
from linguaglass.types import Box, CaptureRegion, OCRLine
from linguaglass.visual_cache import VisualCache


REGION = CaptureRegion(0, 0, 640, 180)
LABELS = {100: "North gate", 160: "Inventory", 220: "South gate"}
WORDS = {"North gate": "北门", "Inventory": "物品栏", "South gate": "南门"}
VALUES = {110: "18.0 MB", 170: "18.1 MB", 230: "18.2 MB", 140: "543", 200: "Inventory"}


def screen(label=100, value=110, *, background=30, y=22):
    """Encode synthetic text with different intensities, including in OCR crops."""
    pixels = np.full((REGION.height, REGION.width, 3), background, np.uint8)
    pixels[y:y + 18, 24:172] = label
    pixels[112:128, 352:452] = value
    return pixels


A = screen()
B = screen(160, background=60, y=52)
C = screen(220, background=80)


@pytest.fixture
def scene(qt_application):
    s = SimpleNamespace(pixels=A, scans=[], calls=[], paints=[], errors=[], release=Event())
    s.release.set()

    class Capture:
        def grab(self, region):
            return s.pixels

        def close(self):
            pass

    def read(frame):
        rows = []
        for x, width, height, codes in ((24, 148, 18, LABELS), (352, 100, 16, VALUES)):
            column = frame[:, x, 0]
            hits = np.flatnonzero(column != frame[0, 0, 0])
            if hits.size:
                y = int(hits[0])
                rows.append(OCRLine(codes[column[y]], Box(x, y, width, height)))
        s.scans.append(tuple(r.text for r in rows))
        assert s.release.wait(5)
        return rows

    class Translator:
        def translate(self, batch):
            s.calls.extend(batch)
            return [WORDS[text] for text in batch]

    def wait(condition):
        deadline = monotonic() + 4
        while monotonic() < deadline:
            qt_application.processEvents()
            assert not s.errors
            if condition():
                return
            sleep(.003)
        pytest.fail(f"scans={s.scans}, calls={s.calls}, paints={s.paints[-4:]}")

    def expect(text, y=22):
        wait(lambda: s.paints and s.paints[-1] == [(text, y)])

    s.wait, s.expect = wait, expect
    pipe = s.pipe = Pipeline(capture_factory=Capture, ocr_factory=lambda: read,
                             translator_factory=Translator)
    pipe.error.connect(s.errors.append)
    pipe.lines_ready.connect(lambda rows: s.paints.append([(r.text, r.box.y) for r in rows]))
    try:
        pipe.start(REGION, 20)
        expect("北门")
        yield s
        assert not s.errors
    finally:
        s.release.set()
        pipe.shutdown()


def test_exact_return_restores_text_and_coordinates_without_ocr_or_translation(scene):
    scene.pixels = B
    scene.expect("物品栏", 52)
    scene.pixels = A
    scene.expect("北门")
    serial = scene.pipe._serial
    scene.wait(lambda: scene.pipe._serial >= serial + 3)
    assert scene.pipe._metrics["visual_hits"] == 1
    assert scene.scans == [("North gate", "18.0 MB"), ("Inventory", "18.0 MB")]
    assert scene.calls == ["North gate", "Inventory"]


def test_exact_return_while_ocr_busy_discards_late_screen(scene):
    scene.release.clear()
    scene.pixels = C
    scene.wait(lambda: len(scene.scans) == 2)
    assert scene.scans[-1][0] == "South gate"
    scene.pixels = A
    scene.wait(lambda: scene.pipe._metrics.get("visual_hits") == 1)
    scene.expect("北门")
    scene.release.set()
    scene.wait(lambda: scene.pipe._scan_token is None)
    assert scene.calls == ["North gate"]
    assert scene.pipe._detected[0].text == "North gate"
    assert all(("南门", 22) not in paint for paint in scene.paints)


def test_restarting_and_editing_glossary_invalidate_screen_but_keep_model_text(scene):
    pipe = scene.pipe
    scene.pixels = B
    scene.expect("物品栏", 52)
    corrected = {"North gate": "北大门"}
    pipe.set_glossary(DEFAULT_PAIR, corrected, personal=corrected)
    scene.pixels = A
    scene.expect("北大门")
    assert len(scene.scans) == 3
    scene.pixels = B
    scene.expect("物品栏", 52)
    pipe.stop()
    pipe.start(REGION, 20)
    scene.expect("物品栏", 52)
    scene.pixels = A
    scene.expect("北大门")
    assert len(scene.scans) == 6
    pipe.set_glossary(DEFAULT_PAIR, {})
    scene.expect("北门")
    assert len(scene.scans) == 6
    assert scene.calls == ["North gate", "Inventory"]


def test_hidden_counter_changes_coalesce_then_recheck_even_after_stopping(scene, monkeypatch):
    # Control the deadline independently of machine load. Boundary tests use
    # the real 450 ms setting in test_visual_cache.py.
    monkeypatch.setattr(VisualCache, "RECHECK", 30.)
    for value in (170, 230):
        skips = scene.pipe._metrics.get("counter_skips", 0)
        scene.pixels = screen(value=value)
        scene.wait(lambda: scene.pipe._metrics.get("counter_skips", 0) >= skips + 2)
        assert len(scene.scans) == 1
    monkeypatch.setattr(VisualCache, "RECHECK", 0.)
    scene.wait(lambda: [row.text for row in scene.pipe._protected] == ["18.2 MB"])
    assert scene.scans == [("North gate", "18.0 MB"), ("North gate", "18.2 MB")]
    assert scene.calls == ["North gate"]
    assert all(paint in ([], [("北门", 22)]) for paint in scene.paints)


def test_label_change_outside_counter_interrupts_deferment(scene, monkeypatch):
    monkeypatch.setattr(VisualCache, "RECHECK", 30.)
    scene.pixels = screen(value=170)
    scene.wait(lambda: scene.pipe._metrics.get("counter_skips", 0) >= 1)
    scene.pixels = screen(label=220, value=230)
    scene.expect("南门")
    assert scene.calls == ["North gate", "South gate"]
    assert len(scene.scans) == 2
    assert "South gate" in scene.scans[-1]


def test_a_plain_number_replaced_by_words_is_not_hidden_indefinitely(scene, monkeypatch):
    monkeypatch.setattr(VisualCache, "RECHECK", 30.)
    # No visible translations left. This must still trigger a timed recheck.
    scene.pixels = screen(label=60, value=140, background=60)
    scene.wait(lambda: [row.text for row in scene.pipe._protected] == ["543"])
    scene.pixels = screen(label=60, value=200, background=60)
    scene.wait(lambda: scene.pipe._metrics.get("counter_skips", 0) >= 2)
    assert scene.scans[-1] == ("543",)
    monkeypatch.setattr(VisualCache, "RECHECK", 0.)
    scene.expect("物品栏", 112)
    assert scene.calls == ["North gate", "Inventory"]


@pytest.mark.parametrize("already_scanning", [False, True])
def test_correcting_deferred_counter_never_paints_the_previous_value(scene, monkeypatch, already_scanning):
    monkeypatch.setattr(VisualCache, "RECHECK", 30.)
    scene.pixels = screen(value=170)
    scene.wait(lambda: scene.pipe._metrics.get("counter_skips", 0) >= 1)
    scene.release.clear()
    if already_scanning:
        monkeypatch.setattr(VisualCache, "RECHECK", 0.)
        scene.wait(lambda: len(scene.scans) == 2)
    corrections = {"18.0 MB": "旧读数", "18.1 MB": "新读数"}
    scene.pipe.set_glossary(DEFAULT_PAIR, corrections, personal=corrections)
    scene.wait(lambda: len(scene.scans) == 2)
    serial = scene.pipe._serial
    scene.wait(lambda: scene.pipe._serial >= serial + 3)
    assert scene.paints[-1] == [("北门", 22)]
    scene.release.set()
    scene.wait(lambda: scene.paints[-1] == [("北门", 22), ("新读数", 112)])
    assert all(("旧读数", 112) not in paint for paint in scene.paints)
    assert scene.calls == ["North gate"]
