"""Local ONNX translation on a selected DirectML adapter."""
from __future__ import annotations

from collections import OrderedDict
import json
import re

import numpy as np

from .translation import default_model_dir
from .dynamic import classify
from .output_guard import checked_result, model_input


class DmlTranslator:
    """Run the Argos Transformer graphs on DirectML, including output projection."""

    device = "dml"
    backend = "DirectML"
    cache_size = 1024

    def __init__(self, device_index: int | None, *, threads: int | None = None,
                 cache_size: int = 1024):
        import onnxruntime as ort
        import sentencepiece

        self.threads = None
        self.cache_size = max(0, int(cache_size))
        if device_index is None:
            from .cpu_runtime import cpu_threads
            self.threads = cpu_threads(threads)
            self.device, self.backend = "cpu", f"CPU · ONNX 兼容模式 · {self.threads} 线程"
        elif device_index < 0 or "DmlExecutionProvider" not in ort.get_available_providers():
            raise RuntimeError("未找到可用的 DirectML 翻译设备")
        self.device_index = int(device_index or 0)
        root = default_model_dir()
        self._sp = sentencepiece.SentencePieceProcessor(
            model_proto=(root / "sentencepiece.model").read_bytes())
        self._vocab = json.loads((root / "model" / "shared_vocabulary.json").read_text(encoding="utf-8"))
        self._index = {piece: i for i, piece in enumerate(self._vocab)}
        self._bos = self._index[">>cmn_Hans<<"]
        self._eos = self._index["</s>"]
        self._unk = self._index["<unk>"]
        self._cache = OrderedDict()
        self.cache_hits = 0
        self.translated_lines = 0

        options = ort.SessionOptions()
        options.enable_mem_pattern = False
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        options.log_severity_level = 3
        providers = ["CPUExecutionProvider"]
        if self.device == "dml":
            providers.insert(0, ("DmlExecutionProvider", {"device_id": self.device_index}))
        else:
            options.intra_op_num_threads = self.threads

        def session(part):
            path = root.parent / "directml" / f"{part}.onnx"
            if not path.is_file():
                raise RuntimeError(f"缺少 DirectML 翻译模型 {path.name}")
            engine = ort.InferenceSession(str(path), sess_options=options, providers=providers)
            expected = "DmlExecutionProvider" if self.device == "dml" else "CPUExecutionProvider"
            if engine.get_providers()[:1] != [expected]:
                raise RuntimeError("翻译模型未能启用 " + self.backend)
            engine.disable_fallback()
            return engine

        self._encoder = session("encoder")
        self._decoder = session("decoder")
        self._length = self._encoder.get_inputs()[0].shape[0]

    def _decode(self, source):
        ids = np.full(self._length, self._eos, dtype=np.int32)
        ids[0] = self._bos
        ids[1:1 + len(source)] = source
        mask = np.zeros((1, 1, self._length), dtype=np.float32)
        mask[:, :, len(source) + 2:] = -10000.
        memory = self._encoder.run(None, {"ids": ids, "source_mask": mask})[0]
        step = np.zeros(1, dtype=np.int32)
        inputs = {"ids": ids, "memory": memory, "source_mask": mask, "step": step}
        # Match the CPU translator's two hypotheses and repetition penalty.
        # The output is normalised in log space so scores from different
        # prefixes can be compared. No hand-written translations are used.
        live = [(0.0, [])]
        best_score, best = -np.inf, None
        for i in range(self._length):
            step[0] = i
            candidates = []
            for score, generated in live:
                ids.fill(self._eos)
                ids[1:1+i] = generated
                logits = self._decoder.run(None, inputs)[0][0]
                if not np.isfinite(logits).all():
                    raise RuntimeError("DirectML 返回了无效翻译结果")
                if generated:
                    scores = logits[generated]
                    logits[generated] = np.where(scores < 0, scores * 1.1, scores / 1.1)
                else:
                    logits[self._eos] = -np.inf
                logits -= logits.max()
                normalizer = np.log(np.exp(logits).sum())
                for token in np.argpartition(logits, -2)[-2:]:
                    log_p = float(logits[token] - normalizer)
                    candidates.append((score + log_p, generated + [int(token)]))
            live = []
            for score, tokens in sorted(candidates, reverse=True)[:2]:
                if tokens[-1] == self._eos:
                    if score > best_score:
                        best_score, best = score, tokens[:-1]
                else:
                    live.append((score, tokens))
            # Log probabilities are <= 0, so no remaining path can improve
            # on a completed hypothesis with higher log probability.
            if not live or live[0][0] <= best_score:
                break
        if best is None:
            # Never truncate a long translation at the fixed graph length.
            if len(source) < 4:
                raise RuntimeError("DirectML 翻译超过单句长度限制")
            half = len(source) // 2
            return self._decode(source[:half]) + self._decode(source[half:])
        result = self._sp.decode([self._vocab[i] for i in best]).replace("▁", " ").strip()
        if not result:
            raise RuntimeError("DirectML 翻译为空")
        return re.sub(r"\s+([。，！？；：、])", r"\1", result)

    def translate(self, texts: list[str]) -> list[str]:
        output = []
        for text in texts:
            key = " ".join(text.split())
            if not key:
                output.append("")
                continue
            if key in self._cache:
                self.cache_hits += 1
                self._cache.move_to_end(key)
                text_out = self._cache[key]
            else:
                plan = classify(key, ("en", "zh"))
                if plan and plan.skip:
                    output.append(text)
                    continue
                if plan and not plan.parts and plan.key.startswith(("rate:", "identifier")):
                    output.append(plan.render(()))
                    continue
                value = model_input(key, ("en", "zh"))
                tokens = [self._index.get(p, self._unk) for p in self._sp.encode(value, out_type=str)]
                size = self._length - 2
                text_out = "".join(self._decode(tokens[i:i+size]) for i in range(0, len(tokens), size))
                text_out = checked_result(key, text_out)
                self.translated_lines += 1
                if self.cache_size:
                    self._cache[key] = text_out
                    if len(self._cache) > self.cache_size:
                        self._cache.popitem(last=False)
            output.append(text_out)
        return output
