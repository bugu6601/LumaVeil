"""Windows GPU enumeration and explicit translation routing without physical multi-GPU."""
from types import SimpleNamespace

import pytest

from linguaglass import cuda_runtime as cuda
from linguaglass.translation import LocalTranslator, ModelUnavailableError


class Driver:
    """Two cards with the same name and unrelated CUDA ordinals and LUIDs."""
    def cuInit(self, flags):
        return 0

    def cuDeviceGet(self, target, index):
        target._obj.value = index + 10
        return 0

    def cuDeviceGetName(self, target, size, device):
        target.value = b"NVIDIA Test Card"
        return 0

    def cuDeviceGetUuid_v2(self, target, device):
        target.raw = bytes([device.value]) * 16
        return 0

    def cuDeviceGetLuid(self, target, mask, device):
        target.raw = (device.value + 75000).to_bytes(8, "little")
        return 0


@pytest.fixture
def cards(tmp_path, monkeypatch):
    import ctranslate2
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    for name in cuda._CUBLAS_DLLS:
        (tmp_path / name).touch()
    driver = Driver()
    monkeypatch.setattr(cuda, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(cuda, "_driver", lambda: driver)
    monkeypatch.setattr(cuda, "cublas_directory", lambda: tmp_path)
    monkeypatch.setattr(cuda, "load_cublas", lambda: pytest.fail("Discovery loaded cuBLAS"))
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 2)
    monkeypatch.setattr(ctranslate2, "get_supported_compute_types",
                        lambda device, device_index: {"float16"} if device_index == 0 else {"float32"})
    return driver


def test_disabled_cuda_does_not_open_driver(cards, monkeypatch):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "-1")
    monkeypatch.setattr(cuda, "_driver", lambda: pytest.fail("Opened a disabled driver"))
    assert cuda.enumerate_cuda() == []


def test_same_model_cards_are_distinct(cards):
    a, b = cuda.enumerate_cuda()
    assert a["name"] == b["name"] == "NVIDIA Test Card"
    assert a["uid"] != b["uid"]
    assert [(c["index"], c["luid"]) for c in (a, b)] == [(0, 75010), (1, 75011)]


def test_broken_first_card_keeps_second_ordinal(cards, monkeypatch):
    import ctranslate2

    def supported(device, device_index):
        if device_index == 0:
            raise RuntimeError("driver error")
        return {"float32"}

    monkeypatch.setattr(ctranslate2, "get_supported_compute_types", supported)
    monkeypatch.setattr(cards, "cuDeviceGetLuid", None)
    card, = cuda.enumerate_cuda()
    assert card["index"] == 1 and card["luid"] is None


def test_missing_driver_or_library_does_not_advertise_cuda(cards, monkeypatch, tmp_path):
    monkeypatch.setattr(cuda, "cublas_directory", lambda: tmp_path / "missing")
    assert cuda.enumerate_cuda() == []
    monkeypatch.setattr(cuda, "cublas_directory", lambda: tmp_path)

    def absent():
        raise OSError("no NVIDIA driver")

    monkeypatch.setattr(cuda, "_driver", absent)
    assert cuda.enumerate_cuda() == []


def test_uid_uses_bus_instead_of_index_when_uuid_is_unavailable(cards, monkeypatch):
    def bus(target, size, device):
        target.value = b"0000:31:00.0"
        return 0

    monkeypatch.setattr(cards, "cuDeviceGetUuid_v2", lambda *args: 1)
    monkeypatch.setattr(cards, "cuDeviceGetPCIBusId", bus, raising=False)
    assert "0000:31:00.0" in cuda._identity(cards, 0)["uid"]


@pytest.mark.parametrize("index", [-1, 0.5, True, None, "1"])
def test_reject_invalid_index(index, tmp_path):
    with pytest.raises(ValueError):
        LocalTranslator(tmp_path, device="cuda", device_index=index)


def test_translate_on_second_card_honours_its_supported_precision(cards, monkeypatch, tmp_path):
    import ctranslate2
    import sentencepiece

    (tmp_path / "model").mkdir()
    (tmp_path / "model/model.bin").touch()
    (tmp_path / "sentencepiece.model").touch()
    (tmp_path / "metadata.json").write_text('{"from_code":"en","to_code":"zh"}')
    monkeypatch.setattr(cuda, "load_cublas", lambda: ())
    monkeypatch.setattr(sentencepiece, "SentencePieceProcessor", lambda **kw: None)

    def engine(path, *, device, device_index, compute_type, **kwargs):
        return SimpleNamespace(device=device, device_index=[device_index], compute_type=compute_type)

    monkeypatch.setattr(ctranslate2, "Translator", engine)
    t = LocalTranslator(tmp_path, device="cuda", device_index=1)
    assert (t.device, t.device_index, t.compute_type) == ("cuda", 1, "float32")
    with pytest.raises(ModelUnavailableError):
        LocalTranslator(tmp_path, device="cuda", device_index=2)
    monkeypatch.setattr(ctranslate2, "Translator",
                        lambda *args, **kwargs: SimpleNamespace(device="cuda", device_index=[0]))
    with pytest.raises(ModelUnavailableError):
        LocalTranslator(tmp_path, device="cuda", device_index=1)
