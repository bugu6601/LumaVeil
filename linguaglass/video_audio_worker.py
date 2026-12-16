"""Vosk engine in an isolated subprocess. Reads only 16 kHz mono PCM from stdin."""
from __future__ import annotations

import ctypes as ct
import json
import os
from pathlib import Path
import sys


def _stream(input_stream):
    # A windowed Windows executable may leave Python's stdio objects unset.
    obj = sys.stdin if input_stream else sys.stdout
    if obj is not None:
        return obj.buffer
    import msvcrt
    get = ct.WinDLL("kernel32").GetStdHandle
    get.argtypes, get.restype = [ct.c_int32], ct.c_void_p
    handle = get(-10 if input_stream else -11)
    if not handle or handle == ct.c_void_p(-1).value:
        raise OSError("No pipe")
    flags = os.O_BINARY | (os.O_RDONLY if input_stream else os.O_WRONLY)
    fd = msvcrt.open_osfhandle(handle, flags)
    return os.fdopen(fd, "rb" if input_stream else "wb")


def _load_lib(path):
    p, s, n = ct.c_void_p, ct.c_char_p, ct.c_int
    lib = ct.CDLL(str(path))
    for name, result, args in (
        ("set_log_level", None, [n]), ("model_new", p, [s]), ("model_free", None, [p]),
        ("recognizer_new", p, [p, ct.c_float]), ("recognizer_free", None, [p]),
        ("recognizer_accept_waveform", n, [p, s, n]), ("recognizer_result", s, [p]),
        ("recognizer_partial_result", s, [p]), ("recognizer_final_result", s, [p]),
    ):
        func = getattr(lib, "vosk_" + name)
        func.restype, func.argtypes = result, args
    lib.vosk_set_log_level(-1)
    return lib


def _recognize(lib, rec, stream, emit):
    # Endpointing avoids retranslating every partial word. Long passages with
    # no pause get a bounded interim update every 1.6 s of incoming speech.
    seen = ""
    since = 0
    read = getattr(stream, "read1", stream.read)
    while True:
        pcm = read(3200)
        if len(pcm) % 2:
            pcm += stream.read(1)
        if not pcm:
            raw = lib.vosk_recognizer_final_result(rec)
            done = True
        else:
            state = lib.vosk_recognizer_accept_waveform(rec, pcm, len(pcm))
            if state < 0:
                raise RuntimeError("Cannot process audio")
            since += len(pcm)
            done = bool(state)
            if not done and since < 51200:
                continue
            raw = (lib.vosk_recognizer_result(rec) if done else
                   lib.vosk_recognizer_partial_result(rec))
        since = 0
        value = json.loads(raw or b"{}")
        words = value.get("text" if done else "partial", "").split()
        text = " ".join(words[-30:])
        if text and text != seen and (done or len(words) >= 4):
            emit("text", text)
            seen = text
        if done:
            seen = ""
        if not pcm:
            return


def run():
    from .video_audio_pack import root_directory, verify
    try:
        stream, output = _stream(True), _stream(False)

        def emit(kind, text=""):
            output.write(json.dumps([kind, text], ensure_ascii=True).encode("ascii") + b"\n")
            output.flush()

        root = root_directory()
        try:
            verify(root)
        except (OSError, ValueError):
            emit("invalid")
            return 2
        # The C++ model loader expects a narrow path on some Windows builds.
        # Only the worker ever changes cwd. The model name is always ASCII.
        os.chdir(root)
        lib = _load_lib(root / "libvosk.dll")
        model = lib.vosk_model_new(b"model")
        if not model:
            return 3
        try:
            rec = lib.vosk_recognizer_new(model, 16000.0)
            if not rec:
                return 4
            try:
                emit("ready")
                _recognize(lib, rec, stream, emit)
            finally:
                lib.vosk_recognizer_free(rec)
        finally:
            lib.vosk_model_free(model)
        return 0
    except Exception:
        # Do not serialize paths, native stack traces, audio or transcript data.
        return 1
