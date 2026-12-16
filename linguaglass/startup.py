"""Local successful-launch state. No preferences, reports or desktop data in the bundle."""
from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile

from .devices import Device, Inventory
from .preflight import release_root


def _digest(value):
    return sha256(repr(value).encode("utf-8", "surrogatepass")).hexdigest()


def _machine():
    # The record belongs to a local user and one Windows installation. Only a
    # digest is stored, never the computer name, registry path or MachineGuid.
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
                guid = winreg.QueryValueEx(key, "MachineGuid")[0]
                if guid:
                    return _digest(("Yimu.local", guid))
        except OSError:
            pass
    return _digest(("Yimu.local", os.environ.get("COMPUTERNAME"), os.environ.get("PROCESSOR_IDENTIFIER")))


def _driver_session():
    """Do not trust cached device ordinals after a reboot or display-driver change.

    These registry metadata reads do not load any GPU libraries. When the
    binding expires the UI keeps the last list until a GPU is actually needed.
    """
    if sys.platform != "win32":
        return ""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\VIDEO") as key:
            topology = winreg.QueryInfoKey(key)
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management\PrefetchParameters") as key:
            boot = winreg.QueryValueEx(key, "BootId")[0]
    except OSError:
        return ""
    return _digest((boot, topology, os.getenv("CUDA_VISIBLE_DEVICES"), os.getenv("CUDA_DEVICE_ORDER")))


def _path():
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    root = release_root()
    try:
        # A changed distribution gets its own first run. The manifest itself
        # is small, unlike the many models and DLLs a full inspection reads.
        release = (sha256((root / "transfer.json").read_bytes()).hexdigest() if root
                   else _digest(("source", Path(__file__).resolve().parent)))
    except OSError:
        return None
    return Path(local) / "Yimu" / "health" / f"startup-v1-{release[:20]}.json"


def _devices(records, kinds):
    if not isinstance(records, list) or len(records) > 128:
        raise ValueError
    result = []
    for row in records:
        device = Device(**row)
        if (device.kind not in kinds or type(device.index) is not int or device.index < 0
                or not isinstance(device.uid, str) or not device.uid
                or not isinstance(device.name, str) or not device.name
                or (device.discrete is not None and type(device.discrete) is not bool)):
            raise ValueError
        result.append(device)
    if len({d.key for d in result}) != len(result):
        raise ValueError
    return tuple(result)


class StartupCache:
    def __init__(self):
        self.path = _path()
        self.rebind = False
        self.warned = False
        self.valid = False

    def read(self):
        if self.path is None:
            return None
        try:
            if self.path.stat().st_size > 256 * 1024:
                return None
            data = json.loads(self.path.read_text("utf-8"))
            if (not isinstance(data, dict) or data.get("passed") is not True
                    or data.get("machine") != _machine() or type(data.get("warned")) is not bool
                    or type(data.get("driver_warning")) is not bool or not isinstance(data.get("session"), str)):
                return None
            ocr = _devices(data["ocr"], ("dml",))
            translate = _devices(data["translate"], ("cuda", "dml"))
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            return None
        self.rebind = (not data["session"] or data["session"] != _driver_session()
                       or any(d.uid.startswith("session-") for d in (*ocr, *translate)))
        self.warned = data["warned"]
        self.valid = True
        warnings = ("上次检测时部分显卡驱动不可用，可点击「重新检测」。",) if data["driver_warning"] else ()
        return Inventory(ocr, translate, warnings)

    def save(self, inventory, *, warned):
        """Call only after success or to refresh a previously accepted inventory."""
        self.warned = warned
        self.valid = True
        if self.path is None:
            return
        data = dict(passed=True, machine=_machine(), session=_driver_session(), warned=warned,
                    ocr=[asdict(d) for d in inventory.ocr], translate=[asdict(d) for d in inventory.translate],
                    driver_warning=bool(inventory.warnings))
        pending = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.path.parent, mode="w", encoding="utf8",
                                             delete=False) as stream:
                pending = Path(stream.name)
                json.dump(data, stream)
            pending.replace(self.path)
        except OSError:
            # A read-only profile should only cost another check on next launch.
            if pending is not None:
                try:
                    pending.unlink(missing_ok=True)
                except OSError:
                    pass

    def invalidate(self):
        self.valid = False
        if self.path is not None:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass
