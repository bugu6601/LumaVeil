"""Windows release gates. Simulated builds do not stand in for testing a PC."""
import ctypes
from ctypes import wintypes
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from linguaglass import health_worker, native


@pytest.mark.parametrize("build,expected", [
    (18363, "error"), (19040, "error"),
    (19041, "ok"), (19045, "ok"), (22000, "ok"),
    (22631, "ok"), (26100, "ok"), (26200, "ok"),
])
def test_windows_x64_startup_and_capture_agree(monkeypatch, build, expected):
    system = SimpleNamespace(platform="win32", getwindowsversion=lambda: SimpleNamespace(
        build=build, major=10))
    monkeypatch.setattr(health_worker, "sys", system)
    monkeypatch.setattr(native, "sys", system)
    monkeypatch.setattr(health_worker.sysconfig, "get_platform", lambda: "win-amd64")
    kernel = Mock()
    kernel.GetCurrentProcess.return_value = 1

    def architecture(handle, process, host):
        ctypes.cast(host, ctypes.POINTER(ctypes.c_ushort)).contents.value = 0x8664
        return True

    kernel.IsWow64Process2.side_effect = architecture
    monkeypatch.setattr(ctypes, "WinDLL", lambda _: kernel, raising=False)
    api = Mock()

    def get_affinity(window, value):
        ctypes.cast(value, ctypes.POINTER(wintypes.DWORD)).contents.value = 0x11
        return True

    api.GetWindowDisplayAffinity.side_effect = get_affinity
    monkeypatch.setattr(native, "_user32", lambda: api)
    status, message = health_worker._system()
    assert status == expected and str(build) in message
    assert native.exclude_from_capture(SimpleNamespace(winId=lambda: 2)) is (expected == "ok")
    if expected == "ok":
        api.SetWindowDisplayAffinity.assert_called_once_with(2, 0x11)
    else:
        api.SetWindowDisplayAffinity.assert_not_called()


@pytest.mark.parametrize("platform", ["win32", "win-arm64"])
def test_wrong_binary_is_not_advertised_as_native_x64(monkeypatch, platform):
    monkeypatch.setattr(health_worker, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(health_worker.sysconfig, "get_platform", lambda: platform)
    assert health_worker._system()[0] == "error"



@pytest.mark.parametrize("native_build,expected", [(22631,22631), (19041,19041),
                                                    (18363,18363), (0,9200)])
def test_compatibility_mode_rechecked_with_native_api(monkeypatch, native_build, expected):
    from linguaglass import windows_version as windows
    monkeypatch.setattr(windows, "_native_build", lambda: native_build)
    version = SimpleNamespace(build=9200, platform_version=(10,0,22631))
    assert windows.windows_build(version) == expected


def test_different_kernel_dll_does_not_replace_supported_release(monkeypatch):
    from linguaglass import windows_version as windows
    def missing():
        raise OSError("not available")
    monkeypatch.setattr(windows, "_native_build", missing)
    for reported, kernel in [(26200,26100), (9200,22631), (18363,18363)]:
        version = SimpleNamespace(build=reported, platform_version=(10,0,kernel))
        assert windows.windows_build(version) == reported
