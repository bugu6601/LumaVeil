"""Per-model speed probes and selection across the current device inventory."""
from __future__ import annotations

import base64
import gc
from itertools import product
from math import isfinite
from statistics import median
from time import perf_counter
import zlib

import numpy as np

from .devices import CPU, Device, Devices, Inventory
from .dml_translation import DmlTranslator
from .languages import DEFAULT_PAIR, validate_pair
from .grouping import DEFAULT_GROUPS
from .ocr import OCRService
from .translation import LocalTranslator


_TEXTS = ("Find the key.", "Open the door to continue.")
_ACCELERATORS = {"ocr": ("dml",), "translate": ("dml", "cuda")}
# Font-independent 320 × 72 one-bit subtitle masks. Each contains the two
# lines above in the language of its recognizer, rendered at 16 px and
# centered at (160, 22) and (160, 50), then packed with numpy.packbits.
_MASKS = {
    "en": (
        "eNpjYBgFo2CwAP7PDAwHfBgYDAio4wHiA2eoqI7Znv/g+8MHjOUMDuBXZzjzwJk0BTNDgQYC6iYA1RnYGM7Aq47/"
        "MUhdioCNwkxC5m04cCb9g419JwNhe1MYzBR4iVFnYKTYz0CEfw2MDdsIqes/kJP8wHA+mwRxMc1GZIpgIVKdxGjm"
        "GQV4APMDIMFoAEl4kEQ1A5s6PlBRwQxVByo+GBix5kwOCeLUSXD+qKhj38/PUGcjJydXwfz48OebP47ZYKrjPXMk"
        "mRlYXJxLNpzBc4zNzFhyZs+xJAx1Arw9x0DqDrQ5K87gaWNjAatLxqKupQmoboJDm6PCDJ4mFhZhkDpHLPay/AOq"
        "m3+w7WDCDN4mFh6wunos/mhpAJnHgGKeA2a4SPa0gdShus8ZM5wNOyD+QPbvOUx/MD/8UJPMuLG/ARh+Emyg8JO4"
        "2VNnh1mgMzYQlxCorW4UjGgAADc8fUo="
    ),
    # 열쇠를 찾으세요. / 계속하려면 문을 여세요.
    "ko": (
        "eNrtkz9OwzAUxp/tKDVSadJMAVVKhhwgMLE5dOEWqAOH6ERSIaGOiANwllRwAMQJWlQxR0wZgPC5VRmQ4zIitV9k"
        "JVZ++t4fPxPttdf/EFsQEw1xB9+BheOKJsTAiYoHomrlnD5N4Bct3ZAHbmjjZhy2jnR4IB0Lx2Y6v84WjitxgldH"
        "+71bOLboHnpNOXhyw44tP41ipVei6tjqZc2qXq2De+7b3HT/vA+i0MZt/ArEfrFx5H2if6xUDQWqSS1FMHAiXp9v"
        "aomr52DVkWDLyGCF7nZur51XwsjxSeLJy6jEVPPMhKmEFY6vpJpSlo1GVBXD7No0eYko82cm4xpcFrMQ3KMxbi8l"
        "H9zaT0TF8FzfqN8Sy7NBz2djcHmpSk4tHEcdfeSHuKutLC6NnAsuvot1XFyoGtyrMb9ukn/FDzHqBQU/Ameq92hJ"
        "2m+M/nHK5yKanGZDA5cmhPxiKSXhN/pyExi5URLVPV9NV1w+p+r22MhRgog4N0mUkT6xgl80b3/iMnLbOa9GVMRt"
        "m4MN97Nv4/baZX0D/6tmRA=="
    ),
    # Найдите ключ. / Откройте дверь, чтобы продолжить.
    "ru": (
        "eNrt1M9L22AYB/A3+DLzYtBkA2lPTRbwnLSMWtC2EPHvEFLiZYf9AbKl+AoeIu12siAbu3tI7gXbIZmH4mnsKAah"
        "XjxEBq5iYHuiNnNaXqonD/ke3pCXD8/7Pm9+IJQmzTNJRkS1Md38mG7MdQd+Rd/7zLUuG5rNcJJzqBaoznmk5TJc"
        "7ly4dvWvxGW5jLhwpBapXA+I22Sue/ZTfUMr9S4JW0wnXKiLVOagXoPt+maJKnWPuDbT7fSNEvTxkbSYToz8Px7N"
        "cV9IA22zz5pV5ykuTRp2Jo7j8eDuVHmUm9bi8d3dqeoox2cevqwjv4qpq2IQbEXh5GkQDDrcRhS2V6ofKjOTJ90r"
        "ydtzh04wVgvZHWUTW6rU63BUcforVbO0vW/p5FOBardOFIzlPDgHW4WsEzvhGzi9uV/T+f+d/5K0FYyt14R2EFXw"
        "OjituVST+B/FxMG6dJbsKhFePbnEEeqpeP191ZTdpbcSvwa/m6Hj43pnCsJWnqM+WoN65rDexSLV7eG5GFY+21ME"
        "AS6OjzDsz4z316tBH6XETWvGnArO4aGPzdg5VuwyB9Dvq39u4tgodgNHHuR+B+dh1MFyuAD7K8/kfn2fkjxa0ZKj"
        "fnHTuIg4O3lmWnx/L49zEHB24tKkuZ+/E5GqRg=="
    ),
}


def _subtitles(language):
    raw = zlib.decompress(base64.b64decode(_MASKS[language]))
    mask = np.unpackbits(np.frombuffer(raw, dtype=np.uint8)).reshape(72, 320)
    pixels = (mask * 222 + 20).repeat(2, axis=0).repeat(2, axis=1)
    return pixels[:, :, None].repeat(3, axis=2)


def _check_device(engine, device):
    if engine.device != device.kind or (
            device.index is not None and engine.device_index != device.index):
        raise RuntimeError("测速引擎未启用所选设备，请重新检测硬件。")


def measure_stage(stage: str, device: Device, source: str, target: str, threads: int, *, group_plan=DEFAULT_GROUPS) -> float:
    """Run one warm-up and three identical uncached batches. Return median ms.

    Probe an actual engine directly, without the pipeline's GPU-to-CPU retry.
    The fixed representatives let all pairs sharing a model reuse a score.
    """
    pair = validate_pair(source, target)
    if stage not in _ACCELERATORS:
        raise ValueError("未知的测速项目")
    if device.kind != "cpu":
        if device.kind not in _ACCELERATORS[stage]:
            raise ValueError("所选设备不支持此测速项目")
        if type(device.index) is not int or device.index < 0:
            raise ValueError("测速需要指定有效的显卡编号")

    engine = None
    try:
        if stage == "ocr":
            language = {"ko": "ko", "ru": "ru", "uk": "ru"}.get(source, "en")
            frame = _subtitles(language)
            engine = OCRService(source=language, **device.kwargs())
            if device == CPU and group_plan.workers:
                engine.workers = group_plan.workers
        elif device.kind == "dml":
            if pair != DEFAULT_PAIR:
                raise ValueError("DirectML 翻译测速仅支持英语译为简体中文")
            engine = DmlTranslator(device_index=device.index, cache_size=0)
        elif device == CPU and group_plan.groups:
            from .group_translation import GroupTranslator
            engine = GroupTranslator("en", "zh" if pair == DEFAULT_PAIR else "fr", group_plan.groups)
        else:
            options = device.kwargs()
            if device.kind == "cpu":
                options["threads"] = threads
            engine = LocalTranslator(source="en", target="zh" if pair == DEFAULT_PAIR else "fr",
                                     cache_size=0, **options)

        _check_device(engine, device)
        samples = []
        texts = list(_TEXTS)
        for _ in range(4):
            start = perf_counter()
            result = engine(frame) if stage == "ocr" else engine.translate(texts)
            samples.append((perf_counter() - start) * 1000)
            _check_device(engine, device)
            if not result or len(result) != len(texts) or not all(result):
                raise RuntimeError("测速时未能完整处理字幕样本。")
            if stage == "translate" and engine.cache_hits:
                raise RuntimeError("测速期间命中了翻译缓存。")
        return median(samples[1:])
    finally:
        # RapidOCR can retain native inference sessions through config cycles.
        if device == CPU and group_plan.groups and stage == "translate" and engine is not None:
            engine.close()
        del engine
        if stage == "ocr" or device.kind != "cpu":
            gc.collect()


def _fastest(inventory, stage, scores, gpu_only):
    choices = [d for d in inventory.choices(stage) if d.kind in _ACCELERATORS[stage]]
    if not gpu_only:
        choices.append(CPU)
    if not choices:
        raise ValueError("仅使用显卡需要识别和翻译均有可用的 GPU。")

    preferred = inventory.preferred(stage)
    choices.sort(key=lambda device: device != preferred)
    measured = []
    for device in choices:
        ms = scores.get(device.key)
        if type(ms) in (float, int) and isfinite(ms) and ms > 0:
            measured.append((ms, device))
    if not measured:
        return choices[:1]
    best = min(ms for ms, _ in measured)
    return [device for ms, device in measured if ms == best]


def _shared_hardware(devices):
    left, right = devices.ocr, devices.translate
    if left.kind == right.kind:
        return left.key == right.key
    # DirectML and CUDA do not use the same adapter IDs or numbering. A
    # matching name is only a tie-breaker and never disqualifies a device.
    return bool((left.uid and left.uid == right.uid) or
                (left.name and left.name.casefold() == right.name.casefold()))


def choose_devices(inventory: Inventory, scores: dict, *, gpu_only=False) -> Devices:
    """Use measured winners, falling back to hardware order per unscored stage."""
    ocr = _fastest(inventory, "ocr", scores.get("ocr", {}), gpu_only)
    translation = _fastest(inventory, "translate", scores.get("translate", {}), gpu_only)
    pairs = (Devices(*pair) for pair in product(ocr, translation))
    return min(pairs, key=_shared_hardware)
