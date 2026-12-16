"""Benchmark the installed inference engines on generated subtitles, without capture."""
from __future__ import annotations

import gc
import json
from pathlib import Path
import re
from statistics import median
from time import perf_counter

from .devices import CPU, discover, inventory_from
from .diagnostics import subtitle_font


_PHRASES = (
    "Open the door to continue.",
    "The northern gate is locked.",
    "Find the key near the old tower.",
    "Your journey begins here.",
)


def _frames():
    import numpy as np
    from PIL import Image, ImageDraw

    font = subtitle_font()
    for phrase in _PHRASES:
        image = Image.new("RGB", (960, 250), (12, 22, 34))
        ImageDraw.Draw(image).text((40, 90), phrase, font=font, fill="white")
        yield np.asarray(image)[:, :, ::-1].copy()


def _benchmark(device, stage):
    record = {"passed": False, "samples": []}
    try:
        from .pipeline import OCRService, Pipeline
        if stage == "ocr":
            inputs = tuple(_frames())
        else:
            # Identical unique inputs keep translation independent of recognition errors.
            inputs = _PHRASES

        start = perf_counter()
        engine = (OCRService(**device.kwargs()) if stage == "ocr"
                  else Pipeline._make_translator(device))
        loaded = perf_counter()
        record["load_ms"] = round((loaded - start) * 1000, 2)
        record["backend"] = getattr(engine, "backend", engine.device)
        times = []
        for source, value in zip(_PHRASES, inputs, strict=True):
            before = perf_counter()
            result = engine(value) if stage == "ocr" else engine.translate([value])
            elapsed = (perf_counter() - before) * 1000
            times.append(elapsed)
            text = " ".join(line.text for line in result) if stage == "ocr" else result[0]
            record["samples"].append({"input": source, "output": text, "ms": round(elapsed, 2)})
            record["device"] = engine.device
            record["device_index"] = getattr(engine, "device_index", None)
            if engine.device != device.kind:
                raise RuntimeError(f"Requested {device.kind}, actually using {engine.device}")
            if device.index is not None and record["device_index"] != device.index:
                raise RuntimeError(f"Requested adapter {device.index}, got {record['device_index']}")
            if stage == "ocr":
                if re.findall("[a-z]", source.lower()) != re.findall("[a-z]", text.lower()):
                    raise RuntimeError(f"Unexpected OCR result for {source!r}: {text!r}")
            elif len(re.findall(r"[\u3400-\u9fff]", text)) < 2:
                raise RuntimeError(f"Expected Chinese for {source!r}: {text!r}")

        if stage == "translation":
            if len({s["output"] for s in record["samples"]}) != len(inputs):
                raise RuntimeError("Different test phrases returned duplicate translations")
            record["cache_hits"] = getattr(engine, "cache_hits", None)
            if record["cache_hits"] or getattr(engine, "translated_lines", len(inputs)) != len(inputs):
                raise RuntimeError("Translation samples were not all newly decoded")
        record.update(cold_ms=round((loaded - start) * 1000 + times[0], 2),
                      warm_median_ms=round(median(times[1:]), 2), passed=True)
    except Exception as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
    return record


def check_devices(output) -> int:
    """Test CPU plus each selectable adapter for each stage, without automatic fallback."""
    data = discover()
    inventory = inventory_from(data)
    # Hardware IDs are used for routing only. Keep diagnostics safe to share.
    identifiers = {str(row[field]) for kind in ("cuda", "dml") for row in data.get(kind, ())
                   for field in ("uid", "luid") if row.get(field)}

    def redact(message):
        for identifier in identifiers:
            message = message.replace(identifier, "[redacted]")
        return message

    report = {"frame_size": [960, 250], "warm_samples": len(_PHRASES) - 1, "devices": {},
              "warnings": [redact(message) for message in inventory.warnings], "passed": True}
    for stage, adapters in (("ocr", inventory.ocr), ("translation", inventory.translate)):
        for device in (CPU, *adapters):
            # A CUDA ordinal and a DirectML ordinal can identify different cards.
            key = device.kind if device.index is None else f"{device.kind}:{device.index}"
            entry = report["devices"].setdefault(key, {
                "kind": device.kind, "index": device.index, "name": device.name or "CPU",
                "label": device.label,
            })
            result = _benchmark(device, stage)
            if not result["passed"]:
                result["error"] = redact(result["error"])
                report["passed"] = False
            entry[stage] = result
            # RapidOCR sessions are referenced by cyclic config objects. Free them
            # before the next benchmark, especially on integrated GPUs.
            gc.collect()
    path = Path(output).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report["passed"] else 1
