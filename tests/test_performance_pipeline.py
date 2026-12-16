"""Exercise CPU thread selection and strict GPU execution through live workers."""
from types import SimpleNamespace
import time

import numpy as np
import pytest

from linguaglass import cpu_runtime, pipeline, translation
from linguaglass.devices import CPU, Device, Devices
from linguaglass.types import Box, CaptureRegion, OCRLine


FIRST = CaptureRegion(0, 0, 220, 80)
MORE = CaptureRegion(1, 0, 220, 80)
GPU = Devices(Device("dml", 1), Device("cuda", 2))


class Capture:
    def grab(self, region):
        # Encode which lines are visible in the frame, independent of worker timing.
        return np.full((region["height"], region["width"], 3), region["left"], np.uint8)

    def close(self):
        pass


@pytest.fixture
def live(monkeypatch, qt_application):
    state = SimpleNamespace(failure=None, loads=[], calls=[], lines=[], stats=[], errors=[])

    class Recognizer:
        def __init__(self, device, device_index=None):
            self.device, self.device_index = device, device_index
            state.loads.append(("ocr", device, device_index))
            if device != "cpu" and state.failure == "ocr":
                raise RuntimeError("GPU OCR unavailable")

        def __call__(self, frame):
            lines = [OCRLine("Open the door.", Box(5, 5, 190, 20))]
            if frame[0, 0, 0]:
                lines.append(OCRLine("New game", Box(5, 40, 120, 20)))
            return lines

    class Translator:
        def __init__(self, device, device_index=None, threads=None):
            self.device, self.device_index, self.threads = device, device_index, threads
            self.backend = f"{device} / {threads}"
            state.loads.append(("translate", device, device_index, threads))

        def translate(self, texts):
            state.calls.append((self.device, self.threads, tuple(texts)))
            if self.device != "cpu" and state.failure == "translate":
                raise RuntimeError("GPU translation failed")
            return [f"{self.backend} / {text}" for text in texts]

    def wait_for(predicate):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            qt_application.processEvents()
            if predicate():
                return
            if state.errors:
                pytest.fail(str(state.errors))
            time.sleep(.01)
        pytest.fail(f"Pipeline timeout: {state.loads}, {state.calls}, {state.lines[-1:]}")

    state.real_translator = translation.LocalTranslator
    monkeypatch.setattr(pipeline, "OCRService", Recognizer)
    monkeypatch.setattr(translation, "LocalTranslator", Translator)
    state.wait_for = wait_for
    state.pipe = pipeline.Pipeline(capture_factory=Capture)
    state.pipe.lines_ready.connect(lambda rows: state.lines.append([row.text for row in rows]))
    state.pipe.stats_ready.connect(state.stats.append)
    state.pipe.error.connect(state.errors.append)
    yield state
    state.pipe.shutdown()
    assert not any(thread.is_alive() for thread in state.pipe._threads)


def test_thread_switch_reuses_existing_lines_and_rebuilds_only_translator(live, monkeypatch):
    monkeypatch.setattr(cpu_runtime, "available_threads", lambda: 6)
    live.pipe.start(FIRST, threads=1)
    first = "cpu / 1 / Open the door."
    live.wait_for(lambda: live.lines[-1] == [first])
    live.pipe.start(MORE, threads=4)
    live.wait_for(lambda: live.lines[-1] == [first, "cpu / 4 / New game"])
    assert live.pipe._session.threads == 4
    assert live.loads == [("ocr", "cpu", None), ("translate", "cpu", None, 1),
                          ("translate", "cpu", None, 4)]
    assert live.calls == [("cpu", 1, ("Open the door.",)), ("cpu", 4, ("New game",))]
    assert live.stats[-1]["translate_backend"] == "cpu / 4"


def test_gpu_fallback_uses_cpu_limit_then_strict_mode_drops_fallback(live, monkeypatch):
    monkeypatch.setattr(cpu_runtime, "available_threads", lambda: 3)
    live.failure = "translate"
    live.pipe.start(FIRST, device=GPU, threads=8)
    live.wait_for(lambda: live.lines[-1] == ["cpu / 3 / Open the door."])
    assert live.pipe._session.threads == 3
    assert live.stats[-1]["ocr_device"] == "dml"
    assert live.stats[-1]["translate_device"] == "cpu"
    assert live.stats[-1]["translate_fallback"] == "GPU translation failed"
    assert live.loads == [("ocr", "dml", 1), ("translate", "cuda", 2, None),
                          ("translate", "cpu", None, 3)]
    live.calls.clear()
    live.loads.clear()
    live.pipe.start(MORE, device=GPU, threads=3, gpu_only=True)
    live.wait_for(lambda: live.errors)
    assert "仅 GPU" in live.errors[-1] and not live.pipe.running
    assert live.loads == [("translate", "cuda", 2, None)]
    assert [device for device, *_ in live.calls] == ["cuda"]


@pytest.mark.parametrize("failure", [None, "ocr", "translate"])
def test_strict_gpu_never_constructs_cpu_engine(live, failure):
    live.failure = failure
    live.pipe.start(FIRST, device=GPU, threads=1, gpu_only=True)
    if failure:
        live.wait_for(lambda: live.errors)
        assert not live.pipe.running and not live.lines[-1]
        assert "仅 GPU" in live.errors[-1]
        assert ("文字识别" if failure == "ocr" else "本地翻译") in live.errors[-1]
    else:
        live.wait_for(lambda: live.lines[-1] == ["cuda / None / Open the door."])
        assert live.stats[-1]["ocr_device"] == "dml"
        assert live.stats[-1]["translate_device"] == "cuda"
    expected = [("ocr", "dml", 1)]
    if failure != "ocr":
        expected.append(("translate", "cuda", 2, None))
    assert live.loads == expected


@pytest.mark.parametrize("devices", [Devices(CPU, GPU.translate), Devices(GPU.ocr, CPU)])
def test_strict_gpu_rejects_cpu_stage_before_launch(live, devices):
    with pytest.raises(ValueError, match="仅 GPU"):
        live.pipe.start(FIRST, device=devices, gpu_only=True)
    assert not live.pipe.running and not live.loads


@pytest.mark.skipif(not (translation.default_model_dir() / "model/model.bin").is_file(),
                    reason="Offline model missing")
def test_real_local_translation_worker_reports_manual_thread_count(live, monkeypatch):
    monkeypatch.setattr(translation, "LocalTranslator", live.real_translator)
    live.pipe.start(FIRST, threads=1)
    live.wait_for(lambda: live.lines[-1] and "门" in live.lines[-1][0])
    assert live.stats[-1]["translate_device"] == "cpu"
    assert "1 线程" in live.stats[-1]["translate_backend"]


def test_automatic_handoff_keeps_completed_page_and_translation_cache(live):
    live.pipe.start(MORE, threads=1)
    live.wait_for(lambda: live.stats and live.stats[-1].get("completed_scan"))
    full = live.stats[-1]["completed_scan"]
    assert full["rows"] == 2 and full["fresh"] and not full["partial"]
    assert full["ms"] > 0 and full["chars"] == len("Open the door.New game")
    before = live.pipe._session
    cache = live.pipe._cache.copy()
    old_lines = live.lines[-1]
    n = len(live.lines)
    assert live.pipe.reroute(GPU, 1)
    live.wait_for(lambda: len(live.lines) > n and live.pipe._frame is not None)
    assert live.pipe._session.token != before.token and live.pipe._session.region == MORE
    assert live.lines[-1] == old_lines and live.pipe._cache == cache
    assert live.calls == [("cpu", 1, ("Open the door.", "New game"))]
    assert live.pipe._translation_task is None
    assert sum("completed_scan" in item for item in live.stats) == 1


def test_strict_gpu_cannot_be_rerouted_to_cpu(live):
    live.pipe.start(FIRST, device=GPU, threads=1, gpu_only=True)
    live.wait_for(lambda: live.stats and live.stats[-1].get("completed_scan"))
    before = live.pipe._session
    assert not live.pipe.reroute(Devices(), 1)
    assert live.pipe._session == before
    assert live.calls == [("cuda", None, ("Open the door.",))]
