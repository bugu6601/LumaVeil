"""Opt-in Windows render endpoint loopback. No recording endpoint is ever opened."""
from __future__ import annotations

import ctypes as ct
from uuid import UUID

_RATE = 16000
_MONO = 1
_PCM = 1
_RENDER = 0
_MULTIMEDIA = 1
_LOOPBACK = 0x20000
_AUTOCONVERTPCM = 0x80000000
_SRC_DEFAULT_QUALITY = 0x08000000
_SILENT = 2
_P = ct.c_void_p
_U = ct.c_uint32
_HR = ct.c_int32


class _Wave(ct.Structure):
    _pack_ = 1
    _fields_ = [("format", ct.c_uint16), ("channels", ct.c_uint16), ("rate", _U),
                ("bytes_per_sec", _U), ("alignment", ct.c_uint16),
                ("bits", ct.c_uint16), ("extra", ct.c_uint16)]


def _guid(text):
    return (ct.c_ubyte * 16).from_buffer_copy(UUID(text).bytes_le)


def _check(code):
    if code < 0:
        raise OSError(f"WASAPI {code & 0xffffffff:08X}")


def _call(pointer, index, types=(), *args):
    table = ct.cast(pointer, ct.POINTER(ct.POINTER(_P)))[0]
    call = ct.WINFUNCTYPE(_HR, _P, *types)(table[index])
    _check(call(pointer, *args))


class Loopback:
    """Call setup, polling and teardown on the same thread. Polling is nonblocking."""

    def __init__(self):
        self._objects = []
        self._owns_com = self._started = False
        self._client = _P()
        self._capture = _P()

    def _object(self, interface):
        if not interface:
            raise OSError("Missing Windows audio interface")
        self._objects.append(interface)

    def connect(self):
        if self._objects:
            raise RuntimeError("Audio endpoint already allocated")
        self._ole = ct.WinDLL("ole32")
        init = self._ole.CoInitializeEx
        init.argtypes, init.restype = (_P, _U), _HR
        result = init(None, 2)
        if result & 0xffffffff != 0x80010106:  # already in a different COM apartment
            _check(result)
            self._owns_com = True
        try:
            create = self._ole.CoCreateInstance
            create.argtypes, create.restype = (_P, _P, _U, _P, _P), _HR
            enumerator, device = _P(), _P()
            _check(create(_guid("bcde0395-e52f-467c-8e3d-c4579291692e"), None, 1,
                          _guid("a95664d2-9614-4f35-a746-de8db63617e6"), ct.byref(enumerator)))
            self._object(enumerator)
            # IMMDeviceEnumerator.GetDefaultAudioEndpoint(eRender, eMultimedia).
            _call(enumerator, 4, (_U, _U, _P), _RENDER, _MULTIMEDIA, ct.byref(device))
            self._object(device)
            _call(device, 3, (_P, _U, _P, _P), _guid("1cb9ad4c-dbfa-4c32-b178-c2f568a703b2"),
                  23, None, ct.byref(self._client))
            self._object(self._client)
            # Shared mode. The Windows audio engine mixes and resamples directly
            # to the recognizer format, independent of the endpoint's speaker count.
            fmt = _Wave(_PCM, _MONO, _RATE, _RATE * 2, 2, 16, 0)
            _call(self._client, 3, (_U, _U, ct.c_int64, ct.c_int64, _P, _P),
                  0, _LOOPBACK | _AUTOCONVERTPCM | _SRC_DEFAULT_QUALITY,
                  5_000_000, 0, ct.byref(fmt), None)
            _call(self._client, 14, (_P, _P), _guid("c8adbd64-e71e-48a0-a4de-185c395cd317"),
                  ct.byref(self._capture))
            self._object(self._capture)
        except Exception:
            self.close()
            raise

    def start(self):
        self.connect()
        try:
            _call(self._client, 10)
            self._started = True
        except Exception:
            self.close()
            raise

    def read(self):
        if not self._started:
            return b""
        data, size, flags = _P(), _U(), _U()
        chunks = []
        for _ in range(64):
            _call(self._capture, 5, (_P,), ct.byref(size))
            if not size.value:
                break
            _call(self._capture, 3, (_P, _P, _P, _P, _P),
                  ct.byref(data), ct.byref(size), ct.byref(flags), None, None)
            if not size.value:
                break
            try:
                count = size.value * 2
                if flags.value & _SILENT:
                    chunks.append(bytes(count))
                elif data and count <= _RATE * 4:
                    chunks.append(ct.string_at(data, count))
                else:
                    raise OSError("Invalid audio packet")
            finally:
                _call(self._capture, 4, (_U,), size.value)
        return b"".join(chunks)

    def close(self):
        if self._started:
            self._started = False
            try:
                _call(self._client, 11)
            except OSError:
                pass  # unplugged devices can fail Stop but must be released
        while self._objects:
            _call(self._objects.pop(), 2)
        if self._owns_com:
            self._owns_com = False
            self._ole.CoUninitialize()
