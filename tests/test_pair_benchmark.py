"""Hardware combination probes use local fixtures, distinct devices and real batches."""
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import threading

import numpy as np
from PIL import ImageFont
import pytest

from linguaglass import pair_benchmark as bm
from linguaglass.devices import CPU, Device, Devices
from linguaglass.types import Box, OCRLine


DML = Device("dml", 1)
CUDA = Device("cuda", 0)


@pytest.mark.parametrize("pair, representative", [
    (("en", "zh"), ("en", "zh")), (("ja", "zh"), ("en", "fr")),
    (("zh", "en"), ("en", "fr")), (("ko", "zh"), ("ko", "en")),
    (("uk", "de"), ("ru", "en")), (("ru", "zh"), ("ru", "en")),
])
def test_pair_families(pair, representative):
    assert bm._representative(*pair) == representative


def test_pages_cover_the_bottom_without_optional_windows_fonts(monkeypatch):
    def missing_font(*args):
        raise OSError("missing")

    monkeypatch.setattr(ImageFont, "truetype", missing_font)
    for profile, (w, h, lines) in zip(bm.PROFILES, [(640, 144, 2), (1920, 1080, 6), (3072, 1920, 22)]):
        frame, centers = bm._sample(profile, "ko")
        assert frame.shape == (h, w, 3) and frame.dtype == np.uint8
        assert len(centers) == lines and h - centers[-1] <= 64
        assert all(np.ptp(frame[y - 20:y + 20]) > 100 for y in centers)


@pytest.mark.parametrize("shared", [True, False])
def test_partial_readings_overlap_only_on_supported_combinations(shared):
    devices = Devices(DML, DML if shared else CUDA)
    completed = threading.Event()
    calls = []
    centers = tuple(range(50, 1250, 100))
    rows = [OCRLine(str(i), Box(20, y - 15, 180, 30)) for i, y in enumerate(centers)]

    def scan(frame, progress):
        assert progress(rows[:4], 4, len(rows))
        if shared:
            assert not calls
        else:
            assert completed.wait(2)
        return rows + [rows[0]]

    def translate(batch):
        calls.append(batch)
        completed.set()
        return ["译文"] * len(batch)

    reader = SimpleNamespace(device="dml", device_index=1, read_frame=scan)
    translator = SimpleNamespace(device=devices.translate.kind, device_index=devices.translate.index,
                                 translate=translate, cache_hits=0)
    with ThreadPoolExecutor(max_workers=1) as worker:
        assert bm._elapsed(reader, translator, worker, devices, None, centers) > 0
    assert list(map(len, calls)) == ([8, 4] if shared else [4, 8])
    assert [s for batch in calls for s in batch] == [row.text for row in rows]


@pytest.mark.parametrize("fault", ["bottom", "duplicate", "wrong_adapter", "cache", "empty"])
def test_untrustworthy_measurements_are_rejected(fault):
    rows = [OCRLine("First", Box(20, 30, 160, 40)),
            OCRLine("First" if fault == "duplicate" else "Last",
                    Box(20, 180 if fault == "bottom" else 930, 160, 40))]
    reader = SimpleNamespace(device="dml", device_index=2 if fault == "wrong_adapter" else 1,
                             read_frame=lambda *_: rows)
    translator = SimpleNamespace(device="cpu", cache_hits=int(fault == "cache"),
                                 translate=lambda batch: ([""] if fault == "empty" else ["译"]) * len(batch))
    with ThreadPoolExecutor(max_workers=1) as worker, pytest.raises(RuntimeError):
        bm._elapsed(reader, translator, worker, Devices(DML, CPU), None, (50, 950))


@pytest.mark.parametrize("devices, pair", [
    (Devices(CUDA, CPU), ("en", "zh")), (Devices(CPU, Device("cuda")), ("en", "zh")),
    (Devices(DML, DML), ("fr", "zh")), (Devices(), ("en", "en")),
])
def test_reject_unsupported_route_before_model_load(devices, pair):
    with pytest.raises(ValueError):
        bm.measure_pair(devices, *pair, threads=2)


def test_pair_probe_uses_one_translator_and_excludes_shader_warmup(monkeypatch):
    calls = []
    def make_reader(**kwargs):
        assert kwargs == {"device": "dml", "device_index": 1, "source": "ko"}
        return SimpleNamespace(device="dml", device_index=1)

    def make_translator(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(device="cpu")

    durations = iter([900, 61, 39, 20, 130, 42, 89, 50, 3020, 1253])
    monkeypatch.setattr(bm, "OCRService", make_reader)
    monkeypatch.setattr(bm, "LocalTranslator", make_translator)
    monkeypatch.setattr(bm, "_elapsed", lambda *_: next(durations))
    result = bm.measure_pair(Devices(DML, CPU), "ko", "zh", threads=3)
    assert result == {"subtitle": 39, "page": 50, "dense": 1253}
    assert calls == [{"source": "ko", "target": "en", "device": "cpu", "threads": 3, "cache_size": 0}]


@pytest.mark.parametrize("device,flag,expected", [
    (CPU, False, {}), (CPU, True, {"parallel": True}), (CUDA, True, {}),
])
def test_parallel_translation_is_an_explicit_cpu_option(monkeypatch, device, flag, expected):
    monkeypatch.setattr(bm, "LocalTranslator", lambda **kwargs: kwargs)
    params = bm._load_translator(device, "en", "zh", 4, parallel=flag)
    assert {k: v for k, v in params.items() if k == "parallel"} == expected
