"""Windows build gate shared by the preflight, CPU probe and overlay."""
import ctypes

MIN_BUILD = 19041


class _Version(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("major", ctypes.c_uint32),
                ("minor", ctypes.c_uint32), ("build", ctypes.c_uint32),
                ("platform", ctypes.c_uint32), ("service_pack", ctypes.c_wchar * 128)]


def _native_build():
    version = _Version()
    version.size = ctypes.sizeof(version)
    query = ctypes.WinDLL("ntdll").RtlGetVersion
    query.argtypes = [ctypes.POINTER(_Version)]
    query.restype = ctypes.c_long
    if query(ctypes.byref(version)) == 0 and version.major >= 10:
        return version.build
    return 0


def windows_build(version):
    """Recheck a possible compatibility-mode rejection with the launcher's API.

    The kernel DLL version alone can differ from the installed OS build.
    Never use it to relax the minimum, and still check the actual feature.
    """
    reported = version.build
    if reported < MIN_BUILD:
        platform = getattr(version, "platform_version", ())
        if platform and len(platform) >= 3 and platform[2] >= MIN_BUILD:
            try:
                return _native_build() or reported
            except (OSError, AttributeError):
                pass
    return reported
