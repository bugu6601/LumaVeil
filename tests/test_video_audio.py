"""Synthetic speech fixtures. Never start loopback or download model data."""
from __future__ import annotations

import ctypes as ct
import hashlib
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest

from linguaglass import video_audio as ui, video_audio_loopback as loop
from linguaglass import video_audio_pack as pack
from linguaglass.video_audio_worker import _recognize


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _archive(name, payload):
    stream = BytesIO()
    with ZipFile(stream, "w") as z:
        z.writestr(name, payload)
        z.writestr("../do-not-extract", b"unexpected")
    return stream.getvalue()


@pytest.fixture
def kit(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "本机"))
    data = {
        pack.WHEEL: _archive("vosk/example.dll", b"runtime"),
        pack.MODEL + ".zip": _archive(pack.MODEL + "/conf/model.conf", b"model"),
    }
    monkeypatch.setattr(pack, "ARCHIVES", {key: ("https://example.invalid", len(raw), _sha(raw))
                                          for key, raw in data.items()})
    monkeypatch.setattr(pack, "FILES", {"example.dll": _sha(b"runtime"),
                                        "model/conf/model.conf": _sha(b"model")})
    path = tmp_path / "voice.zip"
    with ZipFile(path, "w") as z:
        for key, raw in data.items():
            z.writestr(key, raw)
        z.writestr("voice/../escape", b"unexpected")
    return pack.root_directory(), path


def test_optional_pack_round_trip_and_tampering(kit, tmp_path):
    root, source = kit
    values = []
    pack.install(root, source, values.append)
    assert values[-1] == 100
    assert not list(tmp_path.rglob("escape")) and not list(tmp_path.rglob("do-not-extract"))
    assert (root / "model/conf/model.conf").read_bytes() == b"model"
    pack.verify(root)
    (root / "example.dll").write_bytes(b"changed")
    with pytest.raises(ValueError):
        pack.verify(root)
    with pytest.raises(FileExistsError):
        pack.install(root, source)
    pack.remove(root)
    assert not root.exists() and source.exists()


def test_no_delete_of_unexpected_user_files(kit):
    root, source = kit
    pack.install(root, source)
    extra = root / "user.txt"
    extra.write_text("keep", encoding="utf8")
    for operation in (pack.remove, pack.verify):
        with pytest.raises(ValueError):
            operation(root)
    assert extra.read_text("utf8") == "keep" and (root / "example.dll").exists()


def test_corrupt_bundle_rejected_before_extraction(kit):
    root, source = kit
    name = pack.WHEEL
    url, size, _ = pack.ARCHIVES[name]
    pack.ARCHIVES[name] = (url, size, "f" * 64)
    with pytest.raises(ValueError, match="checksum"):
        pack.install(root, source)
    assert not root.exists() and not list(root.parent.iterdir())


def test_cancel_download_does_not_leave_files(kit, monkeypatch):
    import urllib.request
    root, source = kit
    with ZipFile(source) as z:
        contents = z.read(pack.WHEEL)
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: BytesIO(contents))
    with pytest.raises(InterruptedError):
        pack.install(root, cancelled=lambda: True)
    assert not root.exists() and not list(root.parent.iterdir())


def test_download_and_import_install_identical_files(kit, monkeypatch):
    import urllib.request
    root, source = kit
    with ZipFile(source) as z:
        contents = [z.read(n) for n in pack.ARCHIVES]
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: BytesIO(contents.pop(0)))
    pack.install(root)
    assert not contents
    pack.verify(root)
    pack.remove(root)


def test_starts_off_with_or_without_pack(kit, monkeypatch):
    root, source = kit
    monkeypatch.setattr(ui, "Loopback", lambda: pytest.fail("Unexpected endpoint"))
    monkeypatch.setattr(ui, "_worker_command", lambda: pytest.fail("Unexpected worker"))
    pane = ui.AudioPanel()
    try:
        assert not pane.is_running() and not pane.start()
        assert pane.toggle.isHidden() and not pane.download.isHidden()
        pack.install(root, source)
        pane._sync()
        assert not pane.toggle.isHidden() and pane.download.isHidden()
        assert pane._device is None and not pane._timer.isActive()
        pane.stop()
        pane.shutdown()
        assert not pane.start()
    finally:
        pane.deleteLater()


def test_only_default_render_endpoint_and_loopback_are_requested(monkeypatch):
    # Exercise COM setup against fake vtables. Calling Start would fail this test.
    import struct
    calls = []

    def assign(pointer, value):
        pointer._obj.value = value

    class Com:
        def __init__(self):
            self.CoInitializeEx = lambda *_: 0
            self.CoCreateInstance = lambda *args: assign(args[-1], 1) or 0
            self.CoUninitialize = lambda: calls.append(("uninit", 0))

    def call(ptr, method, types=(), *args):
        calls.append((ptr.value, method))
        if method == 2:
            return
        if ptr.value == 1:
            assert args[:2] == (0, 1)  # eRender, eMultimedia
            assign(args[-1], 2)
        elif ptr.value == 2:
            assign(args[-1], 3)
        elif ptr.value == 3 and method == 3:
            assert args[0] == 0 and args[1] & 0x00020000
            wave = ct.string_at(args[4], ct.sizeof(loop._Wave))
            assert struct.unpack("<HHIIHHH", wave) == (1, 1, 16000, 32000, 2, 16, 0)
        elif ptr.value == 3 and method == 14:
            assign(args[-1], 4)
        else:
            pytest.fail(f"Unexpected COM call {calls}")

    monkeypatch.setattr(ct, "WinDLL", lambda _: Com(), raising=False)
    monkeypatch.setattr(loop, "_call", call)
    device = loop.Loopback()
    device.connect()
    assert not device.read()
    device.close()
    device.close()
    assert calls == [(1, 4), (2, 3), (3, 3), (3, 14), (4, 2), (3, 2), (2, 2), (1, 2), ("uninit", 0)]


def test_silence_is_not_a_pointer_to_desktop_audio(monkeypatch):
    calls = []
    packets = [3, 0]

    def call(_, method, types=(), *args):
        calls.append(method)
        if method == 5:
            args[0]._obj.value = packets.pop(0)
        elif method == 3:
            args[2]._obj.value = 2  # audio buffer is marked silent
        else:
            assert method == 4 and args == (3,)

    monkeypatch.setattr(loop, "_call", call)
    device = loop.Loopback()
    device._started = True
    assert device.read() == bytes(6)
    assert calls == [5, 3, 4, 5]


def test_no_repeated_work_for_identical_intermediate_results():
    class Model:
        def vosk_recognizer_accept_waveform(self, rec, pcm, n):
            return 0

        def vosk_recognizer_partial_result(self, rec):
            return b'{"partial":"please open the door"}'

        def vosk_recognizer_final_result(self, rec):
            return b'{"text":"please open the door"}'

    rows = []
    _recognize(Model(), None, BytesIO(bytes(51200 * 3)), lambda kind, text: rows.append((kind, text)))
    assert rows == [("text", "please open the door")]


def test_idle_silence_does_not_keep_recognizer_busy(kit, monkeypatch):
    packets = iter([bytes(1600), b"\x14\x00" * 800, b"", bytes(1600), b""])
    elapsed = [10]
    sent = []

    class Device:
        def read(self):
            return next(packets)

    class Worker:
        def bytesToWrite(self):
            return 0

        def write(self, data):
            sent.append(data)
            return len(data)

    monkeypatch.setattr(ui, "monotonic", lambda: elapsed[0])
    pane = ui.AudioPanel()
    try:
        pane._silence = 0
        pane._device, pane._proc = Device(), Worker()
        pane._poll()
        assert not sent
        pane._poll()
        pane._poll()
        assert sent == [b"\x14\x00" * 800, bytes(1600)]
        elapsed[0] += 2
        pane._poll()
        pane._poll()
        assert len(sent) == 2
    finally:
        pane._proc = pane._device = None
        pane.shutdown()
        pane.deleteLater()
