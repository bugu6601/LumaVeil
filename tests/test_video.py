"""Video mode transitions and native-pixel subtitle retention. No monitor or model needed."""
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from linguaglass.types import OCRLine, Box
from linguaglass.video import VideoGate, VideoOptions, VideoViewport
from linguaglass.video_ui import read_options
from linguaglass.video_ocr import read_caption


def test_band_bounds_and_existing_crops():
    assert VideoOptions().band(1920, 1080) == (702,1080)
    assert VideoOptions("game").band(1280, 720) == (374,720)
    assert VideoOptions("video").band(1920, 400) == (0,400)
    assert VideoOptions("custom", top=12, bottom=42).band(1920, 1081) == (129,455)
    with pytest.raises(ValueError):
        VideoOptions("custom", top=35, bottom=39)


def test_gate_rejects_sidebar_and_scroll_exits():
    g = VideoGate(VideoOptions())
    sample = np.zeros((48,80), np.uint8)
    for i in range(10):
        sample[:,:13] = (i%2)*255
        assert not g.update(sample,0,i*.08)
    for i in range(4):
        sample[:] = (i%2)*255
        g.update(sample,0,1+i*.08)
    assert g.active
    assert not g.update(sample,None,1.4,wheel=True)
    assert not g.update(sample,12,1.5)


@pytest.mark.parametrize("scene,votes", [("game",2),("auto",3)])
def test_motion_then_still(scene,votes):
    g = VideoGate(VideoOptions(scene))
    for i in range(votes+1):
        a = np.full((48,80), (i%2)*255, np.uint8)
        assert g.update(a,0,i*.08) == (i==votes)
    assert not g.update(a,None,2)
    assert VideoGate(VideoOptions("video")).update(a,None,1,True)
    assert not VideoGate(VideoOptions("page")).update(a,0,1)


def test_game_camera_pan_and_actual_scroll_are_distinct():
    g = VideoGate(VideoOptions("game"))
    for i in range(4):
        sample = np.full((48,80),(i%2)*255,np.uint8)
        g.update(sample,-20,i*.08)
    assert g.active and not g.update(sample,-20,.45,True)


def test_top_animation_does_not_requeue_static_band():
    view = VideoViewport(VideoOptions("video"),1280,720)
    sample = np.zeros((720,480),np.uint8)
    view.watch(sample,sample,0)
    assert view.plan(0).caption and not view.plan(.1).caption
    changed = sample.copy()
    changed[:100] = 255
    view.watch(changed,changed,.5)
    assert view.plan(.5) is None
    assert not view.plan(.9).caption


def _image(text="Open the door"):
    frame = np.zeros((200,480,3), np.uint8)
    cv2.putText(frame,text,(20,165),cv2.FONT_HERSHEY_SIMPLEX,.8,(255,255,255),2)
    return frame


def _locked():
    view = VideoViewport(VideoOptions("video"),480,200)
    frame = _image()
    view.watch(frame[:,:,0],frame,0.)
    job = view.plan(0.)
    row = OCRLine("Open the door", Box(19,139,188,36), .99)
    view.accept_video(job, [row],frame,frame)
    assert view.lines == [row]
    return view, frame, row


def test_deferred_stroke_check_when_a_change_ends_before_next_tick():
    view, frame, row = _locked()
    view.watch(frame[:,:,0],frame,.1)
    blank = _image("")
    view.watch(blank[:,:,0],blank,.11)
    view.watch(blank[:,:,0],blank,.15,False)
    assert view.lines == [row]
    assert view.watch(blank[:,:,0],blank,.2,False)
    assert not view.lines and view.plan(.2).caption


def test_longer_line_not_held_by_shared_prefix():
    view, old, row = _locked()
    frame = _image("Open the door NOW")
    view.watch(frame[:,:,0],frame,.6)
    new = OCRLine("Open the door NOW",Box(19,139,280,36),.99)
    view.accept_video(view.plan(.6),[new],frame,frame)
    assert view.lines == [new]
    assert view.band_hits == 1


def test_pause_and_resume_only_keep_verified_rows():
    from linguaglass.pipeline import Pipeline
    p = Pipeline()
    try:
        p._view, frame, row = _locked()
        p._frame = (1,1,0.,frame)
        s = SimpleNamespace(video=VideoOptions(), token=1)
        p._video_change(s,frame[:,:,0],frame,None,2.,False)
        assert p._view.lines == [row] and not p._video_gate.active
        assert isinstance(p._view,VideoViewport)
        p._video_change(s,frame[:,:,0],frame,0,2.1,False)
        assert p._video_gate.active
        assert isinstance(p._view,VideoViewport) and p._view.lines == [row]
        blank = _image("")
        p._video_change(s,blank[:,:,0],blank,0,2.2,True)
        assert p._view.lines == []
    finally:
        p.shutdown()


def test_late_recognition_cannot_restore_stale_caption():
    view,frame,row = _locked()
    blank = _image("")
    view.watch(blank[:,:,0],blank,.1)
    view.watch(blank[:,:,0],blank,.2)
    view.accept_video(view.plan(.2),[row],frame,blank)
    assert not view.lines


def test_custom_region_does_not_consume_the_last_change_above_or_below():
    view = VideoViewport(VideoOptions("custom",top=28,bottom=65),1280,720)
    arr = np.zeros((720,1280),np.uint8)
    reads = []
    for i in range(51):
        if i==10:
            arr = arr+99
        view.watch(arr,arr,i*.05,changed=i in (0,10))
        job = view.plan(i*.05)
        if job:
            reads.append((i,job))
    areas = [(j.top,j.bottom) for i,j in reads if i>=10]
    assert (0,243) in areas and (426,720) in areas and (201,468) in areas
    assert len(reads) == 5


def test_dense_band_falls_back_even_with_six_confident_proposals(monkeypatch):
    boxes = [Box(2,i*25,80,19) for i in range(6)]
    monkeypatch.setattr("linguaglass.video_ocr.proposals", lambda frame: boxes)
    tail = OCRLine("Last sentence", Box(2,213,180,21),.99)
    class Engine:
        def _read_crops(self,crops):
            return SimpleNamespace(txts=["Menu item"]*len(crops),scores=[.99]*len(crops))
        def __call__(self,frame):
            return [tail]
    assert tail in read_caption(Engine(), np.zeros((300,700,3),np.uint8), "en")


def test_options_persist_but_speech_and_files_never_autostart(tmp_path):
    from test_glass import _open
    with _open(tmp_path/"local.ini") as w:
        w.open_video()
        dlg = w.video_dialog
        assert not dlg.audio.is_running() and w.video_options == VideoOptions()
        dlg.scene.setCurrentIndex(dlg.scene.findData("custom"))
        dlg.backend.setCurrentIndex(dlg.backend.findData("dxgi"))
        dlg.top.setCurrentIndex(dlg.top.findData(40))
        dlg.bottom.setCurrentIndex(dlg.bottom.findData(42))
        dlg.apply_button.click()
        assert w.video_options == VideoOptions() and dlg.isVisible()
        dlg.bottom.setCurrentIndex(dlg.bottom.findData(78))
        dlg.apply_button.click()
        w.settings.setValue("video/external","audio")
        assert w.video_options == read_options(w.settings) == VideoOptions("custom","dxgi",40,78)
        w.settings.setValue("video/scene","invalid")
        assert read_options(w.settings) == VideoOptions()
