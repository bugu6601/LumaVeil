"""Offline checks shared by startup, Settings and the no-UI transfer verifier."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from time import monotonic, sleep

from .devices import Inventory, inventory_from
from .packs import active_files
from .transfer import check_files, TransferError


def release_root():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return None


def _entry(name, status, message):
    return dict(name=name, status=status, message=message)


def _summary(checks):
    return {"passed": bool(checks) and all(c["status"] in ("ok", "warning") for c in checks),
            "checks": checks}


def _stamp(root, manifest):
    digest = sha256((root / "transfer.json").read_bytes())
    for name in sorted(manifest):
        st = (root / name).stat()
        digest.update(name.encode("utf8"))
        digest.update(f"{st.st_size} {st.st_mtime_ns} {st.st_ino}\n".encode("ascii"))
    return digest.hexdigest()


def check_release(root, progress, cache=None):
    """New or changed install = SHA-256. Manual checks never use the cache."""
    if root is None:
        return _entry("运行方式", "ok", "源码启动，模型由实际识别和翻译检查验证。")
    manifest = active_files(root)
    stamp = None
    if cache:
        try:
            stamp = _stamp(root, manifest)
            if cache.read_text("ascii").strip() == stamp:
                check_files(root, full=False, progress=progress)
                return _entry("程序文件", "ok", f"{len(manifest)} 个文件与上次校验的大小和文件记录一致。")
        except (OSError, UnicodeError):
            pass
    check_files(root, full=True, progress=progress)
    if cache and stamp:
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(stamp, encoding="ascii")
        except OSError:
            pass
    return _entry("程序文件", "ok", f"{len(manifest)} 个程序、模型和运行库文件通过 SHA-256 校验。")


def _read(path):
    try:
        data = json.loads(path.read_text("utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def _child(flag, path):
    args = [sys.executable]
    if not getattr(sys, "frozen", False):
        args.extend(("-B", "-X", "utf8", str(Path(__file__).resolve().parents[1] / "main.py")))
    args.extend((flag, str(path)))
    return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _checked_items(data):
    rows = data.get("checks")
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("status") in ("ok", "warning", "error")
            and isinstance(r.get("name"), str) and isinstance(r.get("message"), str)]


def _runtime_report(data, exitcode):
    rows = _checked_items(data)
    if exitcode == 0 and rows and data.get("passed") is True and len(rows) == len(data["checks"]):
        return rows
    if exitcode == 1 and any(row["status"] == "error" for row in rows):
        return rows
    stage = data.get("stage") or "正在加载运行库"
    if exitcode is None:
        cause = "检查超时，请关闭高负载程序并重试。"
    else:
        code = exitcode & 0xffffffff
        cause = {
            0xc000001d: "处理器指令不兼容，请检查当前电脑的 CPU 是否支持此版本。",
            0xc0000135: "缺少运行库，请重新解压，检查 Microsoft Visual C++ x64 运行库。",
            0xc000007b: "运行库架构不匹配，请在 Windows x64 上使用完整的搬运包。",
            0xc0000017: "内存不足，请关闭占用内存较多的程序后重试。",
        }.get(code, "检查意外中断。请重新完整解压并检查系统运行库。")
        cause += f"（0x{code:08X}）"
    rows.append(_entry("本地运行环境", "error", f"{stage}  {cause}"))
    return rows


def _graphics(data, failed=False):
    # Never include persistent identifiers, registry paths or driver traces in the report.
    try:
        if failed or not isinstance(data.get("dml"), list) or not isinstance(data.get("cuda"), list):
            raise ValueError
        inventory = inventory_from(data)
        devices = list(dict.fromkeys(d.display_name for d in inventory.ocr + inventory.translate))
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return Inventory(), _entry("显卡检测", "warning",
            "显卡驱动检测异常或超时。可选择「仅 CPU」，更新显卡驱动后重新检测。")
    if not devices:
        return inventory, _entry("显卡检测", "warning",
            "未检测到可用的显卡加速。可选择「仅 CPU」，需要显卡加速时请检查驱动。")
    msg = "、".join(devices) + "。实际加速能力由设置中的测速确认。"
    if inventory.warnings:
        msg += "部分驱动未能加载，可使用其他设备或 CPU。"
    return inventory, _entry("显卡检测", "warning" if inventory.warnings else "ok", msg)


def _probes(folder, progress, cancelled):
    cpu_file, gpu_file = folder / "cpu.json", folder / "gpu.json"
    cpu = gpu = None
    try:
        try:
            cpu = _child("--health-worker", cpu_file)
        except OSError:
            return [_entry("运行库", "error", "无法启动本地检查进程。请检查运行权限，重新解压完整文件。")], Inventory()
        start = monotonic()
        try:
            gpu = _child("--probe-devices", gpu_file)
        except OSError:
            pass
        previous = ""
        while True:
            if cancelled():
                raise InterruptedError
            elapsed = monotonic() - start
            cpu_done = cpu.poll() is not None
            if gpu and gpu.poll() is None and elapsed >= 25:
                gpu.kill()
                gpu.wait()
            if cpu_done and (not gpu or gpu.poll() is not None):
                break
            if elapsed >= 120:
                break
            status = _read(cpu_file)
            label = ("正在检测显卡和驱动…" if cpu_done else status.get("stage") or "正在加载本地运行库…")
            if label != previous:
                progress(label, 96 if cpu_done else 32 + min(62, 6 * len(_checked_items(status))))
                previous = label
            sleep(.08)
        checks = _runtime_report(_read(cpu_file), cpu.poll())
        inventory, row = _graphics(_read(gpu_file), not gpu or gpu.poll() != 0)
        return [*checks, row], inventory
    finally:
        for process in (cpu, gpu):
            if process and process.poll() is None:
                process.kill()
                process.wait()


def inspect_machine(progress=lambda *_: None, cancelled=lambda: False, *, fast=False):
    checks = []
    inventory = Inventory()
    try:
        root = release_root()
        def changed(value):
            if cancelled():
                raise InterruptedError
            progress("正在核对程序、离线模型和运行库…", value * 30 // 100)
        cache = None
        if fast and root and os.environ.get("LOCALAPPDATA"):
            cache = Path(os.environ["LOCALAPPDATA"]) / "Yimu" / "health" / "verified.txt"
        checks.append(check_release(root, changed, cache))
        progress("正在加载本地检查程序…", 31)
        if cancelled():
            raise InterruptedError
        with tempfile.TemporaryDirectory(prefix="yimu-check-", ignore_cleanup_errors=True) as td:
            result, inventory = _probes(Path(td), progress, cancelled)
            checks.extend(result)
    except InterruptedError:
        raise
    except TransferError as exc:
        checks.append(_entry("程序文件", "error", str(exc)))
    except OSError:
        checks.append(_entry("文件读写", "error", "无法读取程序目录或创建临时文件。请检查磁盘空间和临时目录权限。"))
    except Exception as exc:
        checks.append(_entry("设备自检", "error", f"自检未完成（{type(exc).__name__}）。请重新解压后重试。"))
    return _summary(checks), inventory


def command(output):
    report, _ = inspect_machine()
    file = Path(output).resolve()
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf8")
    return 0 if report["passed"] else 1

