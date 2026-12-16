"""Isolated startup checks. Import Qt and model runtimes only after recording progress."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import sysconfig
import tempfile
import time

from .windows_version import MIN_BUILD, windows_build


def _system():
    if sys.platform != "win32" or sysconfig.get_platform() != "win-amd64":
        return "error", "当前进程不适用此 Windows x64 版本。请在 Windows x64 电脑上运行完整程序包。"
    build = windows_build(sys.getwindowsversion())
    if build < MIN_BUILD:
        return "error", f"Windows 构建号 {build} 不支持完整排除采集。请升级至 Windows 10 2004 或更高版本。"

    import ctypes as ct
    kernel = ct.WinDLL("kernel32")
    process, host = ct.c_ushort(), ct.c_ushort()
    kernel.GetCurrentProcess.restype = ct.c_void_p
    handle = ct.c_void_p(kernel.GetCurrentProcess())
    if not kernel.IsWow64Process2(handle, ct.byref(process), ct.byref(host)):
        return "warning", f"Windows 构建号 {build}，x64 进程。无法确认系统架构，请参考后面的模型实测。"
    if host.value != 0x8664:  # IMAGE_FILE_MACHINE_AMD64
        return "warning", f"Windows 构建号 {build}，正在模拟运行 x64 程序。请核对模型实测，建议使用 x64 电脑。"
    return "ok", f"Windows x64，构建号 {build}，满足系统要求。"


def _memory_state():
    import ctypes as ct

    class MemoryStatus(ct.Structure):
        _fields_ = [("length", ct.c_uint32), ("load", ct.c_uint32),
                    ("total", ct.c_uint64), ("available", ct.c_uint64),
                    ("remaining", ct.c_uint64 * 5)]

    kernel = ct.WinDLL("kernel32")
    status = MemoryStatus(ct.sizeof(MemoryStatus))
    if not kernel.GlobalMemoryStatusEx(ct.byref(status)):
        raise OSError
    # Ask Windows for memory pressure instead of guessing a minimum RAM size.
    kernel.CreateMemoryResourceNotification.restype = ct.c_void_p
    handle = ct.c_void_p(kernel.CreateMemoryResourceNotification(0))  # LowMemoryResourceNotification
    if not handle:
        return status.available, None
    try:
        low = ct.c_int()
        ok = kernel.QueryMemoryResourceNotification(handle, ct.byref(low))
        return status.available, bool(low.value) if ok else None
    finally:
        kernel.CloseHandle(handle)


def _memory():
    available, low = _memory_state()
    message = f"当前可用物理内存 {available / 2**20:,.0f} MiB。"
    if low or not available:
        return "warning", message + "系统内存紧张，建议关闭占用内存较多的程序。"
    if low is None:
        return "warning", message + "无法读取系统内存告警，若加载缓慢请释放内存。"
    return "ok", message


def _temp_dir():
    # Don't let tempfile silently choose the working directory when TEMP is broken.
    return Path(os.getenv("TEMP") or os.getenv("TMP") or tempfile.gettempdir())


def _disk():
    root = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
    program = shutil.disk_usage(root).free
    temp = shutil.disk_usage(_temp_dir()).free
    message = f"程序所在盘可用 {program / 2**30:.2f} GiB，临时目录所在盘可用 {temp / 2**30:.2f} GiB。"
    if not program or not temp:
        return "warning", message + "请释放磁盘空间后再试。"
    return "ok", message


def _probe_write(folder):
    with tempfile.NamedTemporaryFile(dir=folder, prefix="yimu-check-") as probe:
        probe.write(b"ok")
        probe.seek(0)
        if probe.read() != b"ok":
            raise OSError


def _temporary():
    _probe_write(_temp_dir())
    return "ok", "当前用户的临时目录可读写，测试文件已清理。"


def _logs():
    folder = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "LinguaGlass"
    folder.mkdir(parents=True, exist_ok=True)
    _probe_write(folder)
    # Check an existing log's permissions without creating or writing app.log.
    try:
        fd = os.open(folder / "app.log", os.O_WRONLY | os.O_APPEND)
    except FileNotFoundError:
        pass
    else:
        os.close(fd)
    return "ok", "日志目录可写，测试文件已清理。"


def _desktop():
    if sys.platform != "win32":
        raise OSError
    from PySide6.QtWidgets import QApplication
    from .native import enable_dpi_awareness

    app = QApplication.instance()
    if app is None:
        enable_dpi_awareness()
        app = QApplication([])
    if app.platformName() != "windows":
        raise OSError
    return app


def _displays():
    from .screen_map import display_status
    app = _desktop()
    result = display_status(app.screens())
    # A wake-up or display mode switch can race Qt's first screen list.
    if result[0] == "error" and hasattr(app, "processEvents"):
        for delay in (.15, .35, .65):
            time.sleep(delay)
            app.processEvents()
            result = display_status(app.screens())
            if result[0] != "error":
                break
    return result


def _exclusion():
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QWidget
    from .native import exclude_from_capture

    app = _desktop()  # Keep the application alive until the native window is gone.
    window = QWidget(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus)
    try:
        window.setAttribute(Qt.WA_TranslucentBackground)
        window.resize(1, 1)
        # winId() creates a native handle. Never show the widget or read any pixels.
        if not exclude_from_capture(window):
            return "error", "Windows 无法排除悬浮窗采集。请在本机桌面重试，检查系统更新和显示驱动。"
        return "ok", "Windows 已确认隐藏测试窗口的排除采集标记，未读取屏幕内容。"
    finally:
        window.destroy()


def _cpu():
    from .cpu_runtime import available_threads, ensure_ct2_compatible
    count = available_threads()
    try:
        ensure_ct2_compatible()
    except RuntimeError:
        return "warning", "未检测到 SSE4.1，多语言模型受限。请查看下方英译中 CPU 兼容模式的实测结果。"
    return "ok", f"当前进程可用 {count} 个逻辑处理器，已通过翻译引擎指令集检查。"


def _ocr():
    from .ocr import OCRService
    from .workload import _TEXTS, _subtitles
    engine = OCRService(device="cpu", source="en")
    lines = engine(_subtitles("en"))
    if engine.device != "cpu" or [line.text for line in lines] != list(_TEXTS):
        return "error", "CPU 未正确识别内置的两行英文。请重新解压完整程序包并复测。"
    return "ok", "CPU 已正确识别内置样本的两行英文。"


def _translation():
    from .translation import LocalTranslator
    from .workload import _TEXTS
    engine = LocalTranslator(device="cpu", source="en", target="zh", cache_size=0)
    result = engine.translate(list(_TEXTS))
    if (engine.device != "cpu" or len(result) != 2 or "钥匙" not in result[0] or "门" not in result[1]):
        return "error", "CPU 英译中的输出与内置样本不符。请检查离线模型并重新解压完整程序包。"
    if "ONNX" in engine.backend:
        return "warning", "英译中已通过 ONNX CPU 兼容模式验证。默认翻译引擎不可用，请单独确认多语言支持。"
    return "ok", "CPU 已在本地将两行英文译为中文，译文关键词正确。"


def _publish(path, stage, checks, passed=False):
    # The parent may inspect this file while a native library loads or crashes.
    stream = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
    pending = Path(stream.name)
    try:
        with stream:
            json.dump({"passed": passed, "stage": stage, "checks": checks}, stream, ensure_ascii=False)
        for retry in range(6):
            try:
                pending.replace(path)
                break
            except PermissionError:
                if retry == 5:
                    raise
                time.sleep(.02)  # Brief Windows sharing conflict with the polling reader.
    finally:
        pending.unlink(missing_ok=True)


def run_check(output: str) -> int:
    path = Path(output).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    checks = []
    steps = (
        ("系统与架构", _system, "error", "无法确认 Windows x64 运行环境，请检查系统版本和处理器架构。"),
        ("可用内存", _memory, "warning", "无法读取系统内存信息，请在任务管理器中检查可用内存。"),
        ("磁盘空间", _disk, "warning", "无法查询剩余空间，请检查程序盘和临时目录所在盘。"),
        ("临时目录", _temporary, "error", "用户临时目录不可写，请检查临时目录权限和磁盘空间。"),
        ("日志目录", _logs, "error", "无法写入日志目录或 app.log，请检查用户目录权限和文件占用。"),
        ("显示器与物理坐标", _displays, "error", "无法读取桌面显示信息，请重新连接显示器并检查显示驱动。"),
        ("悬浮窗排除采集", _exclusion, "error", "无法验证悬浮窗排除采集，请在本机 Windows 桌面重试。"),
        ("CPU 兼容性", _cpu, "warning", "无法确认处理器指令集，请参考后面的模型实测。"),
        ("CPU 文字识别", _ocr, "error", "无法运行 CPU 识别模型，请检查运行库并重新解压完整程序包。"),
        ("CPU 英译中", _translation, "error", "无法运行 CPU 英译中，请检查翻译模型、运行库和可用内存。"),
    )
    for name, probe, status, message in steps:
        _publish(path, f"正在检测{name}…", checks)
        try:
            status, message = probe()
        except MemoryError:
            message = "内存分配失败，请关闭占用内存较多的程序后重试。"
        except Exception:
            # Raw exceptions can include usernames, machine names and absolute paths.
            pass
        checks.append({"name": name, "status": status, "message": message})
    passed = all(item["status"] != "error" for item in checks)
    _publish(path, "自检完成", checks, passed)
    return 0 if passed else 1
