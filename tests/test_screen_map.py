"""Exercise shared screen selection using synthetic panels and no desktop pixels."""
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QRectF

from linguaglass import displays, health_worker, native
from linguaglass.maintenance import _confirm_desktop
from linguaglass.screen_map import display_status, match_screen
from linguaglass.types import CaptureRegion
from test_displays import Screen


@pytest.fixture
def monitors(monkeypatch):
    rows = []
    monkeypatch.setattr(native, "monitor_list", lambda: rows)
    monkeypatch.setattr(native, "primary_rect", lambda: None)
    monkeypatch.setattr(displays, "monitor_rotation", lambda name: 0)
    return rows


def read_panel(monkeypatch, panel, screens):
    class Selected(displays.DisplayMixin):
        def current_screen(self):
            return panel
    monkeypatch.setattr(displays, "QApplication", SimpleNamespace(
        platformName=lambda: "windows", screens=lambda: screens))
    return Selected()._read_display()


@pytest.mark.parametrize("origin", [(-1920, -32), (1920, 32), (0, -1080), (0, 1080)])
@pytest.mark.parametrize("alias", ["", "AMD Panel", "display7", r"\\.\DISPLAY7\Monitor0"])
def test_same_resolution_panels_use_origin_not_order(monitors, monkeypatch, origin, alias):
    left = (*origin, 1920, 1080)
    primary = (0, 0, 1920, 1080)
    monitors.extend([(r"\\.\DISPLAY2", primary), (r"\\.\DISPLAY7", left)])
    other = Screen(alias, (*origin, 1280, 720), left, 1.5)
    panels = [other, Screen("main", primary, primary, 1)]
    for _ in range(2):
        status, detail = display_status(panels)
        assert status == "ok" and "1920×1080" in detail and "150.0%" in detail
        assert "AMD" not in detail and "DISPLAY" not in detail
        view = read_panel(monkeypatch, other, panels)
        assert view.physical == left
        assert view.capture(QRectF(0, 0, 1280, 720)) == CaptureRegion(*left)
        small = view.capture(QRectF(1100, 600, 180, 120))
        assert small.left + small.width == origin[0] + 1920
        assert small.top + small.height == origin[1] + 1080
        box = view.logical_box(small)
        assert (box.x, box.y, box.right, box.bottom) == (1100, 600, 1280, 720)
        monitors.reverse()


@pytest.mark.parametrize("dims,logical,dpr", [
    ((2560, 1600), (1707, 1067), 1.48),
    ((1920, 1080), (1536, 864), 1.33),
    ((1080, 1920), (617, 1097), 1.5),
    ((3840, 2160), (1920, 1080), 1.0),
    ((3440, 1440), (2293, 960), 1.55),
])
def test_measured_scaling_for_both_axes_and_crop_roundtrip(monitors, monkeypatch, dims, logical, dpr):
    bounds = (0, 0, *dims)
    monitors.append(("panel", bounds))
    panel = Screen("panel", (0, 0, *logical), bounds, dpr)
    status, detail = display_status([panel])
    assert status == "ok" and "实际宽高" in detail
    view = read_panel(monkeypatch, panel, [panel])
    assert view.scale == (dims[0] / logical[0], dims[1] / logical[1])
    whole = view.capture(QRectF(0, 0, *logical))
    assert whole == CaptureRegion(*bounds)
    bottom = view.capture(QRectF(0, logical[1] - 90, logical[0], 90))
    assert bottom.top + bottom.height == dims[1]
    assert view.logical_box(bottom).bottom == pytest.approx(logical[1])


def test_metrics_only_used_for_one_panel(monitors, monkeypatch):
    geom = (0, 0, 1920, 1080)
    panel = Screen("", geom, geom, 1)
    monkeypatch.setattr(native, "primary_rect", lambda: geom)
    assert match_screen(panel, [panel]).physical == geom
    second = Screen("other", (1920, 0, 1920, 1080), None, 1)
    assert match_screen(panel, [panel, second]).physical is None


def test_conflicting_position_and_rotation_are_not_guessed(monitors):
    geom = (0, 0, 1920, 1080)
    panel = Screen("private", geom, None, 1)
    monitors.append(("A", (0, 0, 1080, 1920)))
    status, detail = display_status([panel])
    assert status == "error" and "方向" in detail and "private" not in detail
    monitors.append(("B", geom))
    assert match_screen(panel, [panel]).physical is None
    monitors[:] = [("private", (1920, 0, 1920, 1080)), ("B", geom)]
    assert match_screen(panel, [panel]).physical is None


def test_stale_desktop_retries_when_panel_connects(monitors, monkeypatch):
    geom = (0, 0, 1920, 1080)
    monitors.append(("A", geom))
    panels = []
    app = SimpleNamespace(screens=lambda: panels,
                          processEvents=lambda: panels.append(Screen("fallback", geom, None, 1)))
    monkeypatch.setattr(health_worker, "_desktop", lambda: app)
    monkeypatch.setattr(health_worker.time, "sleep", lambda _: None)
    assert health_worker._displays()[0] == "ok" and len(panels) == 1


@pytest.mark.parametrize("other_status", ["error", "ok"])
def test_recheck_recovers_only_a_verified_desktop(monitors, other_status):
    geom = (0, 0, 1920, 1080)
    monitors.append(("A", geom))
    report = {"passed": False, "checks": [
        {"name": "显示器与物理坐标", "status": "error", "message": "old"},
        {"name": "CPU", "status": other_status, "message": "keep"}]}
    _confirm_desktop(report, [Screen("fallback", geom, None, 1)])
    assert report["passed"] == (other_status == "ok")
    assert report["checks"][0]["status"] == "ok" and "复检通过" in report["checks"][0]["message"]
    assert report["checks"][1]["message"] == "keep"
    _confirm_desktop(report, [])
    assert not report["passed"] and report["checks"][0]["status"] == "error"
