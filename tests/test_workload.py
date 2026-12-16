import weakref

import numpy as np
import pytest

from linguaglass import workload
from linguaglass.devices import CPU, Device, Devices, Inventory
from linguaglass.workload import choose_devices, measure_stage


RTX = Device("dml", 1, "rtx-dxgi", "NVIDIA RTX", True)
CUDA = Device("cuda", 0, "rtx-cuda", "NVIDIA RTX")
ARC = Device("dml", 0, "arc", "Intel Arc")
CARDS = Inventory((RTX, ARC), (CUDA, ARC))


def test_choose_measured_stages_independently_and_ignore_stale_results():
    scores = {"ocr": {RTX.key: 10, ARC.key: 5, "cpu": 14, "dml:old": 1},
              "translate": {"cpu": 7, CUDA.key: 10, ARC.key: 16}}
    assert choose_devices(CARDS, scores) == Devices(ARC, CPU)
    assert choose_devices(CARDS, scores, gpu_only=True) == Devices(ARC, CUDA)
    assert choose_devices(Inventory(), scores) == Devices()


def test_only_unmeasured_stage_uses_hardware_preference():
    assert choose_devices(CARDS, {}) == Devices(RTX, CUDA)
    assert choose_devices(Inventory((ARC,), (ARC,)), {}) == Devices(ARC, CPU)
    scores = {"ocr": {ARC.key: 3, RTX.key: 0, "cpu": -1},
              "translate": {CUDA.key: float("nan"), ARC.key: float("inf"), "cpu": None}}
    assert choose_devices(CARDS, scores) == Devices(ARC, CUDA)


def test_ties_prefer_separate_hardware_across_different_apis():
    scores = {"ocr": {RTX.key: 4, ARC.key: 4}, "translate": {CUDA.key: 9}}
    assert choose_devices(CARDS, scores) == Devices(ARC, CUDA)
    # Do not select a slower device solely to separate the two stages.
    scores["ocr"][ARC.key] = 8
    assert choose_devices(CARDS, scores) == Devices(RTX, CUDA)
    scores = {"ocr": {ARC.key: 2}, "translate": {ARC.key: 4, "cpu": 4}}
    assert choose_devices(CARDS, scores) == Devices(ARC, CPU)


@pytest.mark.parametrize("inventory", [Inventory(), Inventory((RTX,), ()), Inventory((), (CUDA,)),
                                       Inventory((CUDA,), (CUDA,))])
def test_gpu_only_requires_two_supported_stages(inventory):
    with pytest.raises(ValueError, match="GPU"):
        choose_devices(inventory, {}, gpu_only=True)


def test_gpu_only_can_share_one_card_when_no_scores_are_available():
    assert choose_devices(Inventory((ARC,), (ARC,)), {}, gpu_only=True) == Devices(ARC, ARC)


@pytest.fixture
def timer(monkeypatch):
    # Warm-up 110 ms, measured 4, 55, 9 ms. Including warm-up or using
    # the mean instead of median produces a different answer.
    readings = iter([0, .110, .5, .504, 1, 1.055, 1.5, 1.509])
    monkeypatch.setattr(workload, "perf_counter", lambda: next(readings))


@pytest.mark.parametrize("source,family", [("ja", "en"), ("ko", "ko"), ("ru", "ru"), ("uk", "ru")])
def test_ocr_uses_correct_recognizer_and_releases_sessions(monkeypatch, timer, source, family):
    frames = []
    refs = []

    class Reader:
        def __init__(self, *, device, device_index, source):
            assert (device, device_index, source) == ("dml", RTX.index, family)
            self.device, self.device_index = device, device_index
            self.cycle = self
            refs.append(weakref.ref(self))

        def __call__(self, frame):
            frames.append(frame)
            return ["first", "second"]

    monkeypatch.setattr(workload, "OCRService", Reader)
    assert measure_stage("ocr", RTX, source, "zh", 4) == pytest.approx(9)
    assert len(frames) == 4 and all(frame is frames[0] for frame in frames)
    assert frames[0].shape == (144, 640, 3) and frames[0].dtype == np.uint8
    assert frames[0].min() < frames[0].max()
    assert len(refs) == 1 and refs[0]() is None


@pytest.mark.parametrize("device,pair", [(CPU, ("en", "zh")), (CPU, ("ja", "ko")),
                                         (CUDA, ("uk", "it")), (ARC, ("en", "zh"))])
def test_translation_uses_fixed_uncached_batch_on_chosen_device(monkeypatch, timer, device, pair):
    options, batches = [], []

    class Translator:
        cache_hits = 0

        def __init__(self, **kwargs):
            options.append(kwargs)
            self.device = kwargs.get("device", "dml")
            self.device_index = kwargs.get("device_index", 0)

        def translate(self, texts):
            batches.append(tuple(texts))
            return ["one", "two"]

    is_dml = device.kind == "dml"
    monkeypatch.setattr(workload, "DmlTranslator" if is_dml else "LocalTranslator", Translator)
    assert measure_stage("translate", device, *pair, threads=3) == pytest.approx(9)
    assert len(batches) == 4 and len(set(batches)) == 1 and len(set(batches[0])) == 2
    expected = {"cache_size": 0}
    if is_dml:
        expected.update(device_index=ARC.index)
    else:
        expected.update(**device.kwargs(), source="en", target="zh" if pair == ("en", "zh") else "fr")
        if device == CPU:
            expected["threads"] = 3
    assert options == [expected]


@pytest.mark.parametrize("failure", ["cpu", "other_card", "cache", "empty", "error"])
def test_failed_gpu_run_is_not_recorded_as_success(monkeypatch, failure):
    class Translator:
        cache_hits = 0
        device = CUDA.kind
        device_index = CUDA.index

        def __init__(self, **kwargs):
            assert kwargs["device"] == "cuda"  # No retry with CPU.

        def translate(self, texts):
            if failure == "cpu":
                self.device = "cpu"
            elif failure == "other_card":
                self.device_index += 1
            elif failure == "cache":
                self.cache_hits += 1
            elif failure == "empty":
                return []
            else:
                raise RuntimeError("GPU failed")
            return ["first", "second"]

    monkeypatch.setattr(workload, "LocalTranslator", Translator)
    with pytest.raises(RuntimeError):
        measure_stage("translate", CUDA, "en", "zh", 4)


@pytest.mark.parametrize("stage,device", [("other", CPU), ("translate", ARC),
                                         ("translate", Device("dml")), ("ocr", CUDA)])
def test_unsupported_workloads_are_rejected(stage, device):
    with pytest.raises(ValueError):
        measure_stage(stage, device, "en", "fr", 4)
