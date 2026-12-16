"""Offline Argos and M2M-100 translation with a per-language-pair cache."""
from __future__ import annotations

from collections import OrderedDict
import json
import logging
from pathlib import Path
import re
import sys
import threading

from .cpu_runtime import CpuTranslator, cpu_threads, ensure_ct2_compatible
from .languages import DEFAULT_PAIR, validate_pair
from .dynamic import classify
from .output_guard import checked_result, model_input


def default_model_dir() -> Path:
    """Prefer external models beside the EXE; support PyInstaller's data tree."""
    if getattr(sys, "frozen", False):
        external = Path(sys.executable).resolve().parent / "models" / "translate-en_zh"
        bundled = Path(getattr(sys, "_MEIPASS", external.parent.parent)) / "models" / "translate-en_zh"
        return external if external.is_dir() else bundled
    return Path(__file__).resolve().parent.parent / "models" / "translate-en_zh"


class ModelUnavailableError(RuntimeError):
    pass


def _cuda_compute_type(ctranslate2, device_index: int) -> str:
    count = ctranslate2.get_cuda_device_count()
    if count < 1:
        raise ModelUnavailableError("未检测到可用的 NVIDIA CUDA 显卡，请检查显卡驱动。")
    if device_index >= count:
        raise ModelUnavailableError("所选 NVIDIA 显卡已不可用，请重新检测设备。")
    if sys.platform == "win32":
        from .cuda_runtime import load_cublas
        load_cublas()
    supported = ctranslate2.get_supported_compute_types("cuda", device_index=device_index)
    for precision in ("float16", "float32"):
        if precision in supported:
            return precision
    raise ModelUnavailableError("此显卡不支持当前翻译模型所需的 CUDA 计算精度。")


class LocalTranslator:
    """A synchronous translator intended to be constructed in a worker thread.

    Empty input has an empty result. Other failures propagate to the UI instead
    of fabricating a translation. Per-line input is bounded to protect latency;
    overlong input is split into bounded token chunks without silently truncating.
    """

    def __init__(self, model_dir: Path | None = None, *, cache_size: int = 1024,
                 device: str = "cpu", device_index: int = 0, source="en", target="zh",
                 threads: int | None = None, parallel: bool = False):
        if device not in ("cpu", "cuda"):
            raise ValueError(f"不支持的翻译设备 {device!r}")
        if type(device_index) is not int or device_index < 0 or (device == "cpu" and device_index):
            raise ValueError(f"无效的翻译设备编号 {device_index!r}")
        self.pair = validate_pair(source, target)
        self.multilingual = self.pair != DEFAULT_PAIR
        root = default_model_dir()
        self.model_dir = Path(model_dir) if model_dir else (
            root.parent / "m2m100" if self.multilingual else root)
        self._can_use_onnx = not self.multilingual and device == "cpu" and model_dir is None
        self._onnx = None
        self.threads = cpu_threads(threads) if device == "cpu" else None
        self.parallel = bool(parallel and not self.multilingual and self.threads
                             and self.threads >= 2 and self.threads % 2 == 0)
        self.cache_size = max(0, int(cache_size))
        self._cache: OrderedDict[str, str] = OrderedDict()
        self._lock = threading.Lock()
        self.cache_hits = 0
        self.translated_lines = 0
        self._ready = False
        if self.parallel:
            try:
                self._load(device, device_index)
            except (OSError, ImportError, RuntimeError, ValueError, TypeError, MemoryError) as exc:
                logging.getLogger(__name__).warning("Two-group load failed (%s), retrying one group",
                                                    type(exc).__name__)
                self.parallel = False
        if not self.parallel:
            self._load_single(device, device_index)
        self._ready = True

    def _load_single(self, device, device_index):
        try:
            self._load(device, device_index)
        except (OSError, ImportError, RuntimeError, ValueError):
            if not self._can_use_onnx:
                raise
            self._use_onnx()

    def _use_onnx(self):
        from .dml_translation import DmlTranslator
        logging.getLogger(__name__).warning("Using ONNX CPU translation after CT2 failure")
        self._engine = None
        self._onnx = DmlTranslator(device_index=None, threads=self.threads, cache_size=self.cache_size)
        self.threads = self._onnx.threads

    def _model_files(self):
        if self.multilingual:
            for name in ("model.bin", "config.json", "shared_vocabulary.json", "sentencepiece.bpe.model"):
                if not (self.model_dir / name).is_file():
                    raise ModelUnavailableError(f"缺少多语言离线模型 {name}，请检查程序文件。")
            self._target_prefix = "__" + self.pair[1] + "__"
            return self.model_dir, self.model_dir / "sentencepiece.bpe.model"
        for name in ("model/model.bin", "sentencepiece.model", "metadata.json"):
            if not (self.model_dir / name).is_file():
                raise ModelUnavailableError(
                    "缺少英中离线模型。请运行 scripts/download_models.py，"
                    f"或将完整 models 文件夹放在程序旁边。缺少：{self.model_dir / name}"
                )
        metadata = json.loads((self.model_dir / "metadata.json").read_text(encoding="utf-8"))
        if metadata.get("from_code") != "en" or metadata.get("to_code") != "zh":
            raise ModelUnavailableError("模型语言不匹配：当前版本需要英文→中文模型。")
        self._target_prefix = metadata.get("target_prefix", "")
        return self.model_dir / "model", self.model_dir / "sentencepiece.model"

    def _load(self, device, device_index):
        model, sp = self._model_files()
        ensure_ct2_compatible()
        import ctranslate2
        import sentencepiece

        self._tokenizer = sentencepiece.SentencePieceProcessor(model_proto=sp.read_bytes())
        files = tuple(p for p in model.iterdir() if p.is_file() and p.suffix in (".json", ".bin"))

        groups = 2 if self.parallel else 1

        def create(precision, threads):
            if threads % groups:
                raise ValueError("可用线程数已变化，请重新测速。")
            engine = ctranslate2.Translator(
                "yimu-" + model.name, device=device, device_index=device_index, compute_type=precision,
                inter_threads=groups, intra_threads=threads // groups,
                # Read Unicode paths in Python, and avoid keeping a second
                # copy of these weights alive in the retry factory.
                files={path.name: path.read_bytes() for path in files},
            )
            if engine.device != device or engine.device_index != [device_index]:
                raise ModelUnavailableError("翻译引擎未能启用所选设备。")
            return engine

        if device == "cuda":
            self._engine = create(_cuda_compute_type(ctranslate2, device_index), cpu_threads())
        else:
            self._engine = CpuTranslator(ctranslate2, create, threads=self.threads)
            self.threads = self._engine.threads

    @property
    def device(self) -> str:
        return "cpu" if self._onnx else self._engine.device

    @property
    def device_index(self) -> int:
        return 0 if self._onnx else self._engine.device_index[0]

    @property
    def compute_type(self) -> str:
        return "float32" if self._onnx else self._engine.compute_type

    @property
    def backend(self) -> str:
        if self._onnx:
            return self._onnx.backend
        if self.device == "cpu":
            precision = "INT8" if self.compute_type.startswith("int8") else self.compute_type.upper()
            grouping = f" · 2 组 × {self.threads // 2} 线程" if self.parallel else ""
            return f"CPU · {precision} · {self._engine.threads} 线程{grouping}"
        return "CUDA"

    @property
    def ready(self) -> bool:
        return self._ready

    def translate(self, texts: list[str]) -> list[str]:
        """Translate a batch in input order, deduplicating within and across calls."""
        if not self.ready:
            raise ModelUnavailableError("翻译模型尚未就绪。")
        with self._lock:
            while self._onnx is None:
                try:
                    return self._translate_ct2(texts)
                except (OSError, ValueError, RuntimeError, TypeError, MemoryError) as exc:
                    if not self.parallel and (not self._can_use_onnx or isinstance(exc, (TypeError, MemoryError))):
                        raise
                if self.parallel:
                    # Retry only once without splitting the batch. Drop the
                    # old weights before loading another model on a small PC.
                    logging.getLogger(__name__).warning("Two-group inference failed, retrying one group")
                    self.parallel = False
                    self._engine = None
                    self._load_single("cpu", 0)
                else:
                    self._use_onnx()
            result = self._onnx.translate(texts)
            self.cache_hits = self._onnx.cache_hits
            self.translated_lines = self._onnx.translated_lines
            return result

    def _translate_ct2(self, texts):
        keys = [re.sub(r"\s+", " ", text).strip() for text in texts]
        if keys:
            resolved: dict[str, str] = {"": ""}
            missing: list[str] = []
            for key in keys:
                if not key:
                    continue
                if key in self._cache:
                    resolved[key] = self._cache[key]
                    self._cache.move_to_end(key)
                    self.cache_hits += 1
                elif key not in resolved:
                    plan = classify(key, self.pair)
                    if plan and plan.skip:
                        resolved[key] = key
                        continue
                    if plan and not plan.parts and plan.key.startswith(("rate:", "identifier")):
                        resolved[key] = plan.render(())
                        continue
                    resolved[key] = ""  # Mark duplicate keys as already scheduled.
                    missing.append(key)
            if missing:
                chunks: list[list[str]] = []
                owners: list[int] = []
                for index, key in enumerate(missing):
                    tokens = self._tokenizer.encode(model_input(key, self.pair), out_type=str)
                    for start in range(0, len(tokens), 160):
                        chunk = tokens[start:start + 160]
                        if self.multilingual:
                            chunk = [f"__{self.pair[0]}__", *chunk, "</s>"]
                        chunks.append(chunk)
                        owners.append(index)
                kwargs = {}
                if self._target_prefix:
                    # Argos metadata's prefix is a language control token, not text.
                    prefix = [self._target_prefix] if isinstance(self._target_prefix, str) else self._target_prefix
                    kwargs["target_prefix"] = [prefix for _ in chunks]
                # Bound pathological expansion on batches of short UI labels.
                # Larger inputs and multilingual text keep the normal budget.
                limit = 64 if not self.multilingual and all(len(k) <= 24 for k in missing) else 256
                outputs = self._engine.translate_batch(
                    # Beam 2 removes observed greedy decoding errors while
                    # retaining low latency for short game subtitles.
                    chunks, beam_size=2, max_batch_size=4 if self.parallel else 16,
                    batch_type="examples",
                    max_decoding_length=limit, repetition_penalty=1.1,
                    replace_unknowns=True, **kwargs,
                )
                if len(outputs) != len(chunks):
                    raise RuntimeError("翻译模型返回的条目数不完整。")
                parts: list[list[str]] = [[] for _ in missing]
                for owner, output in zip(owners, outputs):
                    hypothesis = list(output.hypotheses[0])
                    if limit == 64 and len(hypothesis) >= limit:
                        # Preserve the source rather than publishing a cut-off label.
                        parts[owner].append(missing[owner])
                        continue
                    if self._target_prefix and kwargs.get("target_prefix"):
                        prefix = kwargs["target_prefix"][0]
                        if hypothesis[:len(prefix)] == prefix:
                            hypothesis = hypothesis[len(prefix):]
                    # This Argos model's source tokenizer does not contain every
                    # target piece; decode can leave the SentencePiece marker.
                    translated = self._tokenizer.decode(hypothesis).replace("▁", " ").strip()
                    translated = re.sub(r"\s+([。，！？；：、])", r"\1", translated)
                    if not translated:
                        raise RuntimeError("翻译模型返回了空文本，请重新尝试或调整识别区域。")
                    parts[owner].append(translated)
                for key, translated_parts in zip(missing, parts):
                    separator = "" if self.pair[1] in ("zh", "ja") else " "
                    result = checked_result(key, separator.join(translated_parts), self.pair)
                    resolved[key] = result
                    if self.cache_size:
                        self._cache[key] = result
                        self._cache.move_to_end(key)
                    self.translated_lines += 1
                    while len(self._cache) > self.cache_size:
                        self._cache.popitem(last=False)
            return [resolved[key] for key in keys]
        return []
