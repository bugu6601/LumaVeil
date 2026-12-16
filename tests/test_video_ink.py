"""Native-pixel checks on synthetic scrolling texture, without a desktop or model."""
import cv2
import numpy as np
import pytest

from linguaglass.types import OCRLine, Box
from linguaglass.video import Ink, VideoOptions, VideoViewport


TEXT = "Make sure you turn ON the hallway light."
ROW = OCRLine(TEXT, Box(12, 14, 492, 36), .99)


def picture(t, text=TEXT, fg=(250, 250, 250), bg=(7, 7, 7), alpha=False):
    # The same glyphs stand over many moving highlights. A broad luminance
    # threshold alone picks them up as if they were unstable letter strokes.
    rng = np.random.default_rng(t)
    blocks = rng.integers(24, 230, (10, 42, 3), np.uint8)
    image = cv2.resize(blocks, (632, 64), interpolation=cv2.INTER_CUBIC)
    detail = rng.integers(-24, 24, (64, 632, 1), np.int16)
    image = np.clip(image + detail, 0, 255).astype(np.uint8)
    if text:
        for color, thickness in ((bg, 5), (fg, 2)):
            cv2.putText(image, text, (18, 40), cv2.FONT_HERSHEY_SIMPLEX,
                        .85, color, thickness, cv2.LINE_AA)
    if alpha:
        image = cv2.cvtColor(image, cv2.COLOR_BGR2BGRA)
        image[:, :, 3] = (t * 71) % 256
    return image


@pytest.mark.parametrize("fg,bg", [((250, 250, 250), (8, 8, 8)),
                                    ((27, 223, 255), (8, 8, 8)),
                                    ((14, 14, 14), (225, 225, 225))])
@pytest.mark.parametrize("alpha", [True, False])
def test_textures_are_not_letters(fg, bg, alpha):
    ref = Ink(picture(0, fg=fg, bg=bg, alpha=alpha), ROW)
    for tick in range(1, 12):
        assert ref.matches(picture(tick, fg=fg, bg=bg, alpha=alpha))
    assert not ref.matches(picture(12, "", fg, bg, alpha))
    assert not ref.matches(picture(13, TEXT.replace("ON", "NO"), fg, bg, alpha))


def test_native_stroke_recheck_after_slow_recognition_and_clearing():
    view = VideoViewport(VideoOptions("video"), 632, 64)
    first, later = picture(1), picture(4)
    view.watch(first[:, :, 0], first, 0)
    job = view.plan(0)
    view.watch(later[:, :, 0], later, .3)
    view.accept_video(job, [ROW], first, later)
    assert view.lines == [ROW]
    for tick in range(5, 12):
        current = picture(tick)
        view.watch(current[:, :, 0], current, tick*.1)
        assert view.lines == [ROW]
    for tick in range(12, 14):
        gone = picture(tick, "")
        view.watch(gone[:, :, 0], gone, tick*.1)
    assert not view.lines


def test_dark_type_on_bright_background():
    def dark(t, text):
        gray = np.random.default_rng(t).integers(140, 255, (64, 632), np.uint8)
        cv2.putText(gray, text, (18, 40), cv2.FONT_HERSHEY_SIMPLEX, .85, 6, 2, cv2.LINE_AA)
        return gray
    ref = Ink(dark(0, TEXT), ROW)
    assert ref.matches(dark(1, TEXT))
    assert not ref.matches(dark(2, ""))
    assert not ref.matches(dark(3, TEXT.replace("ON", "NO")))


def test_compressed_frames_do_not_erase_small_letters():
    def compressed(t, text=TEXT):
        frame = picture(t, text, (14, 14, 14), (225, 225, 225))
        ok, payload = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 40])
        assert ok
        return cv2.imdecode(payload, cv2.IMREAD_COLOR)
    ref = Ink(compressed(0), ROW)
    for tick in range(1, 12):
        assert ref.matches(compressed(tick))
    assert not ref.matches(compressed(12, TEXT.replace("ON", "NO")))
    assert not ref.matches(compressed(13, ""))



def test_local_distortion_has_bounded_grace_and_does_not_validate_stale_results():
    view = VideoViewport(VideoOptions("video"),632,64)
    first = picture(1)
    view.watch(first[:,:,0],first,0)
    view.accept_video(view.plan(0),[ROW],first,first)
    similar = picture(3,TEXT.replace("ON","NO"))
    assert not view.anchors[0].matches(similar)
    assert view.anchors[0].matches(similar,coarse=True)
    view.watch(similar[:,:,0],similar,.2)
    view.watch(similar[:,:,0],similar,.29,False)
    assert view.lines == [ROW]
    view.watch(similar[:,:,0],similar,.38,False)
    assert not view.lines
