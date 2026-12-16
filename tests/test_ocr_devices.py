"""Device selection and fallback checks independent of the test machine's GPU."""
from types import SimpleNamespace

from omegaconf import OmegaConf
import onnxruntime as ort
import pytest

from linguaglass import ocr


def adapter(name, vendor, index, *, discrete=False, provider="DmlExecutionProvider", luid=None):
    info = {"Description": name, "Discrete": str(int(discrete)),
            "DxgiAdapterNumber": str(index), "LUID": luid}
    device = SimpleNamespace(metadata=info, type=ort.OrtHardwareDeviceType.GPU, vendor_id=vendor)
    return SimpleNamespace(ep_name=provider, device=device, ep_options={"device_id": str(index)})


@pytest.fixture(autouse=True)
def unmasked(monkeypatch):
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)


@pytest.mark.parametrize("mask", ["-1", ""])
def test_hidden_nvidia_not_reopened_by_directml(monkeypatch, mask):
    devices = [adapter("Intel", 0x8086, 0), adapter("NVIDIA", 0x10DE, 1, discrete=True),
               adapter("AMD", 0x1002, 2, discrete=True)]
    monkeypatch.setattr(ort, "get_ep_devices", lambda: devices)
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", mask)
    assert [row["index"] for row in ocr._devices(ort)] == [0, 2]
    with pytest.raises(RuntimeError, match="所选显卡不可用"):
        ocr._preferred_adapter(ort, 1)


def test_gpu_uses_runtime_dxgi_number_even_if_enumeration_order_differs(monkeypatch):
    devices = [adapter("Intel", 0x8086, 0), adapter("AMD", 0x1002, 3, discrete=True),
               adapter("NVIDIA", 0x10DE, 1, discrete=True)]
    monkeypatch.setattr(ort, "get_ep_devices", lambda: devices)
    assert ocr._preferred_adapter(ort) == (1, "NVIDIA")
    devices.pop()
    assert ocr._preferred_adapter(ort) == (3, "AMD")
    devices.pop()
    assert ocr._preferred_adapter(ort) == (0, "Intel")


def test_software_adapter_and_other_providers_not_reported_as_gpu(monkeypatch):
    devices = [adapter("Basic Render Driver", 0x1414, 0),
               adapter("CPU", 0x8086, 1, provider="CPUExecutionProvider")]
    monkeypatch.setattr(ort, "get_ep_devices", lambda: devices)
    with pytest.raises(RuntimeError, match="硬件显卡"):
        ocr._preferred_adapter(ort)


def test_same_name_mirrors_excluded_and_real_duplicated_cards_distinguishable(monkeypatch):
    devices = [adapter("Radeon", 0x1002, i, luid=str(i + 30)) for i in range(5)]
    monkeypatch.setattr(ort, "get_ep_devices", lambda: devices)
    flags = {30: 0x03, 31: 0x43, 32: 0x05, 33: 0x03, 34: 0x83}
    monkeypatch.setattr(ocr, "_adapter_details", lambda luid: (flags[luid], f"pci-{luid}"))
    result = ocr._devices(ort)
    assert [row["index"] for row in result] == [0, 3]
    assert result[0]["uid"] != result[1]["uid"]
    devices[0].ep_options["device_id"] = "7"
    assert ocr._devices(ort)[1]["uid"] == result[0]["uid"]


def test_explicit_selection_does_not_silently_change_cards(monkeypatch):
    devices = [adapter("Intel Arc", 0x8086, 0), adapter("Radeon", 0x1002, 3, discrete=True),
               adapter("Adreno", 0x5143, 4), adapter("RTX", 0x10DE, 1, discrete=True)]
    monkeypatch.setattr(ort, "get_ep_devices", lambda: devices)
    for item in devices:
        index = int(item.ep_options["device_id"])
        assert ocr._preferred_adapter(ort, index) == (index, item.device.metadata["Description"])
    with pytest.raises(RuntimeError, match="所选显卡不可用"):
        ocr._preferred_adapter(ort, 2)


def test_runtime_without_directml_yields_empty_list(monkeypatch):
    monkeypatch.setattr(ort, "get_available_providers", lambda: ["CPUExecutionProvider"])
    assert ocr.enumerate_dml() == []


def test_unavailable_optional_metadata_does_not_hide_valid_device(monkeypatch):
    valid = adapter("Radeon", 0x1002, 3, luid="unavailable")
    valid.device.metadata["DxgiHighPerformanceIndex"] = None
    monkeypatch.setattr(ort, "get_ep_devices", lambda: [adapter("Invalid", 7, -1), valid, valid])
    rows = ocr._devices(ort)
    assert len(rows) == 1 and rows[0]["index"] == rows[0]["rank"] == 3
    assert rows[0]["luid"] is None


def test_cpu_never_requires_directml(monkeypatch):
    monkeypatch.setattr(ocr, "_gpu_sessions", lambda _: pytest.fail("CPU initialized GPU"))
    service = ocr.OCRService(device="cpu")
    assert (service.device, service.backend, service.device_index) == ("cpu", "CPU", None)
    with pytest.raises(ValueError):
        ocr.OCRService(device="invalid")


@pytest.mark.parametrize("fail_recognition", [False, True])
def test_both_models_must_really_use_directml(monkeypatch, fail_recognition):
    from unittest.mock import Mock

    monkeypatch.setattr(ocr.sys, "platform", "win32")
    monkeypatch.setattr(ort, "get_available_providers", lambda: ["DmlExecutionProvider"])
    monkeypatch.setattr(ort, "get_ep_devices", lambda: [adapter("RTX", 0x10DE, 1, discrete=True),
                                                        adapter("Intel", 0x8086, 0)])
    sessions = []

    def make_session(path, *, sess_options, providers):
        assert providers[0] == ("DmlExecutionProvider", {"device_id": 0})
        assert not sess_options.enable_mem_pattern
        assert sess_options.execution_mode == ort.ExecutionMode.ORT_SEQUENTIAL
        session = Mock()
        session.get_providers.return_value = (
            ["CPUExecutionProvider"] if fail_recognition and "_rec_" in path
            else ["DmlExecutionProvider", "CPUExecutionProvider"])
        sessions.append(session)
        return session

    monkeypatch.setattr(ort, "InferenceSession", make_session)
    cfg = OmegaConf.create({"Global": {"model_root_dir": "."}, "Det": {}, "Rec": {}})
    engine = SimpleNamespace(cfg=cfg)
    if fail_recognition:
        with pytest.raises(RuntimeError, match="DirectML"):
            ocr._gpu_sessions(engine, 0)
    else:
        assert ocr._gpu_sessions(engine, 0) == ("DirectML · Intel", 0)
        assert [cfg.Det.session, cfg.Rec.session] == sessions
        for session in sessions:
            session.disable_fallback.assert_called_once()
