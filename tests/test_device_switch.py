import threading
import time

import numpy as np
import pytest

from linguaglass import pipeline, translation
from linguaglass.devices import Device
from linguaglass.types import Box, CaptureRegion, OCRLine


REGION = CaptureRegion(0, 0, 160, 60)


class Capture:
    def grab(self, _region):
        return np.zeros((60, 160, 3), dtype=np.uint8)

    def close(self):
        pass


def wait_for(app, predicate):
    end = time.monotonic() + 5
    while time.monotonic() < end:
        app.processEvents()
        if predicate():
            return
        time.sleep(.01)
    pytest.fail("No matching pipeline event")


class Recognizer:
    def __init__(self, device):
        self.device = device
        self.backend = "DirectML" if device == "cuda" else "CPU"

    def __call__(self, frame):
        return [OCRLine("Pause", Box(10, 10, 80, 20))]


class Translator:
    def __init__(self, device):
        self.device = device

    def translate(self, texts):
        return [self.device for _ in texts]


@pytest.fixture
def job(monkeypatch):
    monkeypatch.setattr(pipeline, "OCRService", Recognizer)
    monkeypatch.setattr(translation, "LocalTranslator", Translator)
    pipe = pipeline.Pipeline(capture_factory=Capture)
    pipe.received = []
    pipe.stats = []
    pipe.errors = []
    pipe.lines_ready.connect(pipe.received.append)
    pipe.stats_ready.connect(pipe.stats.append)
    pipe.error.connect(pipe.errors.append)
    yield pipe
    pipe.shutdown()
    assert all(not worker.is_alive() for worker in pipe._threads)


def translated(job, device):
    return bool(job.received[-1] and job.received[-1][0].text == device)


def test_change_device_keeps_selection_and_recomputes_identical_text(job, qt_application):
    for device in ("cpu", "cuda", "cpu"):
        job.start(REGION, device=device)
        assert job.received[-1] == []
        wait_for(qt_application, lambda: translated(job, device))
        assert job._session.region == REGION
        assert job.stats[-1]["ocr_device"] == job.stats[-1]["translate_device"] == device
        assert job.stats[-1]["cache_hits"] == 0
        assert not job.errors


def test_switch_during_translation_discards_stale_device_cache(job, monkeypatch, qt_application):
    entered, release = threading.Event(), threading.Event()

    class SlowGPU(Translator):
        def translate(self, texts):
            if self.device == "cuda":
                entered.set()
                release.wait(3)
            return super().translate(texts)

    monkeypatch.setattr(translation, "LocalTranslator", SlowGPU)
    job.start(REGION, device="cuda")
    wait_for(qt_application, entered.is_set)
    job.start(REGION, device="cpu")
    release.set()
    wait_for(qt_application, lambda: translated(job, "cpu"))
    assert not any(line.text == "cuda" for rows in job.received for line in rows)
    assert job._cache["Pause"] == "cpu"


@pytest.mark.parametrize("fail_ocr,fail_translation", [(True, False), (False, True), (True, True)])
def test_gpu_failure_falls_back_only_for_failed_stage(job, monkeypatch, qt_application,
                                                       fail_ocr, fail_translation):
    class NoDML(Recognizer):
        def __init__(self, device):
            if device == "cuda" and fail_ocr:
                raise RuntimeError("DML unavailable")
            super().__init__(device)

    class OutOfMemory(Translator):
        def translate(self, texts):
            if self.device == "cuda" and fail_translation:
                raise RuntimeError("CUDA out of memory")
            return super().translate(texts)

    monkeypatch.setattr(pipeline, "OCRService", NoDML)
    monkeypatch.setattr(translation, "LocalTranslator", OutOfMemory)
    job.start(REGION, device="cuda")
    wait_for(qt_application, lambda: translated(job, "cpu" if fail_translation else "cuda"))
    assert job.running and not job.errors
    for stage, failed in [("ocr", fail_ocr), ("translate", fail_translation)]:
        assert job.stats[-1][stage + "_device"] == ("cpu" if failed else "cuda")
        assert bool(job.stats[-1][stage + "_fallback"]) == failed


def test_switch_rejects_invalid_device(job):
    with pytest.raises(ValueError):
        job.start(REGION, device="dummy")
    assert not job.running


def test_only_shared_directml_adapter_serializes_inference(job):
    guard = job._device_guard(Device("dml", 0))
    with guard:
        assert not job._device_guard(Device("dml", 0)).acquire(blocking=False)
        other = job._device_guard(Device("dml", 1))
        assert other.acquire(blocking=False)
        other.release()
        with job._device_guard(Device("cuda", 0)), job._device_guard(Device("cpu")):
            assert guard.locked()
    assert not guard.locked()


def test_both_devices_failing_is_visible(job, monkeypatch, qt_application):
    class Broken(Translator):
        def translate(self, texts):
            raise RuntimeError("broken model")

    monkeypatch.setattr(translation, "LocalTranslator", Broken)
    job.start(REGION, device="cuda")
    wait_for(qt_application, lambda: bool(job.errors))
    assert not job.running and "broken model" in job.errors[-1]
    assert job.received[-1] == []
