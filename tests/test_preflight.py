"""Only synthetic worker responses and miniature distributions under tmp_path."""
import json
import os
from unittest.mock import Mock

import pytest

from linguaglass import preflight, transfer
from linguaglass.devices import Inventory


OK = dict(name="临时目录", status="ok", message="可读写。")
WARN = dict(name="内存", status="warning", message="建议释放内存。")
ERROR = dict(name="CPU 英译中", status="error", message="缺少模型。")


@pytest.mark.parametrize("exitcode,reason", [
    (0xC000001D - 2**32, "处理器指令"),
    (0xC0000135, "运行库"),
    (0xC000007B, "架构"),
    (0xC0000017, "内存"),
    (97, "意外中断"),
    (None, "超时"),
])
def test_worker_abort_retains_progress_and_decodes_failure(exitcode, reason):
    data = dict(stage="正在检测 CPU 英译中…", passed=False, checks=[OK, WARN])
    rows = preflight._runtime_report(data, exitcode)
    assert rows[:-1] == [OK, WARN] and rows[-1]["status"] == "error"
    assert reason in rows[-1]["message"] and data["stage"] in rows[-1]["message"]
    if exitcode is not None:
        assert f"0x{exitcode & 0xffffffff:08X}" in rows[-1]["message"]
    assert not preflight._summary(rows)["passed"]
    assert data["checks"] == [OK, WARN]


def test_complete_reports_preserve_warnings_and_real_errors_without_duplicate_failure():
    rows = preflight._runtime_report(dict(passed=True, checks=[OK, WARN]), 0)
    assert rows == [OK, WARN] and preflight._summary(rows)["passed"]
    rows = preflight._runtime_report(dict(passed=False, checks=[OK, ERROR]), 1)
    assert rows == [OK, ERROR] and not preflight._summary(rows)["passed"]


@pytest.mark.parametrize("payload", [
    None, b"{", b"\xff", b"null", b"[]", b"{}", b'{"passed":true,"checks":[]}',
    b'{"passed":true,"checks":[false]}', b'{"passed":true,"checks":[{"status":"ok"}]}',
])
def test_missing_or_invalid_json_never_passes_even_on_normal_exit(tmp_path, payload):
    path = tmp_path / "cpu.json"
    if payload is not None:
        path.write_bytes(payload)
    rows = preflight._runtime_report(preflight._read(path), 0)
    assert rows[-1]["status"] == "error" and not preflight._summary(rows)["passed"]


def test_inconsistent_success_or_incomplete_results_are_rejected():
    for code, data in [
        (0, dict(passed=True, checks=[OK, {"status": "unknown"}])),
        (0, dict(passed=False, checks=[OK])),
        (0, dict(passed=True, checks=[ERROR])),
        (1, dict(passed=True, checks=[OK])),
    ]:
        assert not preflight._summary(preflight._runtime_report(data, code))["passed"]


def test_simulated_stalled_children_are_reaped_without_waiting_for_real_time(tmp_path, monkeypatch):
    cpu, gpu = Mock(), Mock()
    for process in (cpu, gpu):
        process.poll.return_value = None
        process.kill.side_effect = lambda p=process: setattr(p.poll, "return_value", 1)

    def spawn(flag, path):
        if flag == "--health-worker":
            path.write_text(json.dumps({"stage": "正在检测 CPU…", "checks": [OK]}), encoding="utf-8")
            return cpu
        assert flag == "--probe-devices"
        return gpu

    monkeypatch.setattr(preflight, "_child", spawn)
    monkeypatch.setattr(preflight, "monotonic", iter((0, 26, 121)).__next__)
    monkeypatch.setattr(preflight, "sleep", lambda _: None)
    progress = []
    rows, inventory = preflight._probes(tmp_path, lambda text, _: progress.append(text), lambda: False)
    assert inventory == Inventory() and progress == ["正在检测 CPU…"]
    assert rows[0] == OK and rows[1]["status"] == "error" and "超时" in rows[1]["message"]
    assert rows[2]["status"] == "warning"
    for process in (cpu, gpu):
        process.kill.assert_called_once()
        process.wait.assert_called_once()


@pytest.mark.parametrize("data,failed", [
    ({"dml": [], "cuda": []}, False),
    ({"dml": [{}], "cuda": []}, False),
    ({"dml": [], "cuda": []}, True),
    ({}, False),
])
def test_absent_or_broken_gpu_is_nonblocking_and_offers_cpu(data, failed):
    inventory, row = preflight._graphics(data, failed)
    assert inventory == Inventory()
    assert row["status"] == "warning" and "CPU" in row["message"]
    assert preflight._summary([OK, row])["passed"]


@pytest.mark.parametrize("driver_warning", [False, True])
def test_hybrid_laptop_coalesces_nvidia_apis_and_never_publishes_identifiers(driver_warning):
    data = {
        "dml": [
            dict(name="AMD Radeon Graphics", index=0, uid="private-a", luid=9012345, discrete=False, rank=1),
            dict(name="NVIDIA GeForce RTX 4060", index=1, uid="private-b", luid=9043210, discrete=True, rank=0),
        ],
        "cuda": [dict(name="NVIDIA GeForce RTX 4060", index=0, uid="private-c", luid=9043210)],
        "dml_translation": True,
        "warnings": [r"private-host C:\Users\private-user\driver.dll"] if driver_warning else [],
    }
    inventory, row = preflight._graphics(data)
    assert [d.index for d in inventory.ocr] == [1, 0]
    assert [d.key for d in inventory.translate] == ["cuda:private-c", "dml:private-a"]
    assert row["status"] == ("warning" if driver_warning else "ok")
    assert "集成显卡" in row["message"] and "独立显卡" in row["message"]
    for model in ("AMD Radeon Graphics", "NVIDIA GeForce RTX 4060"):
        assert row["message"].count(model) == 1
    published = json.dumps(preflight._summary([row]), ensure_ascii=False)
    for token in ("private", "9012345", "9043210", "driver.dll", "Users"):
        assert token not in published


@pytest.fixture
def release(tmp_path):
    root = tmp_path / "搬运测试" / "程序"
    for name in ("译幕.exe", "_internal/transfer/启动译幕.exe",
                 "_internal/transfer/使用说明.txt", "_internal/models/model.bin",
                 *transfer.LEXICON_FILES.values(), *transfer.BUILTIN_FILES.values(), *transfer.LEXICON_NOTICES):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"original")
    transfer.write_manifest(root)
    return root, tmp_path / "cache" / "verified.txt"


def test_first_run_hashes_cache_hit_still_validates_and_manual_run_always_hashes(release, monkeypatch):
    root, cache = release
    checked = Mock(wraps=preflight.check_files)
    monkeypatch.setattr(preflight, "check_files", checked)
    for selected_cache, full in ((cache, True), (cache, False), (None, True)):
        progress = []
        result = preflight.check_release(root, progress.append, selected_cache)
        assert result["status"] == "ok" and checked.call_args.kwargs["full"] is full
        assert progress[0] == 0 and progress[-1] == 100
        assert cache.is_file() and len(cache.read_text("ascii")) == 64
    assert checked.call_count == 3


@pytest.mark.parametrize("change", ["same_size", "truncated", "missing", "manifest"])
def test_changed_or_missing_files_invalidate_cache_without_marking_a_failure_verified(release, change):
    root, cache = release
    preflight.check_release(root, None, cache)
    old = cache.read_bytes()
    model = root / "_internal/models/model.bin"
    if change == "same_size":
        before = model.stat()
        model.write_bytes(b"modified")
        os.utime(model, ns=(before.st_atime_ns, before.st_mtime_ns + 5_000_000_000))
    elif change == "truncated":
        model.write_bytes(b"short")
    elif change == "missing":
        model.unlink()
    else:
        manifest = root / "transfer.json"
        data = json.loads(manifest.read_text("utf-8"))
        data["files"]["_internal/models/model.bin"]["sha256"] = "0" * 64
        manifest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(transfer.TransferError) as exc:
        preflight.check_release(root, None, cache)
    assert exc.value.path == "_internal/models/model.bin" and cache.read_bytes() == old
    if change in ("same_size", "manifest"):
        assert "SHA-256" in str(exc.value)


def test_broken_cache_cannot_skip_first_full_hash(release):
    root, cache = release
    cache.parent.mkdir()
    cache.write_bytes(b"\xff")
    (root / "译幕.exe").write_bytes(b"modified")
    with pytest.raises(transfer.TransferError, match="SHA-256"):
        preflight.check_release(root, None, cache)
    assert cache.read_bytes() == b"\xff"
