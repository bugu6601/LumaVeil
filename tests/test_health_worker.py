"""Check startup report semantics without touching a real profile, display or GPU."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from linguaglass import health_worker as health


@pytest.fixture
def report(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for key in ("LOCALAPPDATA", "TEMP", "TMP"):
        monkeypatch.setenv(key, str(tmp_path))
    for probe in ("_system", "_displays", "_exclusion", "_cpu", "_ocr", "_translation"):
        monkeypatch.setattr(health, probe, lambda: ("ok", "通过"))
    monkeypatch.setattr(health, "_memory_state", lambda: (1024**3, False))
    return tmp_path / "报告" / "result.json"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_atomic_progress_and_cleanup_leave_existing_log_unchanged(report, monkeypatch):
    log = Path("LinguaGlass/app.log")
    log.parent.mkdir()
    log.write_bytes(b"existing log")
    seen = []
    replace = Path.replace

    def watch(source, destination):
        assert source.parent == report.parent and destination == report
        if report.exists():
            assert read(report) == seen[-1]
        seen.append(read(source))
        return replace(source, destination)

    monkeypatch.setattr(Path, "replace", watch)
    assert health.run_check(str(report)) == 0
    doc = read(report)
    assert doc["passed"] and seen[-1] == doc
    assert len(doc["checks"]) == 10
    assert all(row["status"] == "ok" for row in doc["checks"])
    assert [len(d["checks"]) for d in seen] == list(range(11))
    for stage, check in zip(seen[:-1], doc["checks"], strict=True):
        assert check["name"] in stage["stage"] and not stage["passed"]
    assert log.read_bytes() == b"existing log"
    assert {p.resolve() for p in Path.cwd().rglob("*") if p.is_file()} == {log.resolve(), report}


def test_low_memory_warning_allows_success_without_arbitrary_minimum(report, monkeypatch):
    monkeypatch.setattr(health, "_memory_state", lambda: (16 * 1024**2, True))
    assert health.run_check(str(report)) == 0
    warnings = [r for r in read(report)["checks"] if r["status"] == "warning"]
    assert [r["name"] for r in warnings] == ["可用内存"]
    assert "关闭" in warnings[0]["message"]
    monkeypatch.setattr(health, "_memory_state", lambda: (16 * 1024**2, False))
    assert health._memory()[0] == "ok"


def test_loss_of_temp_and_log_access_reports_both_and_continues(report, monkeypatch):
    monkeypatch.setenv("TEMP", str(Path.cwd() / "private-hostname"))
    Path("LinguaGlass/app.log").mkdir(parents=True)
    assert health.run_check(str(report)) == 1
    doc = read(report)
    assert not doc["passed"] and "private-hostname" not in str(doc)
    assert [r["name"] for r in doc["checks"] if r["status"] == "error"] == ["临时目录", "日志目录"]
    assert doc["checks"][-1]["status"] == "ok"
    assert list(report.parent.iterdir()) == [report]


def test_exception_text_is_never_published_and_failed_probe_does_not_hide_others(report, monkeypatch):
    def broken():
        raise RuntimeError(r"private-hostname C:\Users\private-user\inputs")

    monkeypatch.setattr(health, "_ocr", broken)
    assert health.run_check(str(report)) == 1
    doc = read(report)
    assert not doc["passed"] and "private" not in str(doc)
    assert doc["checks"][-2]["status"] == "error"
    assert "解压" in doc["checks"][-2]["message"]
    assert doc["checks"][-1]["status"] == "ok"


def test_aborted_worker_leaves_complete_last_stage(report, monkeypatch):
    def abort():
        raise SystemExit(7)

    monkeypatch.setattr(health, "_translation", abort)
    with pytest.raises(SystemExit):
        health.run_check(str(report))
    previous = read(report)
    assert not previous["passed"] and "英译中" in previous["stage"]
    assert previous["checks"][-1]["name"] == "CPU 文字识别"


def test_display_accepts_negative_origin_and_checks_scaling_per_screen(monkeypatch):
    from linguaglass import native
    geometry = SimpleNamespace(getRect=lambda: (-1920, 0, 1280, 720))
    screen = SimpleNamespace(name=lambda: "private-panel", geometry=lambda: geometry,
                             devicePixelRatio=lambda: 1.5)
    layout = []
    monkeypatch.setattr(health, "_desktop", lambda: SimpleNamespace(screens=lambda: layout))
    assert health._displays()[0] == "error"
    layout.append(screen)
    monkeypatch.setattr(native, "monitor_rect", lambda _: (-1920, 0, 1920, 1080))
    status, message = health._displays()
    assert status == "ok" and "1920×1080" in message and "private-panel" not in message
    layout.append(SimpleNamespace(name=lambda: "other", geometry=lambda: geometry,
                                  devicePixelRatio=lambda: 2.0))
    assert health._displays()[0] == "warning"
    layout.remove(screen)
    assert health._displays()[0] == "error"


@pytest.mark.parametrize("affinity", [True, False])
def test_capture_exclusion_uses_only_a_hidden_owned_window(monkeypatch, qt_application, affinity):
    from linguaglass import native
    calls = []

    def exclude(window):
        calls.append((window.isWindow(), window.isVisible(), window.width(), window.height()))
        return affinity

    monkeypatch.setattr(health, "_desktop", lambda: qt_application)
    monkeypatch.setattr(native, "exclude_from_capture", exclude)
    assert health._exclusion()[0] == ("ok" if affinity else "error")
    assert calls == [(True, False, 1, 1)]


def test_cpu_only_ocr_and_translation_verify_actual_sample_contents(monkeypatch):
    from linguaglass import ocr, translation, workload
    texts = list(workload._TEXTS)
    translated = ["找到钥匙。", "开门继续。"]

    class Reader:
        def __init__(self, *, device, source):
            assert device == "cpu" and source == "en"
            self.device = device

        def __call__(self, frame):
            assert (frame == workload._subtitles("en")).all()
            return [SimpleNamespace(text=text) for text in texts]

    class Translator:
        backend = "CPU"

        def __init__(self, *, device, source, target, cache_size):
            assert (device, source, target, cache_size) == ("cpu", "en", "zh", 0)
            self.device = device

        def translate(self, batch):
            assert batch == list(workload._TEXTS)
            return translated

    monkeypatch.setattr(ocr, "OCRService", Reader)
    monkeypatch.setattr(translation, "LocalTranslator", Translator)
    assert health._ocr()[0] == health._translation()[0] == "ok"
    texts[1] = "unrelated text"
    assert health._ocr()[0] == "error"
    Translator.backend = "CPU · ONNX 兼容模式"
    assert health._translation()[0] == "warning"
    translated[1] = translated[0]
    assert health._translation()[0] == "error"


def test_unsupported_sse41_defers_to_actual_cpu_model_trial(monkeypatch):
    from linguaglass import cpu_runtime

    def unsupported():
        raise RuntimeError("SSE4.1")

    monkeypatch.setattr(cpu_runtime, "ensure_ct2_compatible", unsupported)
    assert health._cpu()[0] == "warning"
