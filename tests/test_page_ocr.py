from types import SimpleNamespace

import numpy as np
import pytest

from linguaglass.ocr import OCRService
from linguaglass.ocr_decode import decode_ocr_result
from linguaglass.page_ocr import read_page
from linguaglass.workload import _subtitles


class Reader:
    use_rec = True
    text_score = .5

    def __init__(self, count):
        self.boxes = np.array([[[2, y], [42, y], [42, y + 10], [2, y + 10]]
                               for y in range(0, 20 * count, 20)])
        self.texts = [f"Row {i}" for i in range(count)]
        self.scores = [.95] * count
        self.groups = []
        self.detections = 0

    def __call__(self, sample, *, use_rec):
        self.detections += 1
        self.use_rec = use_rec
        assert not use_rec
        return SimpleNamespace(boxes=self.boxes)

    def crop_text_regions(self, sample, boxes):
        return [box[0, 1] // 20 for box in boxes]

    def recognize_txt(self, indices):
        self.groups.append(len(indices))
        return SimpleNamespace(txts=[self.texts[i] for i in indices],
                               scores=[self.scores[i] for i in indices])


@pytest.mark.parametrize("empty", [None, np.empty((0, 4, 2))])
def test_no_detections_skip_recognition_and_progress(empty):
    reader = Reader(0)
    reader.boxes = empty
    assert read_page(reader, None, 1, "en", pytest.fail) == []
    assert not reader.groups and reader.use_rec


def test_small_batch_preserves_both_score_thresholds_and_physical_coordinates():
    reader = Reader(8)
    reader.use_rec = False
    reader.text_score = .8
    reader.scores[:2] = [.75, .8]
    rows = read_page(reader, None, .5, "en", pytest.fail)
    assert reader.groups == [8] and reader.use_rec is False
    assert [row.text for row in rows] == reader.texts[1:]
    assert (rows[0].box.x, rows[0].box.y, rows[0].box.w) == (4, 40, 80)
    reader.text_score = .5
    reader.scores[0] = .59
    assert read_page(reader, None, .5, "en", None) == rows


def test_standalone_percentages_supply_only_high_confidence_counter_masks():
    reader = Reader(6)
    reader.texts = ["30％", "52.7%", "48", "Disk", "24%", "123abc"]
    reader.scores[:3] = [.95, .91, .82]
    reader.text_score = .92
    fields = []
    rows = read_page(reader, None, .5, "en", None, meters=fields)
    assert [line.text for line in rows] == ["Disk", "123abc"]
    assert [f.text for f in fields] == ["30％", "24%"]
    assert fields[1].box.y == 160
    assert read_page(reader, None, .5, "en", None) == rows


def test_progress_is_a_snapshot_and_never_repeats_the_final_result():
    reader = Reader(30)
    updates = []

    def progress(rows, done, total):
        updates.append((rows, done, total))

    result = read_page(reader, None, 1, "en", progress)
    assert reader.detections == 1 and reader.groups == [4, 12, 12, 2]
    assert [(len(rows), done, total) for rows, done, total in updates] == [
        (4, 4, 30), (16, 16, 30), (28, 28, 30)]
    assert [row.text for row in result] == reader.texts


def test_mixed_scripts_filter_before_the_forty_line_limit():
    reader = Reader(100)
    reader.texts[:40] = ["无关文字"] * 40
    reader.scores[40:44] = [.3] * 4
    updates = []

    def progress(rows, done, total):
        updates.append((len(rows), done, total))
        rows.clear()  # The consumer cannot change the worker's result.
        return True

    result = read_page(reader, None, 1, "en", progress)
    assert updates[0] == (0, 4, 100) and updates[4] == (8, 52, 100)
    assert [row.text for row in result] == reader.texts[44:84]
    assert sum(reader.groups) < len(reader.boxes)


def test_cancellation_does_not_start_more_recognition():
    reader = Reader(20)
    rows = read_page(reader, None, 1, "en", lambda *_: False)
    assert reader.groups == [4] and reader.use_rec
    assert [row.text for row in rows] == reader.texts[:4]


def test_detection_failure_preserves_engine_settings_and_propagates():
    class Broken(Reader):
        def __call__(self, sample, *, use_rec):
            self.use_rec = use_rec
            raise RuntimeError("driver failed")

    reader = Broken(1)
    with pytest.raises(RuntimeError, match="driver failed"):
        read_page(reader, None, 1, "en", None)
    assert reader.use_rec is True


def test_cpu_small_subtitle_and_page_with_same_engine():
    engine = OCRService(device="cpu").engine
    subtitle = _subtitles("en")
    expected = decode_ocr_result(engine(subtitle))
    assert len(expected) == 2
    assert read_page(engine, subtitle, 1, "en", pytest.fail) == expected
    page = np.vstack([subtitle] * 6)
    updates = []
    result = read_page(engine, page, 1, "en",
                       lambda rows, done, total: updates.append((len(rows), done, total)))
    assert updates == [(4, 4, 12)]
    assert [row.text for row in result] == [row.text for row in expected] * 6
    assert decode_ocr_result(engine(subtitle)) == expected
