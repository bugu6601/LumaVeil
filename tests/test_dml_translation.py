"""GPU-independent routing checks plus optional actual DirectML inference."""
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import Mock

import onnxruntime as ort
import pytest

from linguaglass.dml_translation import DmlTranslator
from linguaglass.translation import default_model_dir


def test_directml_translation_unavailable(monkeypatch):
    monkeypatch.setattr(ort, "get_available_providers", lambda: ["CPUExecutionProvider"])
    with pytest.raises(RuntimeError, match="DirectML"):
        DmlTranslator(0)


def test_directml_translation_does_not_claim_silent_cpu_fallback(monkeypatch):
    root = default_model_dir()
    if not (root.parent / "directml/encoder.onnx").is_file():
        pytest.skip("DirectML model not exported")
    monkeypatch.setattr(ort, "get_available_providers", lambda: ["DmlExecutionProvider"])
    create = Mock(return_value=SimpleNamespace(get_providers=lambda: ["CPUExecutionProvider"]))
    monkeypatch.setattr(ort, "InferenceSession", create)
    with pytest.raises(RuntimeError, match="DirectML"):
        DmlTranslator(4)
    assert create.call_args.kwargs["providers"][0] == ("DmlExecutionProvider", {"device_id": 4})
    assert not create.call_args.kwargs["sess_options"].enable_mem_pattern


def test_directml_chunks_and_cache():
    engine = DmlTranslator.__new__(DmlTranslator)
    engine._length = 6
    engine._cache = OrderedDict()
    engine.cache_hits = engine.translated_lines = 0
    engine._sp = SimpleNamespace(encode=lambda s, out_type: list(s))
    engine._unk = 1
    engine._index = {"A": 2, "B": 3}
    engine._decode = Mock(side_effect=["开门", "继续"])
    assert engine.translate(["", "AAAABB", " AAAABB "]) == ["", "开门继续", "开门继续"]
    assert [call.args[0] for call in engine._decode.call_args_list] == [[2] * 4, [3, 3]]
    assert engine.cache_hits == engine.translated_lines == 1


def test_directml_real_model_when_available():
    from linguaglass.ocr import enumerate_dml

    if not (default_model_dir().parent / "directml/decoder.onnx").is_file():
        pytest.skip("DirectML model not exported")
    cards = enumerate_dml()
    if not cards:
        pytest.skip("DirectML GPU not available")
    index = cards[0]["index"]
    model = DmlTranslator(index)
    assert model.device == "dml" and model.device_index == index
    for session in (model._encoder, model._decoder):
        assert session.get_providers()[0] == "DmlExecutionProvider"
    texts = ["Open the door to continue.", "Find the key near the old tower."]
    result = model.translate(texts)
    assert "门" in result[0] and "钥匙" in result[1]
    assert model.translate(texts) == result
    assert model.cache_hits == model.translated_lines == 2
