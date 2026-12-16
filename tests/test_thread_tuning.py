"""Thread selection must reflect the model actually run and exclude cached time."""
from types import SimpleNamespace
import json
import sys

import pytest

from linguaglass import cpu_runtime, thread_tuning as tune
from linguaglass.translation import LocalTranslator, default_model_dir


@pytest.mark.parametrize("visible,mask,limit,safe", [
    (None, 0, 1, 1), (2, 2, 2, 1), (22, 4, 4, 2), (22, 0, 22, 4), (256, 0, 64, 4),
])
def test_thread_limit_accounts_for_process_and_previous_settings(
        monkeypatch, visible, mask, limit, safe):
    monkeypatch.setattr(cpu_runtime, "os", SimpleNamespace(
        process_cpu_count=lambda: visible, cpu_count=lambda: visible))
    monkeypatch.setattr(cpu_runtime, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(cpu_runtime, "_windows_affinity_count", lambda: mask)
    assert cpu_runtime.available_threads() == limit
    assert cpu_runtime.cpu_threads() == safe
    assert cpu_runtime.cpu_threads(128) == limit
    assert cpu_runtime.cpu_threads(1) == 1


@pytest.mark.parametrize("value", [0, -1, True, "3", 1.5])
def test_invalid_choice_does_not_launch_onnx_fallback(value):
    with pytest.raises(ValueError, match="线程"):
        LocalTranslator(threads=value)


def test_cpu_retry_keeps_requested_thread_count(monkeypatch):
    monkeypatch.setattr(cpu_runtime, "available_threads", lambda: 12)
    loads = []

    def fail(*_):
        raise RuntimeError("INT8 unavailable")

    def create(precision, threads):
        loads.append((precision, threads))
        return SimpleNamespace(translate_batch=fail if precision == "int8" else lambda _: ["ok"])

    ct2 = SimpleNamespace(get_supported_compute_types=lambda _: {"int8", "float32"})
    model = cpu_runtime.CpuTranslator(ct2, create, threads=6)
    assert model.translate_batch(["test"]) == ["ok"]
    assert loads == [("int8", 6), ("float32", 6)]


def test_candidates_leave_headroom_and_remain_bounded():
    assert tune._candidates(1) == [1]
    for n in range(2, 65):
        choices = tune._candidates(n)
        assert 1 in choices and max(choices) < n
        assert len(choices) == len(set(choices)) <= 7


def test_measure_runs_same_batch_with_uncached_median_after_warmup(monkeypatch):
    calls = []
    clock = [0.]
    durations = iter([10., .03, .55, .04])

    class Translator:
        def __init__(self, **options):
            assert options == {"device": "cpu", "cache_size": 0, "source": "en",
                               "target": "zh", "threads": 3}
            self.device, self.threads, self.backend = "cpu", 3, "test"
            self.cache_hits = self.translated_lines = 0

        def translate(self, texts):
            calls.append(texts)
            self.translated_lines += len(texts)
            clock[0] += next(durations)
            return ["translated"] * len(texts)

    monkeypatch.setattr(tune, "LocalTranslator", Translator)
    monkeypatch.setattr(tune, "perf_counter", lambda: clock[0])
    ms, backend = tune._measure(("en", "zh"), 3)
    assert backend == "test" and ms == pytest.approx(40)
    assert len(calls) == 4 and len(set(map(tuple, calls))) == 1


def test_cached_or_partial_result_is_not_a_speed_measurement(monkeypatch):
    model = SimpleNamespace(device="cpu", threads=1, backend="CPU", cache_hits=1, translated_lines=0,
                            translate=lambda batch: ["text"] * len(batch))
    monkeypatch.setattr(tune, "LocalTranslator", lambda **_: model)
    with pytest.raises(RuntimeError):
        tune._measure(("en", "zh"), 1)


@pytest.mark.parametrize(("pair", "profile"), [
    (("en", "zh"), ("en", "zh")), (("zh", "ja"), ("en", "fr")),
])
def test_tuner_skips_failed_option_and_prefers_fewer_threads_within_five_percent(
        monkeypatch, pair, profile):
    def measure(actual, count):
        assert actual == profile
        if count == 1:
            raise RuntimeError("unavailable")
        return {2: 104., 3: 100., 4: 107.}[count], f"CPU {count}"

    monkeypatch.setattr(tune, "_measure", measure)
    monkeypatch.setattr(tune, "available_threads", lambda: 6)
    scores = tune.tune_threads(*pair)
    assert json.loads(json.dumps(scores)) == {
        "threads": 2, "scores": {"2": 104., "3": 100., "4": 107.}, "backend": "CPU 2"}


def test_no_valid_measurement_signals_safe_default(monkeypatch):
    def fail(*_):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(tune, "_measure", fail)
    with pytest.raises(RuntimeError, match="默认"):
        tune.tune_threads("en", "zh")
    with pytest.raises(ValueError):
        tune.tune_threads("en", "en")


@pytest.mark.skipif(not (default_model_dir() / "model/model.bin").is_file(),
                    reason="Offline model missing")
@pytest.mark.parametrize("onnx", [False, True])
def test_real_cpu_engine_runs_twice_at_manual_limit_without_cache(onnx, monkeypatch):
    if onnx:
        if not (default_model_dir().parent / "directml/encoder.onnx").is_file():
            pytest.skip("CPU ONNX model missing")
        monkeypatch.setitem(sys.modules, "ctranslate2", None)
    model = LocalTranslator(threads=1, cache_size=0)
    assert model.threads == 1 and "1 线程" in model.backend
    assert (model._onnx is not None) == onnx
    if onnx:
        for session in (model._onnx._encoder, model._onnx._decoder):
            assert session.get_session_options().intra_op_num_threads == 1
    else:
        assert model._engine.threads == 1
    for _ in range(2):
        assert "门" in model.translate(["Open the door."])[0]
    assert model.cache_hits == 0 and model.translated_lines == 2
