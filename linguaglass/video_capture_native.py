"""Small Windows x64 D3D11 reader for WGC and desktop duplication.

API declarations match Windows SDK windows.graphics.capture.interop.h,
windows.graphics.directx.direct3d11.interop.h, dxgi1_2.h and d3d11.h.
All COM references belong to the capture thread. No callbacks enter Python.
Only the selected crop is copied to a CPU-accessible staging texture.
"""
from __future__ import annotations

from contextlib import ExitStack, suppress
import ctypes as ct
from functools import lru_cache
import sys
import time
from uuid import UUID

from mss.screenshot import ScreenShot
import numpy as np


_P = ct.c_void_p
_HR = ct.c_int32
_U = ct.c_uint32
_I = ct.c_int32
_ref = ct.byref
_BGRA = 87  # DXGI_FORMAT_B8G8R8A8_UNORM
_NOT_FOUND = 0x887A0002
_WAIT_TIMEOUT = 0x887A0027
_STILL_DRAWING = 0x887A000A
_DO_NOT_WAIT = 0x100000
_TEXTURE = "6f15aaf2-d208-4e89-9ab4-489535d34f9c"       # ID3D11Texture2D
_ITEM = "79c3f95b-31f7-4ec2-a464-632ef5d30760"          # IGraphicsCaptureItem
_CLOSABLE = "30d5a829-7fa4-4026-83bb-d75bae4ea99e"      # IClosable


class _Size(ct.Structure):
    _fields_ = [("width", _I), ("height", _I)]


class _Output(ct.Structure):
    _fields_ = [("name", ct.c_wchar * 32), ("rect", _I * 4),
                ("attached", _I), ("rotation", _U), ("monitor", _P)]


class _FrameInfo(ct.Structure):
    _fields_ = [("present", ct.c_int64), ("mouse", ct.c_int64),
                ("count", _U), ("coalesced", _I), ("masked", _I),
                ("pointer_position", _I * 3), ("metadata_size", _U),
                ("pointer_size", _U)]


class _Texture(ct.Structure):
    _fields_ = [(n, _U) for n in (
        "width", "height", "mip_levels", "arrays", "format", "samples", "quality",
        "usage", "bind", "cpu_access", "misc")]


class _Mapped(ct.Structure):
    _fields_ = [("data", _P), ("pitch", _U), ("depth", _U)]


@lru_cache(maxsize=16)
def _iid(value):
    return (ct.c_uint8 * 16).from_buffer_copy(UUID(value).bytes_le)


def _check(hr):
    if hr & 0xffffffff == 0x80070005:  # E_ACCESSDENIED
        raise PermissionError("Windows 拒绝采集此画面。请检查系统权限，或改用已有字幕文件。")
    if hr < 0:
        raise OSError(f"Windows 图形接口调用失败 0x{hr & 0xffffffff:08X}")


def _api(lib, name, types, result=_HR):
    fn = getattr(lib, name)
    fn.argtypes, fn.restype = types, result
    return fn


@lru_cache(maxsize=64)
def _signature(types, result):
    return ct.WINFUNCTYPE(result, _P, *types)


def _call(obj, slot, types, *args, result=_HR):
    if not obj:
        raise OSError("图形接口不可用")
    method = ct.cast(obj, ct.POINTER(ct.POINTER(_P)))[0][slot]
    if not method:
        raise OSError("缺少图形接口方法")
    return _signature(types, result)(method)(obj, *args)


def _release(obj):
    _call(obj, 2, (), result=_U)  # IUnknown::Release


def _close(obj):
    # WinRT's frame, pool, device, and session are IClosable objects.
    with suppress(OSError), ExitStack() as tmp:
        closable = _query(tmp, obj, _CLOSABLE)
        _call(closable, 6, ())


def _own(stack, ptr, *, close=False):
    if not ptr:
        raise OSError("图形接口没有返回资源")
    stack.callback(_release, ptr)
    if close:
        stack.callback(_close, ptr)
    return ptr


def _query(stack, obj, iid):
    ptr = _P()
    _check(_call(obj, 0, (_P, _P), _iid(iid), _ref(ptr)))  # QueryInterface
    return _own(stack, ptr)


def _enumerate(parent, slot):
    for n in range(128):
        item = _P()
        hr = _call(parent, slot, (_U, _P), n, _ref(item))
        if hr & 0xffffffff == _NOT_FOUND:
            return
        _check(hr)
        if not item:
            raise OSError("显卡或显示器已断开")
        yield item


def _relative(region, rect):
    l, t, r, b = rect
    x, y = region["left"], region["top"]
    w, h = region["width"], region["height"]
    if l <= x < x+w <= r and t <= y < y+h <= b:
        return x-l, y-t, w, h
    return None


def _raw_box(crop, size, rotation):
    """Map a physical upright crop to DXGI's *unrotated* backing surface."""
    x, y, w, h = crop
    width, height = size
    if rotation == 1:  # 90 degrees clockwise
        return y, width-x-w, h, w
    if rotation == 2:
        return width-x-w, height-y-h, w, h
    if rotation == 3:
        return height-y-h, x, h, w
    return crop


def _copy_pixels(mapped, region, width, height, rotation):
    if (not mapped.data or not 4*width <= mapped.pitch <= 1024*1024
            or min(width, height) <= 0 or max(width, height) > 16384):
        raise OSError("无效的画面缓冲区")
    length = mapped.pitch * (height-1) + width*4
    pixels = np.ndarray((height, width, 4), np.uint8,
                        buffer=(ct.c_ubyte * length).from_address(mapped.data),
                        strides=(mapped.pitch, 4, 1))
    if rotation:
        pixels = np.rot90(pixels, -rotation)
    # A new buffer per *changed* frame. Other threads may retain the previous
    # one after Unmap or after the user switches to a different display.
    shot = ScreenShot(bytearray(width*height*4), region)
    np.copyto(np.asarray(shot), pixels)
    return shot


def _factory(ro, name, iid):
    class_id, factory = _P(), _P()
    name = "Windows.Graphics.Capture." + name
    _check(_api(ro, "WindowsCreateString", (ct.c_wchar_p, _U, _P))(
        name, len(name), _ref(class_id)))
    try:
        _check(_api(ro, "RoGetActivationFactory", (_P, _P, _P))(
            class_id, _iid(iid), _ref(factory)))
    finally:
        _api(ro, "WindowsDeleteString", (_P,))(class_id)
    return factory


class NativeCapture:
    """Use the adapter attached to the target HMONITOR, independently of OCR."""

    cancelled = None

    def _check_active(self):
        if self.cancelled and self.cancelled():
            raise InterruptedError("采集已停止")

    def __init__(self, backend, region):
        if (sys.platform != "win32" or ct.sizeof(_P) != 8 or
                ct.sizeof(_FrameInfo) != 48 or ct.sizeof(_Output) != 96):
            raise OSError("当前设备不支持此采集方式")
        self._owned = ExitStack()
        self._last = None
        self.protected = False
        self._wgc = backend == "wgc"
        self._region = dict(region)
        try:
            self._start(region)
        except BaseException:
            self.close()
            raise

    def _start(self, region):
        if self._wgc:
            self._ro = ct.WinDLL("combase.dll")
            _check(_api(self._ro, "RoInitialize", (_U,))(1))  # MTA
            self._owned.callback(_api(self._ro, "RoUninitialize", (), None))
        dxgi = ct.WinDLL("dxgi.dll")
        d3d = ct.WinDLL("d3d11.dll")
        # Keep both libraries loaded for the entire lifetime of their objects.
        self._libraries = (dxgi, d3d)
        factory = _P()
        _check(_api(dxgi, "CreateDXGIFactory1", (_P, _P))(
            _iid("770aae78-f26f-4dba-a829-253c83d1b387"), _ref(factory)))
        with ExitStack() as tmp:
            _own(tmp, factory)
            for adapter in _enumerate(factory, 12):  # IDXGIFactory1::EnumAdapters1
                _own(tmp, adapter)
                for output in _enumerate(adapter, 7):  # IDXGIAdapter::EnumOutputs
                    _own(tmp, output)
                    desc = _Output()
                    _check(_call(output, 7, (_P,), _ref(desc)))  # IDXGIOutput::GetDesc
                    crop = _relative(region, desc.rect)
                    if desc.attached and desc.monitor and crop is not None:
                        self._configure(d3d, adapter, output, desc, crop)
                        return
        raise OSError("选区未完整落在同一台显示器上")

    def _configure(self, d3d, adapter, output, desc, crop):
        l, t, r, b = desc.rect
        self._size = (r-l, b-t)
        self._rotation = 0 if self._wgc else max(0, desc.rotation-1)
        if self._rotation > 3:
            raise OSError("显示器旋转方向未知")
        self._crop = _raw_box(crop, self._size, self._rotation)
        self._device, self._ctx = _P(), _P()
        create = _api(d3d, "D3D11CreateDevice",
                      (_P, _U, _P, _U, _P, _U, _U, _P, _P, _P))
        # D3D_DRIVER_TYPE_UNKNOWN, BGRA_SUPPORT, D3D11_SDK_VERSION.
        _check(create(adapter, 0, None, 0x20, None, 0, 7, _ref(self._device),
                      None, _ref(self._ctx)))
        _own(self._owned, self._device)
        _own(self._owned, self._ctx)
        x, y, w, h = self._crop
        self._box = (_U * 6)(x, y, 0, x+w, y+h, 1)
        staging = _Texture(w, h, 1, 1, _BGRA, 1, 0, 3, 0, 0x20000, 0)
        self._readback = _P()
        _check(_call(self._device, 5, (_P, _P, _P), _ref(staging), None,
                     _ref(self._readback)))  # ID3D11Device::CreateTexture2D
        _own(self._owned, self._readback)
        if self._wgc:
            self._init_wgc(d3d, desc.monitor)
        else:
            with ExitStack() as tmp:
                out = _query(tmp, output, "00cddea8-939b-4b83-a340-a685226666cc")
                self._dup = _P()
                _check(_call(out, 22, (_P, _P), self._device, _ref(self._dup)))
                _own(self._owned, self._dup)

    def _init_wgc(self, d3d, monitor):
        ro = self._ro
        with ExitStack() as tmp:
            dx_device = _query(tmp, self._device, "54ec77fa-1377-44e6-8c32-88fd5f44c84c")
            device = _P()
            _check(_api(d3d, "CreateDirect3D11DeviceFromDXGIDevice",
                        (_P, _P))(dx_device, _ref(device)))
            _own(self._owned, device, close=True)
            factory = _own(tmp, _factory(ro, "GraphicsCaptureItem",
                                         "3628e81b-3cac-4c60-b7f4-23ce0e0c3356"))
            item = _P()
            _check(_call(factory, 4, (_P, _P, _P), monitor, _iid(_ITEM),
                         _ref(item)))  # CreateForMonitor
            _own(self._owned, item)
            size = _Size()
            _check(_call(item, 7, (_P,), _ref(size)))
            self._check_size(size)
            statics = _own(tmp, _factory(ro, "Direct3D11CaptureFramePool",
                                         "589b103f-6bbc-5df5-a991-02e28b3b66d5"))
            self._pool = _P()
            _check(_call(statics, 6, (_P, _I, _I, _Size, _P),
                         device, _BGRA, 2, size, _ref(self._pool)))  # CreateFreeThreaded
            _own(self._owned, self._pool, close=True)
            session = _P()
            _check(_call(self._pool, 10, (_P, _P), item, _ref(session)))
            _own(self._owned, session, close=True)
            with suppress(OSError):  # IGraphicsCaptureSession2 on recent Windows
                cursor = _query(tmp, session, "2c39ae40-7d2e-5044-804e-8b6799d4cf9e")
                _check(_call(cursor, 7, (ct.c_ubyte,), 0))
            _check(_call(session, 6, ()))  # StartCapture, retaining OS privacy indicator

    def _check_size(self, size):
        if (size.width, size.height) != self._size:
            raise OSError("屏幕分辨率发生变化")

    def _read(self, texture):
        desc = _Texture()
        _call(texture, 10, (_P,), _ref(desc), result=None)  # GetDesc
        expected = self._size[::-1] if self._rotation % 2 else self._size
        if ((desc.width, desc.height) != expected or desc.format != _BGRA or
                desc.samples != 1):
            raise OSError("画面格式或分辨率发生变化")
        _call(self._ctx, 46, (_P, _U, _U, _U, _U, _P, _U, _P), self._readback,
              0, 0, 0, 0, texture, 0, self._box, result=None)  # CopySubresourceRegion
        mapped = _Mapped()
        # Map must not pin the capture thread indefinitely on a busy GPU.
        until = time.monotonic() + .25
        while True:
            self._check_active()
            hr = _call(self._ctx, 14, (_P, _U, _U, _U, _P),
                       self._readback, 0, 1, _DO_NOT_WAIT, _ref(mapped))
            if hr & 0xffffffff != _STILL_DRAWING:
                _check(hr)
                break
            if time.monotonic() >= until:
                raise OSError("显卡读取画面超时")
            time.sleep(.00025)
        try:
            return _copy_pixels(mapped, self._region, *self._crop[2:], self._rotation)
        finally:
            _call(self._ctx, 15, (_P, _U), self._readback, 0, result=None)  # Unmap

    def _next_wgc(self):
        with ExitStack() as tmp:
            latest = None
            # Never let a slow consumer queue up historical video frames.
            for _ in range(2):
                frame = _P()
                _check(_call(self._pool, 7, (_P,), _ref(frame)))
                if not frame:
                    break
                latest = _own(tmp, frame, close=True)
            if latest is None:
                return None
            size = _Size()
            _check(_call(latest, 8, (_P,), _ref(size)))
            self._check_size(size)
            surface = _P()
            _check(_call(latest, 6, (_P,), _ref(surface)))
            _own(tmp, surface)
            access = _query(tmp, surface, "a9b3d012-3df2-4ee3-b8d1-8695f457d3c1")
            texture = _P()
            _check(_call(access, 3, (_P, _P), _iid(_TEXTURE), _ref(texture)))
            return self._read(_own(tmp, texture))

    def _next_dxgi(self):
        info, resource = _FrameInfo(), _P()
        hr = _call(self._dup, 8, (_U, _P, _P), 0, _ref(info), _ref(resource))
        if hr & 0xffffffff == _WAIT_TIMEOUT:
            return None
        _check(hr)
        try:
            with ExitStack() as tmp:
                _own(tmp, resource)
                if self._last is not None and not info.present:
                    return None
                self.protected = bool(info.masked)
                return self._read(_query(tmp, resource, _TEXTURE))
        finally:
            _check(_call(self._dup, 14, ()))  # ReleaseFrame

    def grab(self, region):
        if region != self._region:
            raise OSError("采集区域已改变")
        until = time.monotonic() + .45
        while True:
            self._check_active()
            shot = self._next_wgc() if self._wgc else self._next_dxgi()
            if shot is not None:
                self._last = shot
                return shot
            if self._last is not None:
                return self._last
            if time.monotonic() >= until:
                raise OSError("未收到第一帧画面")
            time.sleep(.004)

    def close(self):
        self._last = None
        self._owned.close()
