"""Optional, read-only Windows media clock. Never request title, metadata or playback control.

Each subscription lives on one background MTA thread. ctypes uses the public
Windows.Media.Control WinRT ABI. The activation factory is available from 1809.
"""
from contextlib import contextmanager
import ctypes as ct
from dataclasses import dataclass
import math
from queue import Empty, Full, Queue
import sys
from threading import Event, Thread
import time
from uuid import UUID


@dataclass(frozen=True)
class Sample:
    ms: int
    playing: bool
    rate: float
    measured: float

    def position(self, now):
        return self.ms + (round(max(0., now-self.measured)*self.rate*1000) if self.playing else 0)


def _check(hr):
    if hr < 0:
        raise OSError("Media clock unavailable")


def _call(ptr, index, *args):
    table = ct.cast(ptr, ct.POINTER(ct.POINTER(ct.c_void_p))).contents
    method = ct.WINFUNCTYPE(ct.c_long, ct.c_void_p, *([ct.c_void_p] * len(args)))(table[index])
    return method(ptr, *args)


def _guid(text):
    return (ct.c_ubyte * 16).from_buffer_copy(UUID(text).bytes_le)


def _get(ptr, index, data_type, *args):
    out = data_type()
    _check(_call(ptr, index, *args, ct.byref(out)))
    return out.value


@contextmanager
def _object(parent, index, *args):
    ptr = _get(parent, index, ct.c_void_p, *args)
    try:
        yield ptr
    finally:
        if ptr:
            _call(ptr, 2)  # IUnknown.Release


@contextmanager
def _manager(cancel):
    # All pointers are scoped to this MTA. IInspectable reserves slots 0..5.
    lib = ct.WinDLL("combase", winmode=0x800)
    lib.RoInitialize.argtypes = [ct.c_uint]
    lib.RoUninitialize.restype = None
    lib.WindowsCreateString.argtypes = [ct.c_wchar_p, ct.c_uint, ct.POINTER(ct.c_void_p)]
    lib.WindowsDeleteString.argtypes = [ct.c_void_p]
    lib.RoGetActivationFactory.argtypes = [ct.c_void_p, ct.c_void_p, ct.POINTER(ct.c_void_p)]
    _check(lib.RoInitialize(1))
    try:
        cls = "Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager"
        name = ct.c_void_p()
        factory = ct.c_void_p()
        iid = _guid("2050c4ee-11a0-57de-aed7-c97c70338245")
        _check(lib.WindowsCreateString(cls, len(cls), ct.byref(name)))
        try:
            _check(lib.RoGetActivationFactory(name, ct.byref(iid), ct.byref(factory)))
        finally:
            lib.WindowsDeleteString(name)
        try:
            # RequestAsync -> QueryInterface(IAsyncInfo) -> Status -> GetResults.
            with _object(factory, 6) as op:
                info = _guid("00000036-0000-0000-c000-000000000046")
                with _object(op, 0, ct.byref(info)) as status:
                    until = time.monotonic() + 3
                    while _get(status, 7, ct.c_int) == 0:
                        if time.monotonic() > until or cancel.wait(.025):
                            raise OSError("Media clock timeout")
                    if _get(status, 7, ct.c_int) != 1:
                        raise OSError("Media clock denied")
                with _object(op, 8) as manager:
                    yield manager
        finally:
            _call(factory, 2)
    finally:
        lib.RoUninitialize()


def _sample(session):
    # Session.GetTimelineProperties + GetPlaybackInfo.
    with _object(session, 8) as timeline, _object(session, 9) as playback:
        if not timeline or not playback:
            raise OSError
        end = _get(timeline, 7, ct.c_int64) / 10_000
        pos = _get(timeline, 10, ct.c_int64) / 10_000
        updated_utc = _get(timeline, 11, ct.c_int64) / 10_000_000 - 11_644_473_600
        status = _get(playback, 7, ct.c_int)
        with _object(playback, 10) as speed:
            rate = _get(speed, 6, ct.c_double) if speed else 1.0
    if status not in (3, 4, 5) or end <= 0 or pos < 0 or pos > end+500 or updated_utc <= 0:
        raise OSError
    if not math.isfinite(rate) or not 0 < rate <= 16:
        rate = 1.
    if status == 4:
        pos += max(0., time.time() - updated_utc) * rate * 1000
    return Sample(round(min(pos, end)), status == 4 and pos < end, rate, time.monotonic())


def _monitor(cancel, publish):
    try:
        if sys.platform != "win32":
            raise OSError
        with _manager(cancel) as manager:
            # Pin only the current session. Never follow new unrelated apps.
            if not manager:
                raise OSError
            with _object(manager, 6) as session:
                if not session:
                    raise OSError
                failures = 0
                while not cancel.is_set():
                    try:
                        publish(_sample(session))
                        failures = 0
                    except OSError:
                        failures += 1
                        if failures >= 5:
                            raise
                    cancel.wait(.15)
    except (AttributeError, OSError, ValueError):
        if not cancel.is_set():
            publish(None)


class MediaClock:
    """A latest-sample mailbox. No Qt calls or UI references in the worker."""
    def __init__(self):
        self.cancel = Event()
        self.samples = Queue(maxsize=1)
        Thread(target=_monitor, args=(self.cancel, self._publish),
               name="Yimu media clock", daemon=True).start()

    def _publish(self, sample):
        try:
            self.samples.put_nowait(sample)
        except Full:
            try:
                self.samples.get_nowait()
            except Empty:
                pass
            self.samples.put_nowait(sample)

    def close(self):
        self.cancel.set()
