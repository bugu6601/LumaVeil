"""Adaptive detection tests use synthetic costs and no wall-clock sleeps."""
import pytest

from linguaglass.cadence import DetectionCadence


def sample(timer, capture=4, ocr=18, translation=12, count=6):
    for _ in range(count):
        timer.record_capture(capture)
        timer.record_ocr(ocr)
        timer.record_translation(translation)


@pytest.mark.parametrize("interval", (10, 16, 20, 25, 33, 40, 50, 80, 100, 125, 250, 500, 1000))
def test_manual_interval_survives_device_load_and_idle(interval):
    timer = DetectionCadence(interval)
    sample(timer, capture=140, ocr=1000, translation=3000)
    timer.record_change(True, 1.)
    timer.record_change(False, 10.)
    assert timer.interval_ms == interval
    assert timer.capture_period == min(125, interval) / 1000


@pytest.mark.parametrize("value", (-1, 1, 9, 42.3))
def test_invalid_intervals(value):
    with pytest.raises(ValueError):
        DetectionCadence(value)


def test_cold_starts_spikes_and_invalid_measurements_do_not_throttle_fast_device():
    timer = DetectionCadence(0)
    sample(timer, 200, 22000, 3500, count=1)
    assert timer.interval_ms == 125
    sample(timer)
    assert timer.interval_ms == 25
    for spike in (8000, 0, -1, float("nan"), float("inf")):
        sample(timer, spike, spike, spike, count=1)
        assert timer.interval_ms == 25
        assert timer.capture_period == .025


def test_sustained_load_lowers_rate_and_then_recovers():
    timer = DetectionCadence(0)
    sample(timer)
    sample(timer, ocr=320)
    assert 320 <= timer.interval_ms <= 500
    assert timer.capture_period == .125
    sample(timer, ocr=2200)
    assert timer.interval_ms == 1200
    sample(timer)
    assert timer.interval_ms == 25


def test_expensive_capture_limits_both_rates():
    timer = DetectionCadence(0)
    sample(timer, capture=85)
    assert timer.interval_ms >= 170
    assert .17 <= timer.capture_period <= .25


def test_expensive_translation_stops_limiting_cached_text():
    timer = DetectionCadence(0)
    sample(timer, translation=420)
    assert 420 <= timer.interval_ms < 640
    for _ in range(4):
        timer.record_ocr(20)
    assert timer.interval_ms == 25


def test_idle_slows_capture_and_new_frame_restores_rate():
    timer = DetectionCadence(0)
    sample(timer)
    timer.record_change(True, 101.)
    timer.record_change(False, 101.7)
    assert timer.capture_period == .025
    timer.record_change(False, 102.1)
    assert timer.capture_period == .125
    timer.record_change(True, 102.2)
    assert timer.capture_period == .025
    assert timer.interval_ms == 25


def test_small_timing_variations_do_not_toggle_rates():
    timer = DetectionCadence(0)
    sample(timer, ocr=80)
    assert timer.interval_ms == 100
    for ocr in (81, 78, 82, 79):
        sample(timer, ocr=ocr)
        assert timer.interval_ms == 100


def test_fast_refresh_changes_target_without_discarding_measurements():
    timer = DetectionCadence(refresh_hz=30)
    sample(timer, capture=1, ocr=3, translation=2)
    assert timer.interval_ms == 33
    timer.set_refresh_hz(60)
    assert timer.interval_ms == 16
    timer.set_refresh_hz(144)
    assert timer.interval_ms == 10
    timer.set_refresh_hz(30)
    assert timer.interval_ms == 33
    manual = DetectionCadence(10)
    manual.set_refresh_hz(30)
    assert manual.interval_ms == 10
