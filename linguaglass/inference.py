"""A worker owns one model at a time and retries a failed GPU operation on CPU."""
from __future__ import annotations

import gc
import logging

from .devices import CPU

_LOAD_ONLY = object()


class ModelSlot:
    def __init__(self, name, factory, operation, session_key=None):
        self.name = name
        self.factory = factory
        self.operation = operation
        self.session_key = session_key
        self.device = None
        self.release()

    def release(self):
        release_sessions = (self.device is not None and self.device != CPU
                            and (self.name == "ocr" or self.device.kind == "dml"))
        engine = getattr(self, "engine", None)
        if engine is not None and hasattr(engine, "active_groups"):
            engine.close()
        del engine
        self.engine = None
        self.requested = None
        self.key = None
        self.device = None
        self.token = None
        self.fallback = ""
        # OmegaConf has reference cycles holding the two DirectML sessions.
        # Release VRAM when changing modes or pausing, never on a normal frame.
        if release_sessions:
            gc.collect()

    def needs_release(self, session):
        if self.requested is None:
            return False
        if session is None:
            return self.requested != CPU or hasattr(self.engine, "active_groups")
        return ((self.session_key is not None and self.key != self.session_key(session)) or
                self.requested != session.devices.for_stage(self.name) or
                (self.fallback != "" and self.token != session.token))

    def prepare(self, session):
        self.run(session, _LOAD_ONLY)

    def run(self, session, value):
        if self.needs_release(session):
            self.release()
        self.requested = session.devices.for_stage(self.name)
        if self.session_key is not None:
            self.key = self.session_key(session)
        self.token = session.token
        self.device = CPU if self.fallback else self.requested
        try:
            return self._run(value)
        except Exception as exc:
            if self.device == CPU:
                raise
            if getattr(session, "gpu_only", False):
                raise RuntimeError("仅 GPU 模式下显卡执行失败，未改用 CPU。请重新检测或切换分工。"
                                   + str(exc)) from exc
            self.fallback = str(exc) or type(exc).__name__
            if "UnicodeDecodeError" in self.fallback or isinstance(exc, UnicodeDecodeError):
                self.fallback = "显卡运行库返回了无法解码的错误。可重新检测设备，或改用其他显卡或 CPU。"
            logging.getLogger(__name__).warning("%s GPU failed, retrying on CPU: %s",
                                                self.name, self.fallback)
            self.engine = None
            self.device = CPU
        # Leave the exception handler before loading the CPU model, so the
        # traceback doesn't keep GPU allocations alive during the retry.
        if self.name == "ocr":
            gc.collect()
        return self._run(value)

    def _run(self, value):
        if self.engine is None:
            self.engine = (self.factory(self.device, self.key) if self.session_key is not None
                           else self.factory(self.device))
        # A worker can load and validate its model while the first frame is
        # being read. This never performs inference with fabricated input.
        result = None if value is _LOAD_ONLY else self.operation(self.engine, value)
        if getattr(self.engine, "device", "cpu") != self.device.kind:
            raise RuntimeError("推理引擎未启用所选设备")
        index = getattr(self.engine, "device_index", self.device.index)
        if self.device.index is not None and index != self.device.index:
            raise RuntimeError("加载的显卡与选择不符，请重新检测设备")
        return result

    def metrics(self):
        backend = self.device.label if self.device.name else getattr(self.engine, "backend", self.device.kind.upper())
        result = {f"{self.name}_device": self.device.kind, f"{self.name}_backend": backend,
                  f"{self.name}_index": self.device.index,
                  f"{self.name}_fallback": self.fallback}
        if self.name == "translate" and hasattr(self.engine, "active_groups"):
            result["active_groups"] = self.engine.active_groups
            result["used_groups"] = self.engine.last_used_groups
        return result
