"""Hardware-independent checks for Windows device labels and process counters."""
from types import SimpleNamespace

import pytest

from linguaglass import cuda_runtime, ocr
from linguaglass.devices import CPU, Device, adapter_luid, inventory_from
from scripts.verify_gpu_identity import _active_adapters


def test_kernel_classification_beats_rank_same_model_and_incorrect_metadata(monkeypatch):
    # Same model and vendor, both report the wrong optional runtime bit.
    # Performance ranks are deliberately reversed relative to DXGI numbers.
    def adapter(index, rank):
        metadata = dict(Description="Intel(R) Arc(TM) Graphics", LUID=hex(index + 100),
                        Discrete=str(1 - index), DxgiHighPerformanceIndex=str(rank))
        device = SimpleNamespace(type="GPU", vendor_id=0x8086, metadata=metadata)
        return SimpleNamespace(ep_name="DmlExecutionProvider", device=device,
                               ep_options={"device_id": str(index)})

    runtime = SimpleNamespace(OrtHardwareDeviceType=SimpleNamespace(GPU="GPU"),
                              get_ep_devices=lambda: [adapter(1, 0), adapter(0, 1)])
    flags = {100: 0x232B, 101: 0x2313}
    monkeypatch.setattr(ocr, "_adapter_details", lambda luid: (flags[luid], str(luid)))
    rows = ocr._devices(runtime)
    inv = inventory_from({"dml": rows})
    assert [(d.index, d.class_label) for d in inv.ocr] == [(1, "独立显卡"), (0, "集成显卡")]
    assert inv.ocr[0].kwargs() == {"device": "dml", "device_index": 1}
    assert ocr._preferred_adapter(runtime, 0)[0] == 0
    assert "DirectML" in inv.ocr[0].label


@pytest.mark.parametrize("raw,expected", [
    ("1", True), (False, False), ("True", True), ("0", False),
    (None, None), ("unknown", None), ("", None),
])
def test_standalone_cards_require_explicit_runtime_classification(raw, expected):
    assert ocr._discrete_gpu(0x03, {"Discrete": raw}) is expected
    assert ocr._discrete_gpu(None, {"Discrete": raw}) is expected
    assert ocr._discrete_gpu(0x03, {}) is None


def test_labels_and_translation_routes_match_by_luid_not_cuda_or_dxgi_ordinal():
    data = {
        "dml": [
            dict(name="Intel(R) Arc(TM) Graphics", index=0, uid="a", discrete=False, luid=9, rank=1),
            dict(name="NVIDIA GeForce RTX 4060 Laptop GPU", index=1, uid="b",
                 discrete=True, luid="0xf000000000000011", rank=0),
        ],
        "cuda": [dict(name="Other API model name", index=0, uid="c", luid=0xf000000000000011)],
        "dml_translation": True,
    }
    inv = inventory_from(data)
    assert [d.short_label for d in inv.ocr] == ["独显 · RTX 4060 Laptop GPU", "集显 · Intel Arc"]
    assert [d.key for d in inv.translate] == ["cuda:c", "dml:a"]
    assert inv.translate[0].label == "独立显卡 · Other API model name · CUDA"
    assert inv.translate[1].display_name == "集成显卡 · Intel(R) Arc(TM) Graphics"
    assert inv.translate[0].index == inv.translate[1].index == 0
    assert "discrete" not in data["cuda"][0]  # input retained for diagnostic reporting
    assert CPU.short_label == CPU.display_name == "CPU"


def test_zero_and_missing_luids_cannot_link_unrelated_cards():
    inv = inventory_from({
        "dml": [dict(name="same", index=0, uid="a", luid=0, discrete=False, rank=0)],
        "cuda": [dict(name="same", index=0, uid="c", luid="0")],
        "dml_translation": True,
    })
    assert len(inv.translate) == 2
    assert inv.translate[0].discrete is None
    assert "类型未知" in inv.translate[0].label
    assert Device("dml", name="NVIDIA GeForce RTX 4060").class_label == "类型未知"
    assert inv.translate[1].discrete is False
    assert adapter_luid(-2) == (1 << 64) - 2
    for invalid in (None, 0, 1 << 64, "invalid", True):
        assert adapter_luid(invalid) is None


@pytest.mark.parametrize("integrated,status,expected", [
    (0, 0, True), (1, 0, False), (2, 0, None), (0, 1, None),
])
def test_cuda_driver_classification_without_windows_metadata(integrated, status, expected):
    def query(pointer, attribute, handle):
        assert attribute == 18 and handle == 17
        pointer._obj.value = integrated
        return status
    assert cuda_runtime._discrete_gpu(SimpleNamespace(cuDeviceGetAttribute=query), 17) is expected
    assert cuda_runtime._discrete_gpu(SimpleNamespace(), 17) is None


def test_counters_aggregate_compute_on_one_luid_and_ignore_copy_and_other_processes():
    engine = "pid_17_luid_0x00000001_0x0000002a_phys_0_eng_0_engtype_3D"
    after = {engine: 70, engine.replace("0_engtype_3D", "1_engtype_Compute_0"): 42,
             engine.replace("pid_17", "pid_170"): 500,
             engine.replace("3D", "Copy"): 99}
    assert _active_adapters({engine: 20}, after, 17) == {(1 << 32) | 42: 92}
