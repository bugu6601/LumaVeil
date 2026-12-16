"""CPU-only translation tests, including failed precision probes and retries."""
from types import SimpleNamespace
import weakref

import pytest

from linguaglass import cpu_runtime
from linguaglass.translation import LocalTranslator, default_model_dir


def runtime(supported):
    return SimpleNamespace(get_supported_compute_types=lambda device: supported)


def test_missing_minimum_ct2_instruction_set_is_caught_before_native_call(monkeypatch):
    monkeypatch.setattr(cpu_runtime, "sys", SimpleNamespace(
        platform="win32", getwindowsversion=lambda: SimpleNamespace(build=19041)))
    monkeypatch.setattr(cpu_runtime.sysconfig, "get_platform", lambda: "win-amd64")
    seen = []
    kernel = SimpleNamespace(IsProcessorFeaturePresent=lambda flag: seen.append(flag) or 0)
    monkeypatch.setattr(cpu_runtime.ctypes, "WinDLL", lambda _: kernel, raising=False)
    with pytest.raises(RuntimeError, match="SSE4.1"):
        cpu_runtime.ensure_ct2_compatible()
    assert seen == [37]


@pytest.mark.parametrize(("available", "affinity", "expected"), [
    (None, 0, 1), (1, 1, 1), (2, 0, 1), (8, 2, 1),
    (8, 4, 2), (6, 0, 3), (24, 0, 4), (48, 48, 4),
])
def test_thread_budget_honours_affinity_and_leaves_room_for_capture(
        monkeypatch, available, affinity, expected):
    monkeypatch.setattr(cpu_runtime, "os", SimpleNamespace(
        process_cpu_count=lambda: available, cpu_count=lambda: available))
    monkeypatch.setattr(cpu_runtime, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(cpu_runtime, "_windows_affinity_count", lambda: affinity)
    assert cpu_runtime.cpu_threads() == expected


def test_affinity_unavailable_uses_process_count(monkeypatch):
    def unsupported():
        raise OSError("unsupported")

    monkeypatch.setattr(cpu_runtime, "os", SimpleNamespace(
        process_cpu_count=lambda: 4, cpu_count=lambda: 22))
    monkeypatch.setattr(cpu_runtime, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(cpu_runtime, "_windows_affinity_count", unsupported)
    assert cpu_runtime.cpu_threads() == 2


def test_retry_releases_the_failed_engine_and_preserves_options():
    created = []
    calls = []
    engines = []

    class Engine:
        def __init__(self, precision):
            self.compute_type = precision

        def translate_batch(self, tokens, **kwargs):
            calls.append((tokens, kwargs))
            if self.compute_type == "int8":
                raise RuntimeError("INT8 unavailable at run time")
            return ["translated"]

    def create(precision, threads):
        if engines:
            assert engines[0]() is None
        engine = Engine(precision)
        engines.append(weakref.ref(engine))
        created.append((precision, threads))
        return engine

    model = cpu_runtime.CpuTranslator(runtime({"float32", "int8"}), create)
    opts = {"target_prefix": [["__zh__"]], "beam_size": 2}
    assert model.translate_batch([["Open"]], **opts) == ["translated"]
    assert calls == [([["Open"]], opts), ([["Open"]], opts)]
    assert model.compute_type == "float32"
    assert model.translate_batch([["Again"]]) == ["translated"]
    assert created == [("int8", model.threads), ("float32", model.threads)]


def test_fp32_failure_propagates_without_another_reload():
    calls = []

    def create(precision, threads):
        calls.append(precision)
        raise RuntimeError(precision)

    with pytest.raises(RuntimeError, match="float32"):
        cpu_runtime.CpuTranslator(runtime({"int8"}), create)
    assert calls == ["int8", "float32"]


@pytest.mark.skipif(not (default_model_dir() / "model/model.bin").is_file(),
                    reason="offline English to Chinese model missing")
@pytest.mark.parametrize("stage", ["probe", "load", "translate"])
def test_real_fp32_model_after_cpu_failure(monkeypatch, stage):
    import ctranslate2

    precision_log = []
    original = ctranslate2.Translator

    def probe(device):
        assert device == "cpu"
        if stage == "probe":
            raise RuntimeError("CPU feature query failed")
        return {"int8", "float32"}

    class BrokenInt8:
        device = "cpu"
        device_index = [0]

        def translate_batch(self, *args, **kwargs):
            raise RuntimeError("INT8 kernel unavailable")

    def translator(path, **kwargs):
        assert kwargs["device"] == "cpu"
        precision_log.append(kwargs["compute_type"])
        if kwargs["compute_type"] == "int8":
            if stage == "load":
                raise ValueError("INT8 model unsupported")
            return BrokenInt8()
        return original(path, **kwargs)

    monkeypatch.setattr(ctranslate2, "get_supported_compute_types", probe)
    monkeypatch.setattr(ctranslate2, "Translator", translator)
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: pytest.fail("CUDA probe"))
    model = LocalTranslator()
    output = model.translate(["Open the door.", "Open the door."])
    assert output[0] == output[1] and "门" in output[0]
    assert model.translate(["Open the door."]) == output[:1]
    assert model.cache_hits == model.translated_lines == 1
    assert (model.device, model.device_index, model.compute_type) == ("cpu", 0, "float32")
    assert precision_log == (["float32"] if stage == "probe" else ["int8", "float32"])
