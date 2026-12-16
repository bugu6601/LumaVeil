"""CPU group sizing, measured speed gate, recovery and output order."""
from types import SimpleNamespace

import pytest

from linguaglass import batch_tuning as tune, cpu_runtime
from linguaglass.translation import LocalTranslator, default_model_dir


@pytest.mark.parametrize("threads", [1, 3, 5, 8, True, -2])
def test_ineligible_thread_limits_skip_measurement(monkeypatch, threads):
    monkeypatch.setattr(cpu_runtime, "available_threads", lambda: 6)
    monkeypatch.setattr(tune, "_measure", lambda *_: pytest.fail("unexpected measurement"))
    with pytest.raises(ValueError):
        tune.tune_batches(threads)


@pytest.mark.parametrize("dual,expected", [(89, True), (90, True), (90.1, False), (140, False)])
def test_only_use_parallel_when_latency_falls_by_ten_percent(monkeypatch, dual, expected):
    monkeypatch.setattr(cpu_runtime, "available_threads", lambda: 6)
    monkeypatch.setattr(tune, "_measure", lambda count, parallel: dual if parallel else 100.)
    assert tune.tune_batches(4) == {"parallel": expected, "single_ms": 100., "dual_ms": dual}


def test_timing_excludes_warmup_and_checks_each_output(monkeypatch):
    now = [0.]
    durations = iter([5., .1, .03, .04])
    calls = []

    class Translator:
        def __init__(self, **kwargs):
            assert kwargs == dict(device="cpu", source="en", target="zh", cache_size=0,
                                  threads=4, parallel=True)
            self.device, self.parallel, self.threads = "cpu", True, 4
            self.cache_hits = self.translated_lines = 0

        def translate(self, texts):
            calls.append(tuple(texts))
            now[0] += next(durations)
            self.translated_lines += len(texts)
            return [f"译文{i}" for i in range(len(texts))]

    monkeypatch.setattr(tune, "LocalTranslator", Translator)
    monkeypatch.setattr(tune, "perf_counter", lambda: now[0])
    assert tune._measure(4, True) == pytest.approx(40)
    assert len(calls) == 4 and len(set(calls)) == 1 and len(set(calls[0])) == 8


@pytest.mark.parametrize("fault", ["fallback", "cache", "invalid", "short"])
def test_no_benchmark_credit_for_invalid_or_fallback_results(monkeypatch, fault):
    model = SimpleNamespace(device="cpu", threads=4, translated_lines=0,
                            parallel=fault != "fallback", cache_hits=int(fault == "cache"))

    def translate(texts):
        model.translated_lines += len(texts)
        rows = [f"译文{i}" for i in range(len(texts))]
        if fault == "invalid":
            rows[5] = "Untranslated"
        return rows[:-1] if fault == "short" else rows

    model.translate = translate
    monkeypatch.setattr(tune, "LocalTranslator", lambda **kw: model)
    with pytest.raises(RuntimeError):
        tune._measure(4, True)


@pytest.mark.parametrize("options", [dict(threads=1), dict(threads=3),
    dict(threads=4, device="cuda"), dict(threads=4, source="ja", target="zh")])
def test_other_backends_and_odd_threads_keep_single_group(monkeypatch, options):
    monkeypatch.setattr(cpu_runtime, "available_threads", lambda: 6)
    monkeypatch.setattr(LocalTranslator, "_load", lambda *_: None)
    assert not LocalTranslator(**options, parallel=True).parallel


@pytest.mark.parametrize("failure", ["none", "load", "translate"])
def test_group_uses_full_budget_and_recovers_to_serial(monkeypatch, tmp_path, failure):
    import ctranslate2
    import sentencepiece

    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "model.bin").touch()
    (tmp_path / "sentencepiece.model").touch()
    (tmp_path / "metadata.json").write_text('{"from_code":"en","to_code":"zh"}')
    monkeypatch.setattr(cpu_runtime, "available_threads", lambda: 6)
    monkeypatch.setattr(ctranslate2, "get_supported_compute_types", lambda _: {"float32"})
    monkeypatch.setattr(sentencepiece, "SentencePieceProcessor", lambda **kw: SimpleNamespace(
        encode=lambda s, out_type: [s], decode=lambda s: "译" + s[0]))
    loads, batches = [], []

    def create(path, **options):
        groups, inside = options["inter_threads"], options["intra_threads"]
        loads.append((groups, inside))
        if groups == 2 and failure == "load":
            raise ValueError("dual backend failure")

        def run(chunks, **kw):
            batches.append(kw["max_batch_size"])
            if groups == 2 and failure == "translate":
                raise RuntimeError("dual runtime failure")
            return [SimpleNamespace(hypotheses=[chunk]) for chunk in chunks]
        return SimpleNamespace(device="cpu", device_index=[0],
                               compute_type="float32", translate_batch=run)

    monkeypatch.setattr(ctranslate2, "Translator", create)
    translator = LocalTranslator(tmp_path, threads=6, parallel=True)
    lines = [f"Page {i}" for i in range(8)] + ["Page 3", ""]
    assert translator.translate(lines) == ["译" + i if i else "" for i in lines]
    assert translator.parallel == (failure == "none")
    assert ("2 组" in translator.backend) == translator.parallel
    assert translator.threads == 6
    assert loads == ([(2, 3)] if failure == "none" else [(2, 3), (1, 6)])
    assert batches == {"none": [4], "load": [16], "translate": [4, 16]}[failure]
    assert translator.translated_lines == 8


@pytest.mark.skipif(not (default_model_dir() / "model/model.bin").is_file()
                    or cpu_runtime.available_threads() < 2, reason="offline CPU model or two threads missing")
def test_real_eight_rows_keep_distinct_outputs():
    model = LocalTranslator(threads=2, parallel=True)
    if model._onnx is not None:
        pytest.skip("Native CT2 is unavailable")
    values = model.translate(list(tune._ROWS))
    assert model.parallel and len(values) == len(set(values)) == 8
    assert "门" in values[0] and "图书馆" in values[2]
    assert model.translate(list(reversed(tune._ROWS))) == values[::-1]
    assert model.cache_hits == 8
