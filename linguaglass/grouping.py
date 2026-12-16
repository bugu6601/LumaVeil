"""CPU work sharing. Limits apply to translation threads, not processor affinity."""
from dataclasses import asdict, dataclass
import json

from . import cpu_runtime


@dataclass(frozen=True)
class GroupPlan:
    mode: str = "auto"
    groups: tuple[int, ...] = ()

    def __post_init__(self):
        if self.mode not in ("auto", "single", "manual"):
            raise ValueError("无效的分组模式。")
        if type(self.groups) is not tuple or any(type(n) is not int or n < 1 for n in self.groups):
            raise ValueError("每组至少分配 1 个 CPU 翻译线程。")
        if self.mode == "manual":
            if not 2 <= len(self.groups) <= 4 or sum(self.groups) > 64:
                raise ValueError("手动模式可选 2 至 4 组，合计最多 64 个线程。")
        elif self.groups:
            raise ValueError("自动和单组模式使用总线程设置。")

    @property
    def total(self):
        return sum(self.groups)

    @property
    def workers(self):
        return None if self.mode == "auto" else len(self.groups) or 1

    def check(self):
        if self.total > cpu_runtime.available_threads():
            raise ValueError("各组总线程数超过当前可用的逻辑处理器数量。")
        return self

    def save(self, settings):
        self.check()
        settings.setValue("performance/groups", json.dumps(asdict(self)))

    @classmethod
    def parse(cls, obj):
        if not isinstance(obj, dict) or not isinstance(obj.get("groups"), (list, tuple)):
            raise ValueError("分组设置无效。")
        return cls(obj.get("mode"), tuple(obj["groups"])).check()

    @classmethod
    def load(cls, settings):
        raw = settings.value("performance/groups", "", type=str)
        if not raw:
            return cls(), ""
        try:
            return cls.parse(json.loads(raw)), ""
        except (ValueError, TypeError, RecursionError):
            return cls(), "上次分组不适用于当前可用线程，已切回自动。"


DEFAULT_GROUPS = GroupPlan()

