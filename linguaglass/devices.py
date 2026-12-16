"""Runtime device inventory. Never persist a DXGI or CUDA list position as identity."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re


def adapter_luid(value) -> int | None:
    """Compare Windows LUID bits across signed DXGI strings and CUDA bytes."""
    if type(value) not in (int, str):
        return None
    try:
        number = int(value, 16) if str(value).lower().startswith("0x") else int(value)
    except ValueError:
        return None
    if not -(1 << 63) <= number < (1 << 64) or number == 0:
        return None
    return number & ((1 << 64) - 1)


@dataclass(frozen=True)
class Device:
    kind: str
    index: int | None = None
    uid: str = ""
    name: str = ""
    discrete: bool | None = None

    @property
    def key(self):
        return f"{self.kind}:{self.uid}" if self.uid else self.kind

    @property
    def class_label(self):
        if self.kind == "cpu":
            return "处理器"
        return {True: "独立显卡", False: "集成显卡", None: "类型未知"}[self.discrete]

    @property
    def short_label(self):
        if self.kind == "cpu":
            return "CPU"
        # Branding is trimmed only for presentation, never for identification.
        model = re.sub(r"\((?:R|TM)\)|[®™]", "", self.name, flags=re.I)
        model = model.removeprefix("NVIDIA GeForce ").removesuffix(" Graphics")
        kind = {True: "独显", False: "集显", None: "类型未知"}[self.discrete]
        return f"{kind} · {model or 'GPU'}"

    @property
    def display_name(self):
        if self.kind == "cpu":
            return "CPU"
        return f"{self.class_label} · {self.name or 'GPU'}"

    @property
    def label(self):
        if self.kind == "cpu":
            return "CPU · 处理器"
        return f"{self.display_name} · {'CUDA' if self.kind == 'cuda' else 'DirectML'}"

    def kwargs(self):
        options = {"device": self.kind}
        if self.index is not None:
            options["device_index"] = self.index
        return options


CPU = Device("cpu")


@dataclass(frozen=True)
class Devices:
    ocr: Device = CPU
    translate: Device = CPU

    def for_stage(self, stage):
        return self.ocr if stage == "ocr" else self.translate


@dataclass(frozen=True)
class Inventory:
    ocr: tuple[Device, ...] = ()
    translate: tuple[Device, ...] = ()
    warnings: tuple[str, ...] = ()

    def choices(self, stage):
        return self.ocr if stage == "ocr" else self.translate

    def preferred(self, stage):
        if stage == "ocr":
            return self.ocr[0] if self.ocr else CPU
        # Short sentences can decode more slowly on integrated GPUs.
        return next((d for d in self.translate if d.kind == "cuda" or d.discrete), CPU)

    def resolve(self, stage, key):
        if key == "auto":
            return self.preferred(stage)
        return next((d for d in self.choices(stage) if d.key == key), CPU)


def _choices(rows, kind):
    names = Counter(row["name"] for row in rows)
    identities = Counter(row["uid"] for row in rows)
    seen = set()
    choices = []
    for row in rows:
        name, uid, index = row["name"], row["uid"], row["index"]
        if not uid or not name or not isinstance(index, int) or index < 0 or index in seen:
            continue
        seen.add(index)
        if names[name] > 1:
            name += f"  (#{index})"
        # No reliable way to restore the same physical slot if two drivers
        # return identical hardware identifiers. Offer a session-only choice.
        if identities[uid] > 1:
            uid = f"session-{index}"
        choices.append(Device(kind, index, uid, name, row.get("discrete")))
    return tuple(choices)


def inventory_from(data):
    """Match APIs by the current Windows adapter LUID, never by ordinal."""
    def rows(kind):
        for row in data.get(kind, ()):
            flag = row.get("discrete")
            yield dict(row, luid=adapter_luid(row.get("luid")),
                       discrete=flag if isinstance(flag, bool) else None)

    dml, cuda = list(rows("dml")), list(rows("cuda"))
    # Prefer the Windows adapter classification for both APIs. CUDA can
    # supply missing classifications, including on CUDA-only systems.
    classes = {d["luid"]: d["discrete"] for d in (*cuda, *dml)
               if d["luid"] is not None and d["discrete"] is not None}
    for row in (*dml, *cuda):
        row["discrete"] = classes.get(row["luid"], row["discrete"])
    dml.sort(key=lambda d: (not d["discrete"], d["rank"], d["index"]))
    ranks = {row["luid"]: n for n, row in enumerate(dml) if row.get("luid") is not None}
    cuda.sort(key=lambda d: (ranks.get(d["luid"], len(dml)), d["index"]))
    # Keep DML's physical identity even if a CUDA driver is added or removed.
    by_luid = {d["luid"] for d in cuda if d.get("luid") is not None}
    ocr = _choices(dml, "dml")
    translate = _choices(cuda, "cuda")
    if data.get("dml_translation"):
        translate += _choices([d for d in dml if d.get("luid") not in by_luid], "dml")
    return Inventory(ocr, translate, tuple(data.get("warnings", ())))


def discover():
    """Treat each optional driver independently. CPU is always present."""
    from .ocr import enumerate_dml
    from .cuda_runtime import enumerate_cuda
    from .translation import default_model_dir

    data = {"warnings": []}
    for kind, probe in (("dml", enumerate_dml), ("cuda", enumerate_cuda)):
        try:
            data[kind] = probe()
        except Exception as exc:
            data[kind] = []
            data["warnings"].append(f"{kind.upper()} · {exc}")
    folder = default_model_dir().parent / "directml"
    data["dml_translation"] = all((folder / name).is_file() for name in ("encoder.onnx", "decoder.onnx"))
    return data


def write_inventory(path):
    Path(path).write_text(json.dumps(discover(), ensure_ascii=False), encoding="utf-8")
