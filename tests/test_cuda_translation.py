"""GPU selection must mean real CUDA translation or an explicit failure."""
import re
import sys

import pytest

from linguaglass import cuda_runtime
from linguaglass.translation import LocalTranslator, ModelUnavailableError, default_model_dir


requires_model = pytest.mark.skipif(
    not (default_model_dir() / "model/model.bin").exists(), reason="offline model not installed")


def test_invalid_device_rejected_before_loading_model(tmp_path):
    with pytest.raises(ValueError, match="cpuu"):
        LocalTranslator(tmp_path, device="cpuu")


def test_frozen_cublas_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert cuda_runtime.cublas_directory() == tmp_path / "nvidia/cublas/bin"


def test_missing_cublas_has_actionable_error(monkeypatch, tmp_path):
    monkeypatch.setattr(cuda_runtime, "cublas_directory", lambda: tmp_path)
    with pytest.raises(RuntimeError, match=r"cublasLt64_12\.dll"):
        cuda_runtime.load_cublas.__wrapped__()


@requires_model
def test_cpu_never_probes_cuda(monkeypatch):
    import ctranslate2
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: pytest.fail("CUDA probe"))
    monkeypatch.setattr(cuda_runtime, "load_cublas", lambda: pytest.fail("CUDA DLL loading"))
    translator = LocalTranslator()
    assert translator.device == "cpu"
    if "int8" in ctranslate2.get_supported_compute_types("cpu"):
        assert translator.compute_type.startswith("int8")
    else:
        assert translator.compute_type == "float32"


@requires_model
def test_cpu_without_int8_can_still_translate(monkeypatch):
    import ctranslate2
    monkeypatch.setattr(ctranslate2, "get_supported_compute_types", lambda device: {"float32"})
    translator = LocalTranslator()
    assert translator.compute_type == "float32"
    assert "门" in translator.translate(["Open the door."])[0]


@requires_model
def test_cuda_unavailable_is_not_silently_cpu(monkeypatch):
    import ctranslate2
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 0)
    with pytest.raises(ModelUnavailableError, match="NVIDIA"):
        LocalTranslator(device="cuda")


@requires_model
@pytest.mark.skipif(sys.platform != "win32", reason="Windows CUDA distribution")
def test_real_cuda_translation_and_cache_when_available():
    import ctranslate2
    if not ctranslate2.get_cuda_device_count() or not cuda_runtime.cublas_directory().is_dir():
        pytest.skip("NVIDIA GPU or optional cuBLAS dependency not installed")
    translator = LocalTranslator(device="cuda")
    assert translator.device == "cuda"
    assert translator.compute_type in ("float16", "float32")
    sources = ["Open the door to continue.", "Find the key near the old tower."]
    output = translator.translate(sources)
    assert len(output) == len(sources)
    assert all(re.search(r"[\u4e00-\u9fff]", text) for text in output)
    assert translator.translate(sources) == output
    assert translator.cache_hits == translator.translated_lines == 2
