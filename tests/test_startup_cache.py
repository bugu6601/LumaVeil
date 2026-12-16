"""Exercise normal and cached window construction without global hotkeys or capture."""
import json
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QSettings

from linguaglass import app, maintenance, startup
from linguaglass.devices import Device, Inventory
from linguaglass.health_ui import HealthDialog
from test_maintenance import drive_modal, fake_checks


GPU = Device("dml", 1, "adapter-a", "Test GPU", True)
CUDA = Device("cuda", 0, "adapter-b", "Test GPU", True)
CARDS = Inventory((GPU,), (CUDA,))
PASS = {"passed": True, "checks": [dict(name="CPU", status="ok", message="通过")]}


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(startup, "_machine", lambda: "test-machine")
    monkeypatch.setattr(startup, "_driver_session", lambda: "first-boot")
    monkeypatch.setattr(maintenance, "_ready", Mock())
    return QSettings(str(tmp_path / "prefs.ini"), QSettings.IniFormat)


def launch(profile):
    return app._launch_window(settings=profile, unattended=True)


def test_daily_open_never_enters_preflight_probe_or_background_tuning(profile, monkeypatch):
    full = Mock(return_value=(PASS, CARDS))
    monkeypatch.setattr(maintenance, "show_health", full)
    monkeypatch.setattr(app.DeviceProbe, "start", lambda self: pytest.fail("unexpected probe"))
    first, reused = launch(profile)
    try:
        assert not reused and not first._tune_delay.isActive()
        first.pages.setCurrentIndex(2)
        assert first._tune_delay.isActive() and first._auto_tune
        assert first.inventory == CARDS
    finally:
        first.close()
    second, reused = launch(profile)
    try:
        assert reused and not second._auto_tune and second.inventory == CARDS
        assert second._inventory_ready and not second._needs_rebind
        full.assert_called_once()
        maintenance._ready.assert_called_once()
        assert "本次已跳过" in second.health_summary.text()
        second.pages.setCurrentIndex(2)
        assert not second._tune_delay.isActive()
        second.pipeline.start = Mock()
        second.running = True
        second._start_session()
        second.pipeline.start.assert_called_once()
        assert not second._tune_delay.isActive()
        second.calibration.start = Mock()
        second.tune_button.click()
        second.calibration.start.assert_called_once()
        assert second.calibration.start.call_args.args[3] is True
    finally:
        second.close()


def test_cached_launch_only_retests_after_user_edit_and_keeps_latest_constraints(profile, monkeypatch):
    startup.StartupCache().save(CARDS, warned=False)
    monkeypatch.setattr(app.DeviceProbe, "start", lambda self: pytest.fail("unexpected probe"))
    w, reused = launch(profile)
    try:
        assert reused and not w._auto_tune
        w.calibration.start = Mock()
        w.pages.setCurrentIndex(2)
        assert not w._tune_delay.isActive()
        w.thread_combo.setCurrentIndex(w.thread_combo.findData(2))
        w.thread_combo.setCurrentIndex(w.thread_combo.findData(1))
        translate = w.device_combos["translate"]
        translate.setCurrentIndex(translate.findData("cpu"))
        assert w._tune_delay.isActive()
        w.calibration.start.assert_not_called()
        w._tune_delay.timeout.emit()
        w.calibration.start.assert_called_once()
        jobs, _, budget, force = w.calibration.start.call_args.args
        assert budget == 1 and force
        assert [(j.stage, j.device.kind) for j in jobs] == [
            ("ocr", "cpu"), ("ocr", "dml"), ("translate", "cpu")]
        w.pages.setCurrentIndex(0)
        w.pages.setCurrentIndex(2)
        assert not w._tune_delay.isActive()
    finally:
        w.close()


def test_cancelled_or_failed_first_check_does_not_authorize_launch(profile, monkeypatch):
    full = Mock(side_effect=[None, ({"passed": False}, CARDS), (PASS, Inventory())])
    monkeypatch.setattr(maintenance, "show_health", full)
    for _ in range(2):
        assert launch(profile) == (None, False)
        assert not startup.StartupCache().path.exists()
    first, reused = launch(profile)
    first.close()
    assert not reused and full.call_count == 3
    second, reused = launch(profile)
    try:
        assert reused and second.inventory == Inventory() and full.call_count == 3
    finally:
        second.close()


def test_machine_release_and_user_bound_without_machine_data_in_report(profile, tmp_path, monkeypatch):
    manifest = tmp_path / "transfer.json"
    manifest.write_text("first", "ascii")
    monkeypatch.setattr(startup, "release_root", lambda: tmp_path)
    cache = startup.StartupCache()
    cache.save(Inventory(CARDS.ocr, CARDS.translate, ("private-driver-path",)), warned=True)
    restored = startup.StartupCache()
    assert restored.read().ocr == CARDS.ocr and restored.warned
    assert "private-driver-path" not in cache.path.read_text("utf-8")
    monkeypatch.setattr(startup, "_machine", lambda: "different-machine")
    assert startup.StartupCache().read() is None
    monkeypatch.setattr(startup, "_machine", lambda: "test-machine")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "other-user"))
    assert startup.StartupCache().read() is None
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    manifest.write_text("different", "ascii")
    assert startup.StartupCache().read() is None
    manifest.write_text("first", "ascii")
    assert startup.StartupCache().read().translate == CARDS.translate


@pytest.mark.parametrize("defect", ["truncated", "bad-index", "bad-status", "invalid-json", "lost"])
def test_bad_record_is_not_a_pass(profile, defect):
    cache = startup.StartupCache()
    cache.save(CARDS, warned=False)
    doc = json.loads(cache.path.read_text("utf8"))
    if defect == "lost":
        cache.path.unlink()
    elif defect == "invalid-json":
        cache.path.write_bytes(b"invalid")
    else:
        if defect == "truncated":
            doc.pop("ocr")
        elif defect == "bad-index":
            doc["ocr"][0]["index"] = True
        else:
            doc["passed"] = False
        cache.path.write_text(json.dumps(doc), "utf8")
    assert startup.StartupCache().read() is None


@pytest.mark.parametrize("action", ["cpu", "start", "tune", "manual"])
def test_driver_session_change_rebinds_only_when_needed(profile, monkeypatch, action):
    startup.StartupCache().save(CARDS, warned=False)
    monkeypatch.setattr(startup, "_driver_session", lambda: "after-reboot")
    monkeypatch.setattr(maintenance, "show_health", Mock(side_effect=AssertionError("full recheck")))
    probe = Mock()
    monkeypatch.setattr(app.DeviceProbe, "start", lambda self: probe())
    w, reused = launch(profile)
    try:
        assert reused and w._needs_rebind
        w.pages.setCurrentIndex(2)
        assert not w._tune_delay.isActive()
        probe.assert_not_called()
        w.pipeline.start = Mock()
        w.calibration.start = Mock()
        if action == "cpu":
            w.mode_combo.setCurrentIndex(w.mode_combo.findData("cpu"))
            w.running = True
            w._start_session()
            probe.assert_not_called()
            w.pipeline.start.assert_called_once()
            return
        if action == "start":
            w.running = True
            w._start_session()
        elif action == "tune":
            w.tune_button.click()
        else:
            w.scan_button.click()
        probe.assert_called_once()
        w.calibration.start.assert_not_called()
        w.pipeline.start.assert_not_called()
        new = Inventory((Device("dml", 0, GPU.uid, GPU.name, True),), (CUDA,))
        w.probe.ready.emit(new)
        assert not w._needs_rebind and w.inventory == new
        if action == "start":
            assert w.pipeline.start.call_args.kwargs["device"].ocr.index == 0
        elif action == "tune":
            w.calibration.start.assert_called_once()
        else:
            w.calibration.start.assert_not_called()
        cache = startup.StartupCache()
        assert cache.read() == new and not cache.rebind
    finally:
        w.close()


@pytest.mark.parametrize("case", ["remapped", "unplugged", "timeout", "gpu-only"])
def test_one_click_after_reboot_resumes_or_reports_missing_gpu(profile, monkeypatch, case):
    startup.StartupCache().save(CARDS, warned=False)
    monkeypatch.setattr(startup, "_driver_session", lambda: "changed-map")
    monkeypatch.setattr(app, "exclude_from_capture", lambda *_: True)
    monkeypatch.setattr(app.MainWindow, "physical_rect", lambda w: w.current_screen().geometry().getRect())
    probe = Mock()
    monkeypatch.setattr(app.DeviceProbe, "start", lambda self: probe())
    if case == "gpu-only":
        profile.setValue("performance/mode", "gpu")
    w, reused = launch(profile)
    try:
        assert reused and w._needs_rebind
        w.pipeline.start = Mock()
        w.overlay.activate = lambda *_: True
        w.start_button.click()
        assert w.running and "确认" in w.notice.text()
        probe.assert_called_once()
        w.pipeline.start.assert_not_called()
        if case == "timeout":
            w.probe._timeout()
        elif case == "remapped":
            w.probe.ready.emit(Inventory((Device("dml", 3, GPU.uid, GPU.name, True),), (CUDA,)))
        else:
            w.probe.ready.emit(Inventory())
        if case == "gpu-only":
            assert not w.running and "仅 GPU" in w.notice.text()
            w.pipeline.start.assert_not_called()
        else:
            assert w.running and not w._needs_rebind
            w.pipeline.start.assert_called_once()
            devices = w.pipeline.start.call_args.kwargs["device"]
            if case == "remapped":
                assert devices.ocr.index == 3 and devices.translate == CUDA
            else:
                assert devices.ocr.kind == devices.translate.kind == "cpu"
    finally:
        w.close()


def test_failed_manual_check_revokes_pass_and_manual_retry_renews(profile, monkeypatch, drive_modal):
    startup.StartupCache().save(CARDS, warned=False)
    w, reused = launch(profile)
    assert reused
    calls, _ = fake_checks(monkeypatch, "error", "ok")

    def confirm(dialog):
        if isinstance(dialog, HealthDialog) and dialog.details.isVisible():
            if dialog.retry_button.isVisible():
                dialog.cancel_button.click()
            else:
                dialog.continue_button.click()

    drive_modal(confirm)
    try:
        w.health_button.click()
        assert startup.StartupCache().read() is None
        w.probe.ready.emit(CARDS)
        assert startup.StartupCache().read() is None
        w.health_button.click()
        assert calls == [False, False]
        assert startup.StartupCache().read() == Inventory() == w.inventory
    finally:
        w.close()
