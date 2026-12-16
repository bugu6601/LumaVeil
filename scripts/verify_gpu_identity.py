r"""Check real inference against this process's Windows GPU engine counters.

Run with .venv\Scripts\python.exe -X utf8 scripts\verify_gpu_identity.py.
Only the synthetic two-line subtitle is used. Nothing is captured or saved.
"""
from __future__ import annotations

from collections import Counter
import gc
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from linguaglass.devices import adapter_luid, discover, inventory_from
from linguaglass.dml_translation import DmlTranslator
from linguaglass.ocr import OCRService
from linguaglass.translation import LocalTranslator
from linguaglass.workload import _TEXTS, _check_device, _subtitles


def _counters():
    # Restrict the WMI query at the source and check the PID again when parsing.
    command = (
        "Get-CimInstance -ClassName Win32_PerfRawData_GPUPerformanceCounters_GPUEngine "
        f"-Filter \"Name LIKE 'pid_{os.getpid()}_luid_%'\" -ErrorAction Stop | "
        "Select-Object Name,RunningTime | ConvertTo-Json -Compress"
    )
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", command],
                            creationflags=subprocess.CREATE_NO_WINDOW, check=True,
                            capture_output=True, timeout=20)
    raw = json.loads(result.stdout or "[]")
    rows = raw if isinstance(raw, list) else [raw]
    return {r["Name"]: int(r["RunningTime"]) for r in rows}


def _active_adapters(before, after, pid):
    pattern = re.compile(
        rf"pid_{pid}_luid_(0x[0-9a-f]+)_(0x[0-9a-f]+)_phys_\d+_eng_\d+_engtype_"
        r"(?:3D|Graphics|CUDA|Compute\w*)", re.I)
    delta = Counter()
    for name, value in after.items():
        match = pattern.fullmatch(name)
        if match and value > before.get(name, 0):
            high, low = (int(part, 16) for part in match.groups())
            delta[(high << 32) | low] += value - before.get(name, 0)
    return delta


def _verify(stage, device, expected):
    if not expected:
        raise RuntimeError("驱动未提供 LUID，无法核对实际显卡")
    if stage == "ocr":
        engine = OCRService(**device.kwargs())
        frame = _subtitles("en")
    elif device.kind == "dml":
        engine = DmlTranslator(device_index=device.index, cache_size=0)
    else:
        engine = LocalTranslator(**device.kwargs(), cache_size=0)

    def run():
        if stage == "ocr":
            if [line.text for line in engine(frame)] != list(_TEXTS):
                raise RuntimeError("合成字幕识别结果不匹配")
        else:
            batch = engine.translate(list(_TEXTS))
            if len(batch) != len(_TEXTS) or not all(re.search(r"[\u3400-\u9fff]", s) for s in batch):
                raise RuntimeError("合成字幕未完整译为中文")
            if engine.cache_hits:
                raise RuntimeError("翻译命中缓存")
        _check_device(engine, device)

    run()  # Exclude driver initialization and model loading from both samples.
    before = _counters()
    for _ in range(3):
        run()
    active = _active_adapters(before, _counters(), os.getpid())
    if not active:
        raise RuntimeError("未检测到本进程的 GPU 计算活动，无法确认")
    if set(active) != {expected}:
        raise RuntimeError("实际活动的 GPU 与选定设备不一致或有多块显卡活动")
    return active[expected]


def main():
    if sys.platform != "win32":
        raise SystemExit("仅适用于 Windows GPU 引擎计数器")
    data = discover()
    inventory = inventory_from(data)
    expected = {(kind, row["index"]): adapter_luid(row["luid"])
                for kind in ("dml", "cuda") for row in data.get(kind, ())}
    # Also exercise DirectML translation on NVIDIA, normally hidden by CUDA.
    translators = list(inventory.translate)
    if data.get("dml_translation"):
        translators.extend(d for d in inventory.ocr if d not in translators)
    records = []
    for stage, devices in (("ocr", inventory.ocr), ("translate", translators)):
        for device in devices:
            result = dict(stage=stage, backend_index=device.index, label=device.label)
            try:
                ticks = _verify(stage, device, expected[device.kind, device.index])
                result.update(passed=True, running_time_delta=ticks)
            except Exception as exc:
                result.update(passed=False, error=str(exc) if type(exc) is RuntimeError else type(exc).__name__)
            records.append(result)
            gc.collect()
    passed = bool(records) and all(r["passed"] for r in records)
    print(json.dumps({"passed": passed, "checks": records}, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
