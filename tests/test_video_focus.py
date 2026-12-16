"""Moving images can have a still subtitle strip outside the motion bounds."""
from types import SimpleNamespace

import cv2
import numpy as np

from linguaglass.scroll import thumbnail
from linguaglass.video import VideoOptions, VideoViewport
from linguaglass.video_ocr import read_caption


TITLE = "English Lessons"
CAPTION = "Open the door to continue."


def _frame(tick):
    frame = np.full((720, 1280, 3), 33, np.uint8)
    frame[170:510, 180:1100] = 35 if tick % 2 == 0 else 90
    cv2.putText(frame, TITLE, (320, 500), cv2.FONT_HERSHEY_SIMPLEX,
                1, (240, 240, 240), 2, cv2.LINE_AA)
    if tick >= 3:
        cv2.putText(frame, CAPTION, (430, 671), cv2.FONT_HERSHEY_SIMPLEX,
                    1, (245, 245, 245), 2, cv2.LINE_AA)
    return frame


class _Recognizer:
    def _read_crops(self, crops):
        # Keep the real proposal and crop path. The synthetic title and
        # caption have distinct aspect ratios even when locally upscaled.
        labels = [CAPTION if c.shape[1] > 9*c.shape[0] else TITLE for c in crops]
        return SimpleNamespace(txts=labels, scores=[.99]*len(crops))


def test_still_caption_below_moving_picture_with_title():
    view = VideoViewport(VideoOptions("video"), 1280, 720)
    engine = _Recognizer()
    focused = False
    for tick in range(14):
        frame = _frame(tick)
        now = tick * .22
        view.watch(thumbnail(frame), frame, now)
        job = view.plan(now)
        if job is None:
            continue
        focused |= view.focus is not None
        rows = read_caption(engine, frame[job.top:job.bottom], "en", fast=job.fast,
                            focus=job.focus, known=job.known, original=frame, top=job.top,
                            retry=job.retry, baseline=job.baseline)
        view.accept_video(job, rows, frame, frame)
        if tick < 3:
            assert [r.text for r in view.lines] == [TITLE]
    assert focused
    assert any(r.text == CAPTION and r.box.y > 620 for r in view.lines)
