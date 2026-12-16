"""Exercise the hardware page without probing, capturing or launching a child."""
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject, QSettings, Signal

from linguaglass import app, cpu_runtime, performance, ui
from linguaglass.devices import CPU, Device, Devices, Inventory
from linguaglass.performance import Job
from linguaglass.grouping import GroupPlan


RTX = Device("dml", 1, "rtx", "NVIDIA RTX", True)
CUDA = Device("cuda", 0, "nvidia", "NVIDIA RTX")
ARC = Device("dml", 0, "arc", "Intel Arc")
CARDS = Inventory((RTX, ARC), (CUDA, ARC))


class FakeProcess(QObject):
    """Drive the production QProcess signal handlers and temporary JSON files."""
    finished = Signal(int, int)
    errorOccurred = Signal(int)
    NormalExit, CrashExit, FailedToStart = 0, 1, 2
    killed = False

    def start(self, program, args):
        assert args[-3] == "--measure-stage"
        self.request = json.loads(args[-2])
        self.output = Path(args[-1])

    def complete(self, result):
        self.output.write_text(json.dumps(result), encoding="utf-8")
        self.finished.emit(0, self.NormalExit)

    def kill(self):
        self.killed = True
        self.finished.emit(1, self.CrashExit)

    def waitForFinished(self, timeout):
        return self.killed


@pytest.fixture
def make_window(monkeypatch, tmp_path, qt_application):
    # conftest starts Qt offscreen. Different instances reopen one temporary
    # settings file to exercise persistence without accessing the user profile.
    ini = str(tmp_path / "hardware.ini")
    monkeypatch.setattr(app, "QSettings", lambda *_: QSettings(ini, QSettings.IniFormat))
    monkeypatch.setattr(app.GlobalHotkeys, "start", lambda *_: [])
    monkeypatch.setattr(app.MainWindow, "physical_rect",
                        lambda w: w.current_screen().geometry().getRect())
    for module in (cpu_runtime, performance, ui):
        monkeypatch.setattr(module, "available_threads", lambda: 8)
    monkeypatch.setattr(performance, "QProcess", FakeProcess)
    windows = []

    def create(inventory=CARDS):
        window = app.MainWindow(inventory=inventory, auto_tune=False)
        windows.append(window)
        monkeypatch.setattr(window.pipeline, "start", Mock())
        return window

    yield create
    for window in windows:
        window.close()


def select(combo, key):
    index = combo.findData(key)
    assert index >= 0 and combo.model().item(index).isEnabled()
    combo.setCurrentIndex(index)


def test_automatic_routing_uses_measured_winners_and_persists_per_model(make_window):
    window = make_window()
    assert window._mode() == "auto" and window.selected_devices() == Devices(RTX, CUDA)
    window.running = True
    window._start_session()
    window.tune_button.click()
    tuning = window.calibration
    assert tuning.process.request["stage"] == "threads"
    tuning.process.complete({"threads": 3, "scores": {"1": 65, "3": 28}})
    values = {Job("ocr"): 45, Job("ocr", RTX): 19, Job("ocr", ARC): 12,
              Job("translate"): 28, Job("translate", CUDA): 45, Job("translate", ARC): 75}
    for _ in range(len(values)):
        request = tuning.process.request
        assert request["threads"] == 3
        job = Job(request["stage"], Device(**request["device"]))
        tuning.process.complete(values.pop(job))

    assert tuning.process.request["stage"] == "batches"
    tuning.process.complete({"parallel": False, "single_ms": 140., "dual_ms": None, "group_scores": {"2+1": 160.}})
    pairs = []
    while tuning.busy:
        request = tuning.process.request
        assert request["stage"] == "pair" and request["threads"] == 3
        combo = Devices(Device(**request["device"]), Device(**request["translator"]))
        assert combo not in pairs
        pairs.append(combo)
        cost = 40 if combo == Devices(ARC, CPU) else 85
        tuning.process.complete({"subtitle": cost, "page": cost * 2, "dense": cost * 5})
    assert 2 <= len(pairs) <= 4
    assert Devices(ARC, CPU) in pairs and Devices(RTX, CUDA) in pairs
    assert not tuning.busy and not tuning.timeout.isActive()
    assert window.selected_devices() == Devices(ARC, CPU)
    assert window.pipeline.start.call_count == 2  # Initial plan, then one update.
    assert window.pipeline.start.call_args.kwargs["threads"] == 3
    assert window.pipeline.start.call_args.kwargs["device"] == Devices(ARC, CPU)
    assert "12.0 ms" in window.calibration_detail.toolTip()
    assert "28.0 ms" in window.calibration_detail.toolTip()
    assert "字幕 40 ms" in window.calibration_detail.text()
    assert "Intel Arc" in window.calibration_detail.toolTip()
    window.start_calibration()  # Existing measurements should make this a no-op.
    assert not tuning.busy and window.pipeline.start.call_count == 2
    window.settings.sync()
    window.close()

    other = make_window()
    assert other._plan() == (Devices(ARC, CPU), 3, False)
    select(other.thread_combo, 2)
    assert other.measurements.read(Job("translate"), other.language_pair, 2) is None
    assert other.measurements.read(Job("translate", CUDA), other.language_pair, 2) == 45
    select(other.thread_combo, 0)
    assert other._plan() == (Devices(ARC, CPU), 3, False)
    select(other.target_combo, "fr")  # Reuse the OCR family, but switch translators.
    assert other.selected_devices() == Devices(ARC, CUDA)
    select(other.source_combo, "ko")  # No scores for the Korean recognizer.
    assert other.selected_devices() == Devices(RTX, CUDA)
    select(other.source_combo, "en")
    select(other.target_combo, "zh")
    assert other._plan() == (Devices(ARC, CPU), 3, False)


def test_custom_devices_survive_cpu_gpu_modes_and_restart(make_window):
    window = make_window()
    select(window.device_combos["ocr"], ARC.key)
    assert window._mode() == "custom"
    select(window.device_combos["translate"], "cpu")
    assert window.selected_devices() == Devices(ARC, CPU)
    select(window.mode_combo, "cpu")
    assert window.selected_devices() == Devices(CPU, CPU)
    assert all(not combo.isEnabled() for combo in window.device_combos.values())
    assert window._jobs() == [Job("threads"), Job("ocr"), Job("translate")]
    select(window.mode_combo, "gpu")
    assert window.selected_devices() == Devices(RTX, CUDA)
    assert not window.thread_combo.isEnabled()
    assert all(job.device != CPU for job in window._jobs())
    select(window.mode_combo, "custom")
    assert window.selected_devices() == Devices(ARC, CPU)
    window.settings.sync()
    window.close()
    other = make_window()
    assert other._mode() == "custom" and other.selected_devices() == Devices(ARC, CPU)


def test_temporary_adapter_choice_survives_edits_but_is_never_persisted(make_window):
    transient = Device("dml", 2, "session-2", "Second GPU")
    inventory = Inventory((RTX, transient), (CUDA,))
    window = make_window(inventory)
    select(window.device_combos["ocr"], transient.key)
    assert window.selected_devices().ocr == transient
    select(window.thread_combo, 2)
    assert window.selected_devices().ocr == transient
    select(window.device_combos["translate"], "cpu")
    select(window.target_combo, "fr")
    assert window.selected_devices() == Devices(transient, CPU)
    assert window.settings.value("devices/ocr") != transient.key
    window.settings.sync()
    window.close()
    reopened = make_window(inventory)
    assert reopened.device_combos["ocr"].currentData() == "auto"
    assert reopened.selected_devices() == Devices(RTX, CPU)


def test_manual_threads_bypass_tuning_and_follow_running_cpu_session(make_window):
    window = make_window()
    select(window.mode_combo, "cpu")
    window.running = True
    window._start_session()
    select(window.thread_combo, 2)
    assert window._jobs() == [Job("ocr"), Job("translate")]
    assert window._plan() == (Devices(), 2, False)
    assert window.pipeline.start.call_args.kwargs["threads"] == 2
    assert window.pipeline.start.call_args.kwargs["device"] == Devices()
    window.settings.sync()
    window.close()
    other = make_window()
    assert other.thread_combo.currentData() == 2 and other._thread_count() == 2
    assert other._mode() == "cpu"
    select(other.thread_combo, 0)
    assert other._jobs()[0] == Job("threads")


def test_gpu_only_pauses_instead_of_silently_using_cpu(make_window):
    window = make_window(Inventory((ARC,), (ARC,)))
    select(window.mode_combo, "gpu")
    window.running = True
    window._start_session()
    assert window.pipeline.start.call_args.kwargs["gpu_only"] is True
    assert window.pipeline.start.call_args.kwargs["device"] == Devices(ARC, ARC)
    select(window.target_combo, "fr")
    assert not window.running and window._gpu_blocked
    assert window.pipeline.start.call_count == 1
    assert not window.tune_button.isEnabled() and not window._jobs()
    with pytest.raises(ValueError, match="GPU"):
        window.selected_devices()
    assert all(combo.currentIndex() == -1 for combo in window.device_combos.values())
    select(window.target_combo, "zh")
    assert not window._gpu_blocked and window.selected_devices() == Devices(ARC, ARC)
    window.on_devices(Inventory())
    assert window._gpu_blocked
    assert not window.mode_combo.model().item(window.mode_combo.findData("gpu")).isEnabled()
    select(window.mode_combo, "cpu")
    assert not window._gpu_blocked and window.selected_devices() == Devices()


def test_saved_gpu_mode_and_oversized_cpu_budget_on_new_computer(make_window):
    previous = make_window()
    select(previous.mode_combo, "gpu")
    previous.settings.setValue("performance/threads", 32)
    previous.settings.sync()
    previous.close()

    current = make_window(Inventory())
    assert current._gpu_blocked and current._mode() == "gpu"
    assert current.thread_combo.currentData() == 0
    assert not current._jobs()
    select(current.mode_combo, "cpu")
    assert current.selected_devices() == Devices()
    assert 1 <= current._thread_count() <= 8
    assert current.thread_combo.count() == 9  # Automatic plus 1–8 logical CPUs.


def test_cancel_disregards_late_signals_and_keeps_previous_plan(make_window):
    window = make_window()
    before = window._plan()
    window.tune_button.click()
    tuning = window.calibration
    assert tuning.busy and tuning.timeout.isActive()
    # A partial recommendation and a failure must both be rolled back.
    tuning.process.complete({"threads": 2, "scores": {"2": 30}})
    tuning.process.errorOccurred.emit(FakeProcess.FailedToStart)
    interrupted = tuning.process
    window.tune_button.click()
    assert interrupted.killed and not tuning.busy and not tuning.timeout.isActive()
    assert window._plan() == before
    assert not window.measurements.saved and not window.measurements.failed
    window.tune_button.click()
    current = tuning.process
    interrupted.finished.emit(0, interrupted.NormalExit)
    assert tuning.process is current and tuning.busy
    select(window.target_combo, "fr")
    assert current.killed and not tuning.busy
    assert not window.measurements.saved and not window.measurements.failed


@pytest.mark.parametrize("failure", ("timeout", "launch", "invalid"))
def test_calibration_recovers_after_failed_job_and_allows_retry(make_window, failure):
    window = make_window()
    select(window.mode_combo, "cpu")
    select(window.thread_combo, 2)
    tuning = window.calibration
    completed = []
    tuning.finished.connect(lambda ok, failed: completed.append((ok, failed)))
    window.tune_button.click()
    process = tuning.process
    assert process.request["stage"] == "ocr"
    if failure == "timeout":
        tuning.timeout.timeout.emit()
        assert process.killed
    elif failure == "launch":
        process.errorOccurred.emit(process.FailedToStart)
    else:
        process.complete(-1)
    assert tuning.process.request["stage"] == "translate"
    tuning.process.complete(27)
    assert completed == [(1, 1)] and not tuning.busy
    assert window.measurements.read(Job("ocr"), window.language_pair, 2) is None
    assert window.measurements.read(Job("translate"), window.language_pair, 2) == 27
    assert "1 项测速未完成" in window.calibration_detail.text()
    window.tune_button.click()
    tuning.process.complete(14)
    tuning.process.complete(28)
    assert tuning.process.request["stage"] == "batches"
    tuning.process.complete({"parallel": True, "single_ms": 158., "dual_ms": 120.})
    assert completed[-1] == (3, 0) and window.measurements.parallel(window.language_pair, 2)
    assert not window.measurements.parallel(window.language_pair, 4)
    assert not window.measurements.failed
    assert window.measurements.read(Job("ocr"), window.language_pair, 2) == 14


def test_automatic_uses_observed_density_after_calibration_then_honors_manual_mode(make_window, monkeypatch):
    window = make_window()
    window.running = True
    window._start_session()
    window.tune_button.click()
    tuning = window.calibration
    tuning.process.complete({"threads": 3, "scores": {"1": 65, "3": 28}})
    ms = [45, 19, 12, 28, 45, 75]
    for value in ms:
        tuning.process.complete(value)
    assert tuning.process.request["stage"] == "batches"
    tuning.process.complete({"parallel": False, "single_ms": 140., "dual_ms": None, "group_scores": {}})
    window.adapt_hardware({"completed_scan": {"id": 1, "rows": 52}})
    while tuning.busy:
        req = tuning.process.request
        pair = Devices(Device(**req["device"]), Device(**req["translator"]))
        timing = {"subtitle": 100, "page": 300, "dense": 500}
        if pair == Devices(RTX, CUDA):
            timing["dense"] = 290
        if pair == Devices(ARC, CPU):
            timing["subtitle"] = 50
        tuning.process.complete(timing)
    assert window._profile == "dense" and window.selected_devices() == Devices(RTX, CUDA)
    reroute = Mock(return_value=True)
    monkeypatch.setattr(window.pipeline, "reroute", reroute)
    for serial in range(2, 5):
        window.adapt_hardware({"completed_scan": {"id": serial, "rows": 1, "fresh": True,
                                                   "partial": False, "chars": 24, "ms": 85}})
    assert window._profile == "subtitle" and window.selected_devices() == Devices(ARC, CPU)
    assert reroute.call_count == 1
    select(window.mode_combo, "cpu")
    for serial in range(5, 9):
        window.adapt_hardware({"completed_scan": {"id": serial, "rows": 52}})
    assert window.selected_devices() == Devices() and reroute.call_count == 1


def test_groups_save_dialog_restore_and_explicit_gpu_priority(make_window):
    window = make_window()
    select(window.thread_combo, 4)
    window.group_button.click()
    dialog = window.group_editor
    assert dialog.values() == ("auto", ())
    select(dialog.mode_combo, "manual")
    select(dialog.count_combo, 3)
    for field, value in zip(dialog.fields, (2, 3, 1)):
        field.setValue(value)
    dialog.save_button.click()
    assert window.group_editor is None and window.group_plan == GroupPlan("manual", (2, 3, 1))
    assert window._plan() == (Devices(RTX, CPU), 6, False)
    assert not window.thread_combo.isEnabled() and window.thread_combo.currentData() == 6
    assert window.settings.value("performance/threads", type=int) == 4
    assert [job for job in window._jobs() if job.stage == "translate"] == [Job("translate")]
    assert Job("threads") not in window._jobs()
    assert window._pair_jobs() == []
    window.settings.sync()
    window.close()
    window = make_window()
    assert window.group_plan.groups == (2, 3, 1)
    assert window._plan() == (Devices(RTX, CPU), 6, False)
    select(window.device_combos["translate"], CUDA.key)
    assert window.selected_devices().translate == CUDA
    assert "已指定显卡" in window.calibration_detail.text()
    select(window.mode_combo, "gpu")
    assert not window.group_button.isEnabled() and not window.thread_combo.isEnabled()
    assert all(job.device != CPU for job in window._jobs())
    select(window.mode_combo, "cpu")
    assert window.group_button.isEnabled()
    window.group_button.click()
    select(window.group_editor.mode_combo, "single")
    window.group_editor.save_button.click()
    assert window.thread_combo.isEnabled() and window._thread_count() == 4
    assert window.group_plan.mode == "single" and not window._pair_jobs()


def test_manual_layouts_with_same_total_trigger_new_engines_and_new_scores(make_window):
    window = make_window()
    select(window.mode_combo, "cpu")
    window.running = True
    window._start_session()
    window.apply_groups(GroupPlan("manual", (1, 3)))
    window.tune_button.click()
    calibration = window.calibration
    assert calibration.process.request["group_plan"] == {"mode": "manual", "groups": [1, 3]}
    calibration.process.complete(42)
    assert calibration.process.request["stage"] == "translate"
    assert calibration.process.request["threads"] == 4
    calibration.process.complete(62)
    assert not calibration.busy
    assert window.measurements.read(Job("translate"), window.language_pair, 4) == 62
    window.apply_groups(GroupPlan("manual", (3, 1)))
    assert window.pipeline.start.call_args.kwargs["group_plan"].groups == (3, 1)
    assert window.measurements.read(Job("translate"), window.language_pair, 4) is None
    assert window.measurements.read(Job("ocr"), window.language_pair, 4) == 42
    window.apply_groups(GroupPlan("manual", (1, 3)))
    assert window.measurements.read(Job("translate"), window.language_pair, 4) == 62


def test_group_tuning_respects_budget_threshold_and_auto_only(make_window):
    window = make_window()
    pair, count = window.language_pair, 4
    data = window.measurements
    result = dict(single_ms=100., dual_ms=88., parallel=True,
                  group_scores={"1+1+1+1": 82., "2+1+1": 91., "8+8": 1})
    data.saved[data.key(Job("batches"), pair, count)] = result
    key = data.key(Job("pair", CPU, CPU), pair, count)
    assert data.runtime_plan(pair, count, CPU).groups == (1, 1, 1, 1)
    assert not data.parallel(pair, count)
    assert data.runtime_plan(pair, count, CUDA) == GroupPlan()
    result["group_scores"]["1+1+1+1"] = 100
    assert data.key(Job("pair", CPU, CPU), pair, count) != key
    assert data.parallel(pair, count) and not data.runtime_plan(pair, count, CPU).groups
    result["dual_ms"] = 94.
    assert not data.parallel(pair, count) and data.runtime_plan(pair, count, CPU) == GroupPlan()
    result["dual_ms"] = 20.
    window.apply_groups(GroupPlan("single"))
    assert not data.parallel(pair, count)
    assert data.runtime_plan(pair, count, CPU) == GroupPlan("single")


def test_saved_budget_too_large_reverts_to_auto_without_overwriting_user(make_window):
    w = make_window()
    raw = '{"mode":"manual","groups":[5,4]}'
    w.settings.setValue("performance/groups", raw)
    w.settings.sync()
    w.close()
    other = make_window()
    assert other.group_plan == GroupPlan() and other.group_warning
    assert other.settings.value("performance/groups") == raw
    with pytest.raises(ValueError):
        other.apply_groups(GroupPlan("manual", (2, 4, 3)))
    other.apply_groups(GroupPlan())
    assert not other.group_warning


@pytest.mark.parametrize("invalid", [None, 12, {"mode": "guided", "groups": []},
    {"mode": "single", "groups": [1]}, {"mode": "manual", "groups": [True,1]},
    {"mode": "manual", "groups": [-1,3]}, {"mode": "manual", "groups": [2,3,1,1,1]}])
def test_group_setting_validation(invalid):
    with pytest.raises(ValueError):
        GroupPlan.parse(invalid)


def test_partial_edit_retests_even_on_cached_startup_and_honors_pinned_ocr(make_window, monkeypatch):
    w = make_window()
    assert not w._auto_tune and not w._tune_delay.isActive()
    assert w._mode() == "auto" and w.group_plan == GroupPlan() and not w._manual_count()
    assert all(c.currentData() == "auto" for c in w.device_combos.values())
    # Two quick edits. The tuning timer must use only the final choices, even if
    # the user goes back to the home page before the delay has elapsed.
    w.pages.setCurrentIndex(2)
    select(w.thread_combo, 3)
    select(w.device_combos["ocr"], ARC.key)
    w.pages.setCurrentIndex(0)
    data = w.measurements
    for job in w._jobs() + [Job("ocr", RTX)]:
        data.saved[data.key(job, w.language_pair, 3)] = 1.
    for device in (ARC, RTX):
        key = data.key(Job("pair", device, CPU), w.language_pair, 3)
        data.saved[key] = dict(subtitle=1, page=1, dense=1)
    assert w._tune_delay.isActive()
    w._tune_delay.timeout.emit()
    tuning = w.calibration
    assert not w._tune_delay.isActive() and tuning.busy and tuning.force
    assert not w._retune_pending
    for stage, device, elapsed in (("ocr", ARC, 15), ("translate", CPU, 17),
                                   ("translate", CUDA, 25), ("translate", ARC, 31)):
        req = tuning.process.request
        assert req["stage"] == stage and Device(**req["device"]) == device
        assert req["threads"] == 3
        tuning.process.complete(elapsed)
    assert tuning.process.request["stage"] == "batches"
    tuning.process.complete(dict(single_ms=80., dual_ms=None, parallel=False,
                                 group_scores={"2+1": 49.}))
    chosen = set()
    while tuning.busy:
        req = tuning.process.request
        assert req["stage"] == "pair" and req["threads"] == 3
        assert Device(**req["device"]) == ARC
        translator = Device(**req["translator"])
        assert req["group_plan"]["groups"] == ([2, 1] if translator == CPU else [])
        chosen.add(translator)
        # CUDA has worse isolated throughput but lower total latency here.
        cost = 45 if translator == CUDA else 90
        tuning.process.complete(dict(subtitle=cost, page=cost, dense=55 if translator == CPU else 140))
    assert chosen == {CPU, CUDA, ARC}
    assert w.selected_devices() == Devices(ARC, CUDA)
    assert w._manual_count() == 3 and w.group_plan.mode == "auto"
    assert not w._tune_delay.isActive()
    w.running = True
    w._start_session()
    assert not w.pipeline.start.call_args.kwargs["parallel"]
    reroute = Mock(return_value=True)
    monkeypatch.setattr(w.pipeline, "reroute", reroute)
    for serial in (1, 2, 3):
        w.adapt_hardware(dict(completed_scan=dict(id=serial, rows=25, chars=100, ms=100,
                                                   fresh=True, partial=False)))
    assert w.selected_devices() == Devices(ARC, CPU) and reroute.call_count == 1
    assert w.device_combos["ocr"].currentData() == ARC.key
    assert w.device_combos["translate"].currentData() == "auto"
    assert w.settings.value("performance/threads", type=int) == 3
    assert w.settings.value("devices/ocr") == ARC.key
    assert not w._tune_delay.isActive()


def test_failed_optional_adapter_still_retests_cached_cpu_grouping(make_window):
    w = make_window()
    select(w.thread_combo, 2)
    select(w.device_combos["translate"], "cpu")
    data = w.measurements
    data.saved[data.key(Job("batches"), w.language_pair, 2)] = dict(
        single_ms=90., dual_ms=110., parallel=False)
    data.saved[data.key(Job("ocr", RTX), w.language_pair, 2)] = 1.
    assert not data.parallel(w.language_pair, 2)
    w._tune_delay.timeout.emit()
    tune = w.calibration
    for device in (CPU, RTX, ARC):
        req = tune.process.request
        assert req["stage"] == "ocr" and Device(**req["device"]) == device
        if device == RTX:
            tune.process.errorOccurred.emit(FakeProcess.FailedToStart)
        else:
            tune.process.complete(23.)
    assert tune.process.request["stage"] == "translate"
    tune.process.complete(30.)
    assert tune.errors == 1 and tune.process.request["stage"] == "batches"
    tune.process.complete(dict(single_ms=90., dual_ms=54., parallel=True))
    while tune.busy:
        req = tune.process.request
        assert req["stage"] == "pair" and req["parallel"] is True
        assert Device(**req["device"]) in (CPU, ARC) and Device(**req["translator"]) == CPU
        tune.process.complete(dict(subtitle=47., page=100., dense=200.))
    assert data.parallel(w.language_pair, 2) and len(w._pair_scores) == 2
    assert data.read(Job("ocr", RTX), w.language_pair, 2) is None
    assert "1 项测速未完成" in w.calibration_detail.text()


def test_manual_groups_with_gpu_translation_only_compare_ocr_devices(make_window):
    w = make_window()
    select(w.device_combos["translate"], CUDA.key)
    w.apply_groups(GroupPlan("manual", (2, 1)))
    w._tune_delay.timeout.emit()
    tune = w.calibration
    for device in (CPU, RTX, ARC, CUDA):
        req = tune.process.request
        assert req["stage"] == ("translate" if device == CUDA else "ocr")
        assert Device(**req["device"]) == device and req["threads"] == 3
        assert req["group_plan"] == {"mode": "manual", "groups": [2, 1]}
        tune.process.complete(15)
    while tune.busy:
        req = tune.process.request
        assert req["stage"] == "pair" and Device(**req["translator"]) == CUDA
        assert req["group_plan"]["groups"] == [2, 1]
        cost = 40 if Device(**req["device"]) == CPU else 70
        tune.process.complete(dict(subtitle=cost, page=cost, dense=cost))
    assert len(w._pair_scores) == 3 and w.selected_devices() == Devices(CPU, CUDA)
    assert w.group_plan == GroupPlan("manual", (2, 1)) and w._manual_count() == 3
    select(w.device_combos["ocr"], RTX.key)
    assert not w._tune_delay.isActive() and not w._pair_scores
    assert w.selected_devices() == Devices(RTX, CUDA)


def test_edit_during_automatic_run_discards_late_results_and_preserves_saved_values(make_window):
    w = make_window()
    select(w.device_combos["ocr"], ARC.key)
    w._tune_delay.timeout.emit()
    tune = w.calibration
    tune.process.complete({"threads": 5, "scores": {"5": 37.}})
    prior = tune.process
    select(w.device_combos["ocr"], RTX.key)
    assert prior.killed and w._tune_delay.isActive() and not w.measurements.saved
    select(w.thread_combo, 2)
    w._tune_delay.timeout.emit()
    current = tune.process
    assert current.request["stage"] == "ocr" and Device(**current.request["device"]) == RTX
    assert current.request["threads"] == 2
    prior.finished.emit(0, prior.NormalExit)
    assert tune.process is current and not w.measurements.saved
    w.tune_button.click()
    assert not tune.busy and not w._tune_delay.isActive() and not w._retune_pending
    assert w.selected_devices().ocr == RTX and w._thread_count() == 2


def test_both_pinned_retest_only_when_cpu_optimization_remains(make_window):
    w = make_window()
    select(w.device_combos["ocr"], ARC.key)
    select(w.device_combos["translate"], "cpu")
    assert w._tune_delay.isActive() and w._jobs()[0] == Job("threads")
    select(w.thread_combo, 2)
    assert w._tune_delay.isActive()  # automatic groups still need a comparison
    w.apply_groups(GroupPlan("single"))
    assert not w._tune_delay.isActive()
    select(w.thread_combo, 0)
    assert w._tune_delay.isActive()  # threads back on automatic
    w._tune_delay.timeout.emit()
    tune = w.calibration
    tune.process.complete({"threads": 3, "scores": {"3": 24.}})
    for stage in ("ocr", "translate"):
        assert tune.process.request["stage"] == stage and tune.process.request["threads"] == 3
        tune.process.complete(20.)
    assert not tune.busy and w._thread_count() == 3 and not w._pair_scores
    select(w.device_combos["ocr"], RTX.key)
    assert w.measurements.read(Job("threads"), w.language_pair) is None
    select(w.device_combos["ocr"], ARC.key)
    assert w._thread_count() == 3 and w._tune_delay.isActive()


def test_missing_pinned_adapter_temporarily_limits_combinations_to_cpu(make_window):
    w = make_window()
    select(w.device_combos["ocr"], ARC.key)
    w.on_devices(Inventory((RTX,), (CUDA,)))
    assert w._pool("ocr") == (CPU,) and w.selected_devices().ocr == CPU
    assert w.settings.value("devices/ocr") == ARC.key
    assert w._missing_adapters == ["识别"]
    w.on_devices(CARDS)
    assert w.selected_devices().ocr == ARC and not w._missing_adapters


def test_synchronous_cancel_from_progress_slot_cannot_launch_a_stale_child(make_window):
    w = make_window()
    w.calibration.progress.connect(lambda _: w.cancel_calibration())
    w.start_calibration(force=True)
    assert not w.calibration.busy and not w.calibration.timeout.isActive()
    assert w.calibration.process is None and not w.measurements.saved
