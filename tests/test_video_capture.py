"""Backend routing and native texture tests. No actual display is accessed."""
import ctypes as ct

import numpy as np
import pytest
from mss.exception import ScreenShotError

from linguaglass import video_capture as capture
from linguaglass import video_capture_native as native


REGION = {"left": -130, "top": 115, "width": 80, "height": 48}


class Fake:
    def __init__(self):
        self.protected = False
        self.closed = 0
        self.image = np.zeros((48, 80, 4), "uint8")
        self.image[:, :, 3] = 255
        self.error = None

    def grab(self, region):
        assert not self.closed
        if self.error:
            raise self.error
        return self.image

    def close(self):
        self.closed += 1


@pytest.mark.parametrize("prefer,mode,first", [
    (True, "auto", "wgc"), (False, "auto", "mss"), (False, "wgc", "wgc"),
    (True, "mss", "mss"), (True, "dxgi", "dxgi"),
])
def test_preference_and_explicit_choice(prefer, mode, first, monkeypatch):
    calls = []

    def create(backend, region):
        calls.append((backend, region))
        return source

    source = Fake()
    monkeypatch.setattr(capture, "_create", create)
    stream = capture.VideoCapture(mode, prefer_video=prefer)
    assert not calls
    for _ in range(4):
        assert stream.grab(REGION) is source.image
        assert stream.backend == first and not stream.notice
    assert calls == [(first, REGION)]
    stream.close()
    stream.close()
    assert source.closed == 1


def test_failed_provider_is_released_before_falling_back(monkeypatch):
    calls = []
    streams = [Fake(), Fake()]
    streams[0].error = OSError("device lost")

    def create(backend, region):
        calls.append(backend)
        if backend == "wgc":
            raise AttributeError("unsupported API")
        if backend == "mss":
            assert streams[0].closed == 1
        return streams[backend == "mss"]

    monkeypatch.setattr(capture, "_create", create)
    stream = capture.VideoCapture()
    assert stream.grab(REGION) is streams[1].image
    assert calls == ["wgc", "dxgi", "mss"]
    assert stream.backend == "mss" and "已切换" in stream.notice
    assert stream.grab(REGION) is streams[1].image and len(calls) == 3
    streams[1].error = ScreenShotError("unavailable")
    with pytest.raises(OSError, match="采集"):
        stream.grab(REGION)
    assert all(s.closed == 1 for s in streams)


def test_switch_region_rebuilds_and_does_not_keep_old_pixels(monkeypatch):
    sources = []
    def create(backend, region):
        source = Fake()
        sources.append(source)
        return source

    monkeypatch.setattr(capture, "_create", create)
    stream = capture.VideoCapture()
    previous = stream.grab(REGION)
    other = stream.grab(dict(REGION, left=800))
    assert previous is not other
    assert len(sources) == 2 and sources[0].closed == 1
    stream.close()


def test_blacks_and_protected_masks_are_not_a_fallback_signal(monkeypatch):
    calls = []
    source = Fake()
    now = [0.]

    def create(backend, region):
        calls.append(backend)
        return source

    monkeypatch.setattr(capture, "_create", create)
    monkeypatch.setattr(capture, "monotonic", lambda: now[0])
    stream = capture.VideoCapture()
    stream.grab(REGION)
    now[0] = 1.2
    stream.grab(REGION)
    assert stream.notice == ""
    now[0] = 3.
    stream.grab(REGION)
    assert "黑屏" in stream.notice
    source.image[:, :, 1] = 200
    stream.grab(REGION)
    assert not stream.notice
    source.protected = True
    stream.grab(REGION)
    assert "受保护" in stream.notice
    assert calls == ["wgc"]
    stream.close()


def test_access_denied_is_not_retried_through_a_different_provider(monkeypatch):
    calls = []

    def create(backend, region):
        calls.append(backend)
        native._check(ct.c_int32(0x80070005).value)

    monkeypatch.setattr(capture, "_create", create)
    stream = capture.VideoCapture()
    with pytest.raises(PermissionError):
        stream.grab(REGION)
    assert calls == ["wgc"]


def test_physical_bounds_include_negative_secondary_monitor_and_refuse_crossing():
    rect = (-1440, -800, 0, 1760)
    assert native._relative(REGION, rect) == (1310, 915, 80, 48)
    assert native._relative(dict(REGION, left=-80), rect) == (1360, 915, 80, 48)
    assert native._relative(dict(REGION, left=-79), rect) is None
    assert native._relative(dict(REGION, top=-801), rect) is None
    assert native._relative(dict(REGION, height=0), rect) is None


@pytest.mark.parametrize("turns", [0, 1, 2, 3])
def test_rotated_dxgi_crop_pitch_and_lifetime(turns):
    rng = np.random.default_rng(16)
    desktop = rng.integers(0, 255, size=(123, 64, 4), dtype=np.uint8)
    raw = np.rot90(desktop, turns)
    x, y, w, h = native._raw_box((7, 17, 19, 50), (64, 123), turns)
    buf = np.full((h, w + 15, 4), 0, dtype=np.uint8)
    buf[:, :w] = raw[y:y+h, x:x+w]
    mapped = native._Mapped(buf.ctypes.data, buf.strides[0], buf.nbytes)
    shot = native._copy_pixels(mapped, dict(REGION, width=19, height=50), w, h, turns)
    buf.fill(0)
    assert shot.left == REGION["left"] and shot.top == REGION["top"]
    assert np.array_equal(np.asarray(shot), desktop[17:67, 7:26])


@pytest.mark.parametrize("pitch", [0, 2, 1024*1024+1])
def test_invalid_mapping_rejected_before_dereference(pitch):
    storage = np.zeros(4, dtype=np.uint8)
    mapped = native._Mapped(storage.ctypes.data, pitch, 0)
    with pytest.raises(OSError):
        native._copy_pixels(mapped, REGION, REGION["width"], REGION["height"], 0)


def test_reuses_unchanged_frame_without_spin_or_wait(monkeypatch):
    stream = object.__new__(native.NativeCapture)
    stream._region = REGION
    stream._wgc = True
    stream._last = object()
    stream._next_wgc = lambda: None
    monkeypatch.setattr(native.time, "sleep", lambda _: pytest.fail("slept on repeated frame"))
    assert stream.grab(REGION) is stream._last
    with pytest.raises(OSError):
        stream.grab(dict(REGION, top=0))


def test_first_frame_timeout_and_cancel_do_not_wait_for_a_desktop_change(monkeypatch):
    stream = object.__new__(native.NativeCapture)
    stream._region, stream._wgc, stream._last = REGION, True, None
    stream._next_wgc = lambda: None
    times = iter([0., .46])
    monkeypatch.setattr(native.time, "monotonic", lambda: next(times))
    with pytest.raises(OSError, match="第一帧"):
        stream.grab(REGION)


def test_cancel_first_frame_wait_prevents_more_backend_probes(monkeypatch):
    calls = []
    cancelled = [False]

    def create(backend, region):
        calls.append(backend)
        stream = object.__new__(native.NativeCapture)
        stream._owned = native.ExitStack()
        stream._region, stream._wgc, stream._last = region, True, None
        stream._next_wgc = lambda: None
        return stream

    monkeypatch.setattr(capture, "_create", create)
    monkeypatch.setattr(native.time, "sleep", lambda _: cancelled.__setitem__(0, True))
    stream = capture.VideoCapture(cancelled=lambda: cancelled[0])
    with pytest.raises(InterruptedError):
        stream.grab(REGION)
    with pytest.raises(InterruptedError):
        stream.grab(REGION)
    assert calls == ["wgc"] and stream._capture is None


def test_gpu_stall_expires_without_accessing_or_unmapping_a_pending_resource(monkeypatch):
    stream = object.__new__(native.NativeCapture)
    stream._size, stream._rotation = (80, 48), 0
    stream._ctx = stream._readback = stream._box = None
    calls = []

    def api(obj, index, types, *args, **kwargs):
        calls.append(index)
        if index == 10:
            desc = ct.cast(args[0], ct.POINTER(native._Texture)).contents
            desc.width, desc.height = stream._size
            desc.samples, desc.format = 1, native._BGRA
        if index == 14:
            assert args[3] == native._DO_NOT_WAIT
            return native._STILL_DRAWING

    monkeypatch.setattr(native, "_call", api)
    times = iter([0., .26])
    monkeypatch.setattr(native.time, "monotonic", lambda: next(times))
    with pytest.raises(OSError, match="超时"):
        stream._read(None)
    assert calls == [10, 46, 14]
