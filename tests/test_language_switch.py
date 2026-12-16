"""Language changes on live in-memory frames and an isolated offscreen UI."""
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QSettings

from linguaglass import app, pipeline, translation
from linguaglass.cadence import DetectionCadence
from linguaglass.devices import CPU, Device, Devices, Inventory
from linguaglass.languages import DEFAULT_PAIR, LANGUAGES
from linguaglass.types import Box, CaptureRegion, OCRLine


REGION = CaptureRegion(0, 0, 160, 60)


class Capture:
    def grab(self, region):
        return np.zeros((60, 160, 3), dtype=np.uint8)

    def close(self):
        pass


@pytest.fixture
def live(monkeypatch, qt_application):
    state = SimpleNamespace(sources=[], pairs=[], calls=[], outputs=[], errors=[],
                            entered=threading.Event(), resume=threading.Event())
    state.resume.set()

    class Recognizer:
        def __init__(self, device, source="en"):
            self.device = device
            state.sources.append(source)

        def __call__(self, frame):
            return [OCRLine("Pause", Box(10, 10, 80, 20))]

    class Translator:
        def __init__(self, device, source="en", target="zh"):
            self.device = device
            self.pair = source, target
            state.pairs.append(self.pair)

        def translate(self, texts):
            state.calls.append(self.pair)
            state.entered.set()
            if not state.resume.wait(8):
                raise TimeoutError("Test did not release translation")
            return ["-".join(self.pair) for _ in texts]

    def wait_for(predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            qt_application.processEvents()
            assert not state.errors
            if predicate():
                return
            time.sleep(.01)
        pytest.fail(f"No expected result, calls={state.calls}, outputs={state.outputs}")

    monkeypatch.setattr(pipeline, "OCRService", Recognizer)
    monkeypatch.setattr(translation, "LocalTranslator", Translator)
    state.wait_for = wait_for
    state.pipe = pipeline.Pipeline(capture_factory=Capture)
    state.pipe.lines_ready.connect(lambda rows: state.outputs.extend(r.text for r in rows if r.text))
    state.pipe.error.connect(state.errors.append)
    yield state
    state.resume.set()
    state.pipe.shutdown()
    assert not any(t.is_alive() for t in state.pipe._threads)


def test_language_switch_invalidates_cache_and_reuses_only_compatible_models(live):
    pipe = live.pipe
    for source, target in (("en", "fr"), ("en", "de"), ("fr", "de")):
        live.outputs.clear()
        pipe.start(REGION, source=source, target=target)
        expected = f"{source}-{target}"
        live.wait_for(lambda: expected in live.outputs)
        assert set(live.outputs) == {expected}
        assert pipe._cache == {"Pause": expected}

    # Starting the same direction again can reuse the last translation.
    live.outputs.clear()
    pipe.start(REGION, source="fr", target="de")
    live.wait_for(lambda: "fr-de" in live.outputs)
    assert live.sources == ["en", "fr"]
    assert live.calls == live.pairs == [("en", "fr"), ("en", "de"), ("fr", "de")]


def test_switch_discards_in_flight_translation(live):
    live.resume.clear()
    live.pipe.start(REGION, source="en", target="fr")
    live.wait_for(live.entered.is_set)
    live.pipe.start(REGION, source="en", target="de")
    live.resume.set()
    live.wait_for(lambda: "en-de" in live.outputs)
    assert "en-fr" not in live.outputs
    assert live.pipe._cache == {"Pause": "en-de"}
    assert live.calls == [("en", "fr"), ("en", "de")]


def test_setting_interval_preserves_session_in_flight_job_and_cache(live):
    pipe = live.pipe
    live.resume.clear()
    pipe.start(REGION, source="en", target="fr")
    live.wait_for(live.entered.is_set)
    session = pipe._session
    workers = tuple(pipe._threads)
    pipe.set_interval(33)
    assert pipe._metrics["interval_ms"] == 33
    live.resume.set()
    live.wait_for(lambda: "en-fr" in live.outputs)
    for ms in (500, 0):
        pipe.set_interval(ms)
        assert pipe._metrics["interval_ms"] == DetectionCadence(ms).interval_ms
        assert pipe._session is session and tuple(pipe._threads) == workers
        assert pipe._cache == {"Pause": "en-fr"}
        assert [row.text for row in pipe._current_translations()] == ["en-fr"]
    assert live.calls == live.pairs == [("en", "fr")]
    assert live.sources == ["en"]


@pytest.fixture
def make_window(monkeypatch, tmp_path, qt_application):
    # conftest creates the offscreen QApplication. Each window opens its own
    # settings object backed by the same test-specific file, never the registry.
    path = str(tmp_path / "preferences.ini")
    monkeypatch.setattr(app, "QSettings", lambda *_: QSettings(path, QSettings.IniFormat))
    monkeypatch.setattr(app.GlobalHotkeys, "start", lambda *_: [])
    monkeypatch.setattr(app.MainWindow, "physical_rect", lambda *_: (0, 0, 1920, 1080))
    windows = []

    def create(inventory=Inventory()):
        window = app.MainWindow(inventory=inventory)
        windows.append(window)
        return window

    yield create
    for window in windows:
        window.close()


def select(combo, value):
    index = combo.findData(value)
    assert index >= 0
    combo.setCurrentIndex(index)


def test_language_choices_swap_and_persistence(make_window):
    window = make_window()
    assert window.language_pair == DEFAULT_PAIR
    assert window.interval_combo.currentData() == 0
    for combo in (window.source_combo, window.target_combo):
        assert {combo.itemData(i) for i in range(combo.count())} == set(LANGUAGES)
    select(window.source_combo, "ja")
    select(window.target_combo, "fr")
    assert window.language_pair == ("ja", "fr")
    window.swap_button.click()
    assert window.language_pair == ("fr", "ja")
    # Selecting the current source as target swaps the pair, avoiding fr→fr.
    select(window.target_combo, "fr")
    assert window.language_pair == ("ja", "fr")
    select(window.interval_combo, 33)
    window.settings.sync()
    window.close()
    reopened = make_window()
    assert reopened.language_pair == ("ja", "fr")
    assert (reopened.source_combo.currentData(), reopened.target_combo.currentData()) == ("ja", "fr")
    assert reopened.language_label.text() == f"{LANGUAGES['ja']} → {LANGUAGES['fr']}"
    assert reopened.interval_combo.currentData() == 33


def test_multilingual_cpu_fallback_preserves_directml_preference(make_window):
    dml = Device("dml", 0, "arc", "Intel Arc")
    inventory = Inventory((dml,), (dml,))
    window = make_window(inventory)
    select(window.device_combos["translate"], dml.key)
    assert window.selected_devices() == Devices(dml, dml)
    select(window.target_combo, "fr")
    assert window.selected_devices() == Devices(dml, CPU)
    assert window.device_combos["translate"].findData(dml.key) == -1
    assert window.settings.value("devices/translate") == dml.key
    window.settings.sync()
    window.close()
    reopened = make_window(inventory)
    assert reopened.selected_devices() == Devices(dml, CPU)
    select(reopened.target_combo, "zh")
    assert reopened.device_combos["translate"].currentData() == dml.key
    assert reopened.selected_devices() == Devices(dml, dml)
