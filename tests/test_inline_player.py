"""Playback regressions independent of any site, screen or network."""
import numpy as np
import pytest
from linguaglass.video import VideoViewport, VideoOptions, motion_bounds, join_caption_lines, Ink
from linguaglass.types import OCRLine,Box
from linguaglass.video_ocr import read_caption
from types import SimpleNamespace


def test_slow_ocr_never_starves_subtitles():
    view = VideoViewport(VideoOptions("video"),3072,1920)
    got = []
    for step in range(10):
        a = np.full((1920,480),step,np.uint8)
        view.watch(a,a,1.35*step)
        got.append(view.plan(1.35*step).caption)
    assert got == [True,False]*5


def test_moving_floating_player_stays_inside_selection():
    before = np.zeros((150,240),np.uint8)
    current = before.copy()
    current[115:142,175:225] = 63
    left,top,right,bottom = motion_bounds(before,current,3072,1920)
    assert 1700<left<=2240 and 1100<top<1472
    assert 2880<=right<=3072 and 1818<=bottom<=1920
    assert motion_bounds(before,before,3072,1920) is None


def test_wrapped_dialogue_and_manual_corrections():
    a = OCRLine("Do you remember",Box(41,155,290,35))
    b = OCRLine("where we met?",Box(51,191,270,34))
    assert join_caption_lines([a,b]) == [OCRLine("Do you remember where we met?",Box(41,155,290,70))]
    assert join_caption_lines([a,b],lambda text: "custom" if text==b.text else None)==[a,b]
    for text in ("Who knows?", "— over here"):
        c = OCRLine(text,b.box)
        assert join_caption_lines([a,c])==[a,c]


def test_animation_does_not_repeat_recognizer_for_verified_words(monkeypatch):
    box = Box(30,35,165,32)
    monkeypatch.setattr("linguaglass.video_ocr.proposals",lambda frame:[box])
    frame = np.zeros((120,240,3),np.uint8)
    known = Ink(frame,OCRLine("See you soon.",box))
    current = frame.copy()
    current[:23]=255
    def fail(*args):
        pytest.fail("No OCR needed for a verified line")
    assert read_caption(SimpleNamespace(_read_crops=fail),current,"en",False,fast=True,
                        known=(known,),original=current) == [known.row]


def test_local_detector_miss_retries_with_physical_coordinates(monkeypatch):
    monkeypatch.setattr("linguaglass.video_ocr.proposals",lambda frame:[])
    frame = np.zeros((720,1450,3),np.uint8)
    class Detector:
        def _read_crops(self,crops):
            raise AssertionError()
        def __call__(self,image):
            assert image.shape[:2]==(184,600)
            return [OCRLine("Go faster.",Box(23,53,145,19))]
    rows = read_caption(Detector(),frame,"en",False,fast=True,focus=(650,210,1250,610),retry=True)
    assert rows == [OCRLine("Go faster.",Box(673,479,145,19))]



def test_change_starts_ocr_before_clearing_the_current_line():
    view = VideoViewport(VideoOptions("video"),480,200)
    frame = np.full((200,480),50,np.uint8)
    row = OCRLine("Open the door",Box(12,120,155,32),.99)
    view.watch(frame,frame,0.)
    view.accept_video(view.plan(0.),[row],frame,frame)
    other = frame+35
    view.watch(other,other,.1)
    assert view.lines == [row] and view.plan(.1).caption
    view.watch(other,other,.13,False)
    assert view.lines == [row]
    view.watch(frame,frame,.16)
    assert view.lines == [row]
    view.watch(other,other,.20)
    view.watch(other,other,.26,False)
    assert not view.lines


def test_uncertain_short_word_above_caption_must_repeat():
    from linguaglass.video import VideoScan
    view = VideoViewport(VideoOptions("video"),1280,720)
    frame = np.zeros((720,1280),np.uint8)
    job = VideoScan(0,frame,0,500,False,fast=True,focus=(10,50,1200,490))
    a = OCRLine("Window",Box(24,115,95,20),.91)
    b = OCRLine("See you soon",Box(440,330,380,32),.94)
    view.accept_video(job,[a,b],frame,frame)
    assert view.lines == [b]
    view.accept_video(job,[a,b],frame,frame)
    assert view.lines == [a,b]



def test_interjection_beats_longer_sidebar_and_buttons(monkeypatch):
    boxes = [Box(2277,546,258,46),Box(62,492,593,101),Box(2416,264,124,36),
             Box(1083,290,106,55),Box(2368,438,153,56),Box(269,394,173,89)]
    monkeypatch.setattr('linguaglass.video_ocr.proposals',lambda frame:boxes)
    def read(crops):
        return SimpleNamespace(txts=["Wait!" if c.shape[1]==106 else "" for c in crops],
                               scores=[.99]*len(crops))
    original = np.zeros((672,3072,3),np.uint8)
    for hint in (None,Box(735,1532,800,43)):
        found = read_caption(SimpleNamespace(_read_crops=read),original,'en',False,
                             fast=True,top=1248,baseline=hint)
        assert found == [OCRLine("Wait!",boxes[3],.99)]



def test_single_flickering_period_does_not_replace_the_translation():
    view = VideoViewport(VideoOptions("video"),480,200)
    frame = np.full((200,480),50,np.uint8)
    row = OCRLine("Open the door",Box(12,120,155,32),.99)
    view.watch(frame,frame,0.)
    job = view.plan(0.)
    view.accept_video(job,[row],frame,frame)
    for _ in range(3):
        view.accept_video(job,[OCRLine(row.text+".",row.box)],frame,frame)
        assert view.lines == [row]
    for _ in range(2):
        view.accept_video(job,[OCRLine(row.text+"?",row.box)],frame,frame)
    assert view.lines[0].text.endswith("?")
