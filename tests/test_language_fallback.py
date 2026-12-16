"""CPU recovery must preserve the requested language pair and actual hardware."""
from __future__ import annotations

import sys

import pytest

from linguaglass.translation import LocalTranslator, ModelUnavailableError, default_model_dir


MODELS = default_model_dir().parent
requires_onnx = pytest.mark.skipif(
    not all((MODELS / "directml" / part).is_file() for part in ("encoder.onnx", "decoder.onnx")),
    reason="English to Chinese ONNX graphs not exported")
requires_multilingual = pytest.mark.skipif(
    not (MODELS / "m2m100/model.bin").is_file(), reason="Multilingual model not installed")


@requires_onnx
@pytest.mark.parametrize("failure", ["import", "inference"])
def test_english_chinese_recovers_with_real_onnx_cpu(monkeypatch, failure):
    if failure == "import":
        monkeypatch.setitem(sys.modules, "ctranslate2", None)
    else:
        import ctranslate2

        monkeypatch.setattr(ctranslate2, "get_supported_compute_types", lambda _: {"float32"})

        def failed_batch(*args, **kwargs):
            raise RuntimeError("CT2 CPU unavailable")

        monkeypatch.setattr(ctranslate2.Translator, "translate_batch", failed_batch)

    model = LocalTranslator(device="cpu", source="en", target="zh")
    assert (model._onnx is None) == (failure == "inference")
    result = model.translate(["Open the door.", "Find the key near the old tower."])
    assert "门" in result[0] and "钥匙" in result[1]
    assert model.ready and model.device == "cpu" and model.device_index == 0
    assert "ONNX" in model.backend and model.compute_type == "float32"
    for session in (model._onnx._encoder, model._onnx._decoder):
        assert session.get_providers() == ["CPUExecutionProvider"]
    assert model.translate(["Open the door."]) == result[:1]
    assert model.translated_lines == 2 and model.cache_hits == 1


@requires_multilingual
def test_chinese_english_retries_real_fp32_in_requested_language(monkeypatch):
    import ctranslate2

    attempts = []
    native_translator = ctranslate2.Translator

    def create(path, **options):
        assert options["device"] == "cpu" and options["device_index"] == 0
        attempts.append(options["compute_type"])
        if options["compute_type"] == "int8":
            raise RuntimeError("INT8 kernel unavailable")
        return native_translator(path, **options)

    monkeypatch.setattr(ctranslate2, "get_supported_compute_types", lambda _: {"int8", "float32"})
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: pytest.fail("CUDA probe"))
    monkeypatch.setattr(ctranslate2, "Translator", create)
    model = LocalTranslator(device="cpu", source="zh", target="en")
    result = model.translate(["请打开门。", "今天是星期一。"])
    assert "door" in result[0].lower() and "monday" in result[1].lower()
    assert model.pair == ("zh", "en") and model._onnx is None
    assert model.device == "cpu" and model.compute_type == "float32"
    assert model.translate(["请打开门。"]) == result[:1]
    assert attempts == ["int8", "float32"]


@pytest.mark.parametrize("source,target,device", [
    ("ja", "zh", "cpu"), ("en", "fr", "cpu"), ("de", "es", "cpu"), ("en", "zh", "cuda"),
])
def test_english_chinese_cpu_graph_never_replaces_another_pair_or_gpu(
        monkeypatch, source, target, device):
    def unavailable(*args):
        raise ImportError("missing runtime")

    monkeypatch.setattr(LocalTranslator, "_load", unavailable)
    monkeypatch.setattr(LocalTranslator, "_use_onnx", lambda _: pytest.fail("Wrong fallback"))
    with pytest.raises(ImportError, match="missing runtime"):
        LocalTranslator(source=source, target=target, device=device)


def test_missing_multilingual_model_has_an_actionable_error(tmp_path):
    with pytest.raises(ModelUnavailableError, match=r"多语言.*model\.bin"):
        LocalTranslator(model_dir=tmp_path, source="fr", target="zh")
