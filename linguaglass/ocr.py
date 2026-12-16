"""RapidOCR's detection and recognition sessions, one pair per OCR worker."""
from __future__ import annotations

import ctypes as ct
from collections import Counter
import hashlib
import logging
from pathlib import Path
import sys

import numpy as np

from .cpu_runtime import available_threads, cpu_threads
from .cuda_runtime import nvidia_disabled
from .devices import adapter_luid
from .ocr_decode import (MAX_VISIBLE_LINES, OCR_SOURCES, decode_ocr_result,
                         screen_candidate, limit_rows, normalize_text, without_label_carets, separate_icons)
from .page_ocr import cpu_workers, read_blocks, read_page
from .types import Box, OCRLine
from .unit_columns import matches_unit


_DML = "DmlExecutionProvider"
_EXTRA_RECOGNIZERS = {"ko": "korean", "ru": "eslav", "uk": "eslav"}
_MAX_EXTRA_LINES = 18


def _recognizer_params(source):
    """Bind the supplemental recognizers to local files, including in the EXE."""
    if source not in OCR_SOURCES:
        raise ValueError("不支持的原文语言")
    extra = _EXTRA_RECOGNIZERS.get(source)
    if not extra:
        # PP-OCRv6 small shares a single dictionary for Latin, Han and kana.
        return {}
    from rapidocr import LangRec, ModelType, OCRVersion

    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    path = root / "models" / "ocr" / f"{extra}_PP-OCRv5_rec_mobile.onnx"
    if not path.is_file():
        raise RuntimeError(f"缺少离线文字识别模型 {path.name}，请检查程序文件。")
    return {
        "Rec.lang_type": LangRec(extra),
        "Rec.model_type": ModelType.MOBILE,
        "Rec.ocr_version": OCRVersion.PPOCRV5,
        "Rec.model_path": str(path),
    }


class _OpenAdapter(ct.Structure):
    _fields_ = [("luid", ct.c_uint64), ("handle", ct.c_uint)]


class _QueryAdapter(ct.Structure):
    _fields_ = [("handle", ct.c_uint), ("kind", ct.c_uint),
                ("data", ct.c_void_p), ("size", ct.c_uint)]


class _PnpKey(ct.Structure):
    _fields_ = [("index", ct.c_uint), ("kind", ct.c_uint),
                ("path", ct.c_void_p), ("length", ct.c_void_p)]


def _adapter_details(luid):
    """Read Windows adapter flags and a persistent PnP ID. LUID changes on reboot."""
    if not luid or sys.platform != "win32":
        return None, ""
    adapter = _OpenAdapter(luid)
    try:
        gdi = ct.WinDLL("gdi32.dll")
        close = gdi.D3DKMTCloseAdapter
        if gdi.D3DKMTOpenAdapterFromLuid(ct.byref(adapter)) != 0:
            return None, ""

        def query(kind, output):
            request = _QueryAdapter(adapter.handle, kind, ct.addressof(output), ct.sizeof(output))
            return gdi.D3DKMTQueryAdapterInfo(ct.byref(request)) == 0

        try:
            # d3dkmthk.h: KMTQAITYPE_ADAPTERTYPE and KMTQAITYPE_PHYSICALADAPTERPNPKEY.
            flags = ct.c_uint()
            bits = flags.value if query(15, flags) else None
            path = ct.create_unicode_buffer(512)
            size = ct.c_uint(len(path))
            key = _PnpKey(0, 1, ct.addressof(path), ct.addressof(size))
            hardware = path.value.casefold().split("\\enum\\")[-1] if query(41, key) else ""
            return bits, hardware
        finally:
            close(ct.byref(ct.c_uint(adapter.handle)))
    except (AttributeError, OSError):
        # Some older drivers publish a usable DirectML device without PnP info.
        return None, ""


def _discrete_gpu(flags, metadata) -> bool | None:
    """Prefer the kernel's explicit hybrid role, then runtime metadata."""
    # D3DKMT_ADAPTERTYPE has separate HybridDiscrete and HybridIntegrated
    # bits. Neither bit is required on a standalone graphics adapter.
    hybrid = (flags or 0) & 0x30
    if hybrid in (0x10, 0x20):
        return hybrid == 0x10
    value = str(metadata.get("Discrete", "")).strip().casefold()
    return {"1": True, "true": True, "0": False, "false": False}.get(value)


def _devices(ort):
    """Enumerate DirectML hardware, retaining DXGI indices for session creation."""
    choices = []
    seen = set()
    # DXGI still lists masked NVIDIA devices. Opening one through DirectML can
    # crash in native inference before a Python exception can be handled.
    skip_nvidia = nvidia_disabled()
    for ep in ort.get_ep_devices():
        if (ep.ep_name != _DML or ep.device.type != ort.OrtHardwareDeviceType.GPU
                or ep.device.vendor_id == 0x1414
                or (skip_nvidia and ep.device.vendor_id == 0x10DE)):
            continue
        info = ep.device.metadata
        try:
            index = int(ep.ep_options.get("device_id", info.get("DxgiAdapterNumber")))
        except (ValueError, TypeError):
            continue
        if index < 0 or index in seen:
            continue
        try:
            rank = int(info.get("DxgiHighPerformanceIndex", index))
        except (TypeError, ValueError):
            rank = index
        luid = adapter_luid(info.get("LUID"))
        flags, hardware = _adapter_details(luid)
        # D3DKMT_ADAPTERTYPE: RenderSupported=0x01, SoftwareDevice=0x04,
        # IndirectDisplayDevice=0x40, Paravirtualized=0x80. Mirrors may
        # appear under the physical GPU's exact name and vendor ID.
        if flags is not None and (not flags & 0x01 or flags & 0xC4):
            continue
        name = info.get("Description") or getattr(ep.device, "vendor", "") or "GPU"
        if any(term in name.casefold() for term in ("virtual display", "remote display", "mirror driver")):
            continue
        seen.add(index)
        # Do not store a registry path or a transient DXGI slot in preferences.
        identity = hardware or f"{ep.device.vendor_id}:{name.casefold()}"
        uid = hashlib.sha256(identity.encode()).hexdigest()[:24]
        choices.append(dict(index=index, name=name, vendor_id=ep.device.vendor_id,
                            discrete=_discrete_gpu(flags, info),
                            luid=luid, rank=rank, uid=uid))
    return sorted(choices, key=lambda row: (row["rank"], row["index"]))


def enumerate_dml() -> list[dict]:
    """No GPU or DirectML runtime is required to use the CPU pipeline."""
    if sys.platform != "win32":
        return []
    try:
        import onnxruntime as ort
        return _devices(ort) if _DML in ort.get_available_providers() else []
    except (ImportError, AttributeError, OSError, RuntimeError):
        return []


def _preferred_adapter(ort, device_index=None) -> tuple[int, str]:
    """Use the chosen card, or preserve automatic selection for legacy callers."""
    choices = _devices(ort)
    if device_index is not None:
        for row in choices:
            if row["index"] == device_index:
                return row["index"], row["name"]
        raise RuntimeError("所选显卡不可用，请重新检测设备")
    if not choices:
        raise RuntimeError("未检测到可用于文字识别的硬件显卡")
    best = min(choices, key=lambda row: (not row["discrete"], row["vendor_id"] != 0x10DE, row["rank"]))
    return best["index"], best["name"]


def _gpu_sessions(engine, device_index=None) -> tuple[str, int]:
    """Configure both RapidOCR stages with ORT's DirectML session requirements."""
    import onnxruntime as ort
    from omegaconf import flag_override

    if sys.platform != "win32" or _DML not in ort.get_available_providers():
        raise RuntimeError("当前识别引擎不支持 DirectML")
    index, name = _preferred_adapter(ort, device_index)
    options = ort.SessionOptions()
    options.enable_mem_pattern = False
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.intra_op_num_threads = min(2, cpu_threads())
    options.inter_op_num_threads = 1
    options.log_severity_level = 3
    providers = [(_DML, {"device_id": index}), "CPUExecutionProvider"]
    root = Path(engine.cfg.Global.model_root_dir)
    for stage, key in ((engine.cfg.Det, "det"), (engine.cfg.Rec, "rec")):
        model = stage.get("model_path") or root / f"PP-OCRv6_{key}_small.onnx"
        session = ort.InferenceSession(str(model), sess_options=options, providers=providers)
        # ORT can silently reconstruct a CPU session during initialization or run.
        # Let the application handle device errors and show the effective backend.
        if session.get_providers()[:1] != [_DML]:
            raise RuntimeError(f"文字识别未能在 {name} 上启用 DirectML")
        session.disable_fallback()
        with flag_override(stage, "allow_objects", True):
            stage.session = session
    return f"DirectML · {name}", index


def _small_text_boxes(frame: np.ndarray, lines: list[OCRLine], *, budget=40, revisit=None,
                      covered=()) -> list[Box]:
    """Find horizontal strokes missed by the reduced full-screen detector."""
    import cv2

    height, width = frame.shape[:2]
    if max(height, width) <= 1280 or min(height, width) < 20 or len(lines) >= budget:
        return []
    # Locate bands at half resolution (at most 2048 across) but read their
    # pixels from the original. Horizontal gradients ignore page separators.
    scale = min(.5, 2048 / max(height, width))
    small = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    edges = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, np.ones((1, 3), np.uint8))
    mask = cv2.threshold(edges, 38, 255, cv2.THRESH_BINARY)[1]
    bands = cv2.dilate(mask, np.ones((2, 11), np.uint8))
    contours, _ = cv2.findContours(bands, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    sx, sy = width / gray.shape[1], height / gray.shape[0]
    boxes = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (6 <= h <= 36 and max(20, h * 1.8) <= w <= 54 * h):
            continue
        density = cv2.countNonZero(mask[y:y + h, x:x + w]) / (w * h)
        if not .08 < density < .86:
            continue
        # Undo the horizontal dilation, retaining a small margin on the ink.
        left = round((x + 4) * sx) if x else 0
        right = round((x + w - 4) * sx) if x + w < gray.shape[1] else width
        top, bottom = round(y * sy), round((y + h) * sy)
        boxes.append(Box(left, top, right - left, bottom - top))

    def occupied(box):
        for b in covered:
            if (.7 * box.w <= b.w <= 1.6 * box.w and b.h <= 2.4 * box.h
                    and min(box.right, b.right) - max(box.x, b.x) > .75 * box.w
                    and min(box.bottom, b.bottom) - max(box.y, b.y) > .75 * box.h):
                return True
        for line in lines:
            b = line.box
            if (min(box.right, b.right) - max(box.x, b.x) > .3 * min(box.w, b.w)
                    and min(box.bottom, b.bottom) - max(box.y, b.y) > .5 * min(box.h, b.h)):
                # On very small text the downscaled detector can span nearly
                # two rows and clip the first word. Retry the centered row at
                # native resolution, keeping the original unless confidence rises.
                if (revisit is not None and line.confidence < .96 and b.h >= 2 * box.h
                        and abs((box.y + box.bottom) - (b.y + b.bottom)) <= box.h
                        and .7 * box.w <= b.w <= 1.15 * box.w):
                    revisit[box] = line
                    return False
                return True
        return False

    # Bound the number of recognizer batches on dense pages or game textures.
    boxes.sort(key=lambda b: (b.y, b.x))
    # Grouped left edges indicate real columns of body text. Scattered
    # fragments on game textures keep a smaller budget. In both cases spread
    # the work across the full height so bottom text gets an equal chance.
    missing = [box for box in limit_rows(boxes, 4 * MAX_VISIBLE_LINES) if not occupied(box)]
    extra = _MAX_EXTRA_LINES
    if budget == MAX_VISIBLE_LINES and len(missing) > extra:
        edges = Counter(b.x // 24 for b in missing)
        if sum(n for n in edges.values() if n >= 4) >= len(missing) / 2:
            extra = MAX_VISIBLE_LINES
    return limit_rows(missing, min(extra, budget - len(lines)))


class OCRService:
    """Loads the bundled OCR model once, in its worker thread."""

    def __init__(self, max_side: int = 1280, *, device: str = "cpu",
                 device_index: int | None = None, source: str = "en"):
        if device not in ("cpu", "dml", "cuda"):
            raise ValueError("未知的识别设备")
        import rapidocr

        # Bind even the default stages to packaged files. A missing component
        # should produce a local error, never a runtime download on a new PC.
        root = Path(rapidocr.__file__).resolve().parent / "models"
        models = {"Det.model_path": str(root / "PP-OCRv6_det_small.onnx"),
                  "Rec.model_path": str(root / "PP-OCRv6_rec_small.onnx")}
        models.update(_recognizer_params(source))
        for key in ("Det.model_path", "Rec.model_path"):
            if not Path(models[key]).is_file():
                raise RuntimeError(f"缺少离线文字识别模型 {Path(models[key]).name}，请检查程序文件。")
        self.source = source
        self.engine = rapidocr.RapidOCR(params={
            **models,
            "EngineConfig.onnxruntime.intra_op_num_threads": min(2, cpu_threads()),
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
            "Global.log_level": "warning",
            "Global.use_cls": False,
            # Limit the long side instead of enlarging wide subtitle crops.
            "Det.limit_type": "max",
            "Det.limit_side_len": 960,
        })
        self.max_side = max_side
        self.workers = cpu_workers(available_threads()) if device == "cpu" else 1
        self._read_crops = getattr(self.engine, "recognize_txt", None)
        self.backend, self.device_index = (("CPU", None) if device == "cpu"
                                           else _gpu_sessions(self.engine, device_index))
        self.device = device

    def __call__(self, frame: np.ndarray) -> list[OCRLine]:
        return self.read_frame(frame)

    def read_frame(self, frame: np.ndarray, progress=None, *, meters=None, units=()) -> list[OCRLine]:
        import cv2
        if self.source == "en" and progress is not None:
            report = progress

            def progress(rows, done, total):
                return report(without_label_carets(frame, separate_icons(frame, rows)), done, total)

        scale = min(1.0, self.max_side / max(frame.shape[:2]))
        if scale < 1:
            sample = cv2.resize(frame, None, fx=scale, fy=scale,
                                interpolation=cv2.INTER_AREA)
        else:
            sample = frame
        covered = []
        if self._read_crops is not None and (units or min(frame.shape[:2]) >= 400 or frame.shape[0] >= 800):
            cancelled = False

            def publish(rows, done, total):
                nonlocal cancelled
                cancelled = progress is not None and progress(rows, done, total) is False
                return not cancelled

            lines = read_page(self.engine, sample, scale, self.source, publish,
                              workers=self.workers, viewport=True, meters=meters, native=frame,
                              covered=covered, units=units)
            if cancelled:
                return lines
        else:
            lines = decode_ocr_result(self.engine(sample), scale, source=self.source, meters=meters)
        result = self._supplement(frame, lines, progress, covered=covered, units=units)
        return without_label_carets(frame, separate_icons(frame, result)) if self.source == "en" else result

    def _supplement(self, frame: np.ndarray, lines: list[OCRLine], progress=None, *,
                    covered=(), units=()) -> list[OCRLine]:
        """Read missing small text only, preserving all original detections."""
        if self._read_crops is None:
            return lines
        revisit = {}
        boxes = _small_text_boxes(frame, lines, budget=MAX_VISIBLE_LINES, revisit=revisit, covered=covered)
        if units:
            boxes = [b for b in boxes if not any(
                matches_unit(b.x, b.y, b.right, b.bottom, u)
                for u in units)]
        if not boxes:
            return lines

        def recognize(batch):
            crops = []
            for box in batch:
                pad = max(3, round(box.h * .1))
                crops.append(frame[max(0, box.y - pad):box.bottom + pad,
                                   max(0, box.x - pad):box.right + pad])
            result = self._read_crops(crops)
            accepted = []
            for box, text, confidence in zip(batch, result.txts, result.scores):
                text = normalize_text(text)
                # These proposals did not pass the neural detector. Be stricter
                # about the recognized script and score before painting over them.
                if (confidence >= .85 and screen_candidate(text, self.source)
                        and (box not in revisit or confidence > revisit[box].confidence)):
                    accepted.append(OCRLine(text, box, float(confidence)))
            return accepted

        def merge(extra):
            replaced = {revisit[row.box] for row in extra if row.box in revisit}
            result = [row for row in lines if row not in replaced] + extra
            return sorted(result, key=lambda row: (row.box.y, row.box.x))

        def publish(extra, done, total):
            if progress is not None:
                return progress(merge(extra), done, total)

        try:
            return merge(read_blocks(boxes, recognize, publish, workers=getattr(self, "workers", 1)))
        except Exception:
            if self.device != "cpu":
                raise  # ModelSlot handles provider failures and GPU-only mode.
            logging.getLogger(__name__).warning("Small-text recognition unavailable", exc_info=True)
            self._read_crops = None
            return lines
