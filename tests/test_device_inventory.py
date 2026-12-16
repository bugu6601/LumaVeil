"""Machine-independent routing and settings tests. No live GPU or desktop required."""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QSettings

from linguaglass import app
from linguaglass.devices import CPU, Devices, Inventory, inventory_from
from linguaglass.inference import ModelSlot


def dml(name, index, luid, uid, discrete=True, rank=0):
    return dict(name=name, index=index, luid=luid, uid=uid, discrete=discrete, rank=rank)


def cuda(name, index, luid, uid):
    return dict(name=name, index=index, luid=luid, uid=uid)


def test_discrete_amd_and_integrated_intel_both_available_without_cuda():
    inv = inventory_from({
        "dml": [dml("Intel Arc", 0, 10, "a", False), dml("AMD Radeon", 1, 20, "b")],
        "dml_translation": True,
    })
    for stage in ("ocr", "translate"):
        assert [card.index for card in inv.choices(stage)] == [1, 0]
        assert inv.resolve(stage, "auto").name == "AMD Radeon"
        assert inv.resolve(stage, "dml:a").name == "Intel Arc"
        assert inv.resolve(stage, "cpu") == CPU


def test_integrated_only_default_and_manual_acceleration():
    inv = inventory_from({"dml": [dml("Radeon Graphics", 0, 30, "chip", False)],
                          "dml_translation": True})
    assert inv.preferred("ocr").index == 0
    assert inv.preferred("translate") == CPU
    assert inv.resolve("translate", "dml:chip").index == 0


def test_gpu_translation_requires_installed_model():
    inv = inventory_from({"dml": [dml("AMD", 0, 31, "chip")]})
    assert len(inv.ocr) == 1 and not inv.translate


def test_cuda_and_directml_have_different_index_spaces_and_reorder():
    data = {
        "dml": [dml("AMD", 0, 9, "a", rank=2), dml("RTX", 2, 10, "b", rank=1),
                dml("RTX", 1, 11, "c")],
        "cuda": [cuda("RTX", 0, 11, "d"), cuda("RTX", 1, 10, "e")],
        "dml_translation": True,
    }
    inv = inventory_from(data)
    assert inv.preferred("ocr").index == 1
    assert inv.preferred("translate").index == 0
    assert [d.key for d in inv.translate] == ["cuda:d", "cuda:e", "dml:a"]
    assert len({d.label for d in inv.translate}) == 3
    data["cuda"][0]["index"], data["cuda"][1]["index"] = 1, 0
    data["dml"][0]["index"], data["dml"][2]["index"] = 1, 0
    new = inventory_from(data)
    assert new.resolve("translate", "cuda:d").index == 1
    assert new.resolve("ocr", "dml:c").index == 0
    assert new.resolve("ocr", "dml:a").index == 1
    assert inventory_from({}).resolve("translate", "cuda:d") == CPU


def test_two_identical_adapters_without_stable_ids_do_not_alias():
    inv = inventory_from({"dml": [dml("GPU", 0, 1, "a"), dml("GPU", 1, 2, "a")]})
    assert inv.ocr[0].key != inv.ocr[1].key
    assert all(":session-" in d.key for d in inv.ocr)


def test_wrong_gpu_retries_on_cpu_and_subsequent_refresh_can_retry_gpu():
    card = inventory_from({"dml": [dml("AMD", 3, 18, "a")]}).ocr[0]
    seen = []

    def factory(device):
        seen.append(device)
        index = 1 if len(seen) == 1 else device.index
        return SimpleNamespace(device=device.kind, device_index=index)

    slot = ModelSlot("ocr", factory, lambda engine, _: engine.device)
    session = SimpleNamespace(devices=Devices(ocr=card), token=1)
    assert slot.run(session, None) == "cpu"
    assert slot.metrics()["ocr_fallback"]
    assert slot.run(session, None) == "cpu"
    assert seen == [card, CPU]
    session.token = 2
    assert slot.run(session, None) == "dml"
    assert not slot.metrics()["ocr_fallback"]


@pytest.fixture
def window(monkeypatch, tmp_path, qt_application):
    settings = QSettings(str(tmp_path / "test.ini"), QSettings.IniFormat)
    monkeypatch.setattr(app, "QSettings", lambda *_: settings)
    monkeypatch.setattr(app.GlobalHotkeys, "start", lambda *_: [])
    monkeypatch.setattr(app.MainWindow, "physical_rect", lambda *_: (0, 0, 1920, 1080))
    window = app.MainWindow(inventory=Inventory())
    yield window
    window.close()


def test_cpu_only_and_missing_device_keep_cpu_usable(window):
    assert window.selected_devices() == Devices()
    assert all(c.count() == 2 for c in window.device_combos.values())
    inv = inventory_from({"dml": [dml("Intel", 1, 45, "arc", False)], "dml_translation": True})
    window.on_devices(inv)
    combo = window.device_combos["translate"]
    combo.setCurrentIndex(combo.findData("dml:arc"))
    assert window.selected_devices().translate.index == 1
    window.on_devices(Inventory())
    assert window.selected_devices() == Devices()
    assert "暂用 CPU" in window.device_detail.text()
    window.on_devices(inv)
    assert combo.currentData() == "dml:arc"
    combo.setCurrentIndex(combo.findData("cpu"))
    window.on_devices(inv)
    assert window.selected_devices().translate == CPU
    assert window.selected_devices().ocr.index == 1


def test_saved_cpu_from_older_release_and_independent_combos(window):
    window.settings.setValue("device", "cpu")
    inv = inventory_from({"dml": [dml("AMD", 1, 1, "a")], "dml_translation": True})
    window.on_devices(inv)
    assert window.selected_devices() == Devices()
    window.device_combos["ocr"].setCurrentIndex(0)
    assert window.selected_devices() == Devices(ocr=inv.ocr[0])
    assert window.settings.value("devices/ocr") == "auto"
    assert window.settings.value("devices/translate") is None
