"""Discover NVIDIA cards by CUDA ordinal and load private cuBLAS only on demand."""
from __future__ import annotations

import ctypes
from functools import lru_cache
import os
from pathlib import Path
import sys
import sysconfig
from uuid import UUID


_CUBLAS_DLLS = ("cublasLt64_12.dll", "cublas64_12.dll")
_CU_DEVICE_ATTRIBUTE_INTEGRATED = 18


def nvidia_disabled() -> bool:
    """Respect an explicit all-off process mask, including on the DirectML path."""
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    return visible is not None and visible.strip() in ("", "-1")


def cublas_directory() -> Path:
    root = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(sysconfig.get_path("platlib"))
    return root / "nvidia" / "cublas" / "bin"


@lru_cache(maxsize=1)
def load_cublas():
    """Keep the handles alive for CTranslate2's later LoadLibrary calls."""
    directory = cublas_directory()
    handles = []
    for name in _CUBLAS_DLLS:
        path = directory / name
        if not path.is_file():
            raise RuntimeError(f"缺少 GPU 翻译组件 {name}，请检查程序的 nvidia/cublas/bin 目录。")
        try:
            handles.append(ctypes.WinDLL(str(path)))
        except OSError as exc:
            raise RuntimeError(f"无法加载 GPU 翻译组件 {name}，请检查 NVIDIA 运行库。") from exc
    return tuple(handles)


def _driver():
    # Use the display driver's system DLL, never a bundled or working-directory copy.
    library = "nvcuda.dll"
    return ctypes.WinDLL(library, winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32


def _discrete_gpu(driver, device) -> bool | None:
    """Read the driver attribute even when DXGI cannot enumerate this GPU."""
    integrated = ctypes.c_int(-1)
    try:
        status = driver.cuDeviceGetAttribute(
            ctypes.byref(integrated), _CU_DEVICE_ATTRIBUTE_INTEGRATED, device)
    except (AttributeError, OSError):
        return None
    if status == 0 and integrated.value in (0, 1):
        return not integrated.value
    return None


def _identity(driver, index: int) -> dict | None:
    """Use a persistent UUID for preferences and the current Windows LUID for DXGI."""
    device = ctypes.c_int()
    if driver.cuDeviceGet(ctypes.byref(device), index) != 0:
        return None
    name_buf = ctypes.create_string_buffer(256)
    if driver.cuDeviceGetName(name_buf, len(name_buf), device) != 0:
        return None
    name = name_buf.value.decode("ascii", errors="replace").strip()
    uuid_buf = ctypes.create_string_buffer(16)
    get_uuid = getattr(driver, "cuDeviceGetUuid_v2", None) or driver.cuDeviceGetUuid
    if get_uuid(uuid_buf, device) == 0 and any(uuid_buf.raw):
        uid = f"GPU-{UUID(bytes=uuid_buf.raw)}"
    else:
        # Do not use the CUDA ordinal for persistence. It may change after a reboot.
        pci = ctypes.create_string_buffer(32)
        if driver.cuDeviceGetPCIBusId(pci, len(pci), device) != 0 or not pci.value:
            return None
        uid = f"pci-{pci.value.decode('ascii')}-{name}"
    luid = None
    get_luid = getattr(driver, "cuDeviceGetLuid", None)
    if get_luid:
        buf, mask = ctypes.create_string_buffer(8), ctypes.c_uint()
        if get_luid(buf, ctypes.byref(mask), device) == 0:
            luid = int.from_bytes(buf.raw, "little") or None
    return {"index": index, "name": name, "uid": uid, "luid": luid,
            "discrete": _discrete_gpu(driver, device)}


def enumerate_cuda() -> list[dict]:
    """List usable Windows CUDA translators, leaving the CPU path independent."""
    if sys.platform != "win32" or nvidia_disabled():
        return []
    from .cpu_runtime import ensure_ct2_compatible
    try:
        ensure_ct2_compatible()
    except RuntimeError:
        return []
    directory = cublas_directory()
    if not all((directory / lib).is_file() for lib in _CUBLAS_DLLS):
        return []
    try:
        driver = _driver()
        if driver.cuInit(0) != 0:
            return []
        import ctranslate2
        count = ctranslate2.get_cuda_device_count()
    except (ImportError, AttributeError, OSError, RuntimeError, ValueError):
        return []
    cards = []
    for index in range(count):
        try:
            card = _identity(driver, index)
            if card and {"float16", "float32"}.intersection(
                    ctranslate2.get_supported_compute_types("cuda", device_index=index)):
                cards.append(card)
        except (AttributeError, OSError, RuntimeError, ValueError):
            # A failed adapter must not hide other, working CUDA cards.
            continue
    return cards
