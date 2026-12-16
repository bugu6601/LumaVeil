"""Calibrate latency from an in-memory frame to the last translated line.

Executed in a disposable --measure-stage worker. No desktop, network, settings
or live user text are accessed here.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from statistics import median
from time import perf_counter

import numpy as np

from .devices import Devices
from .grouping import DEFAULT_GROUPS
from .dml_translation import DmlTranslator
from .languages import DEFAULT_PAIR, validate_pair
from .ocr import OCRService
from .translation import LocalTranslator
from .workload import _ACCELERATORS, _check_device, _subtitles


PROFILES = ("subtitle", "page", "dense")
_SIZES = {"subtitle": (640, 144, 2), "page": (1920, 1080, 6), "dense": (3072, 1920, 22)}
_SENTENCES = {
    "en": (
        "The garden is open until sunset.", "Read the letter on the desk.",
        "Go back to the main road.", "Choose a different language.",
        "The train will arrive in ten minutes.", "I left my keys in the car.",
        "We returned to the village.", "The driver waits by the hotel.",
        "The ticket office is closed today.", "A small river runs through town.",
        "The library will open tomorrow.", "This is an old photograph.",
        "Take a seat by the window.", "Our visitors have arrived.",
        "The last bus leaves at five.", "Turn left at the bridge.",
        "Where do you want to go?", "Please check your answer.",
        "The weather is fine today.", "We can walk to the park.",
        "The next stop is the museum.", "The last page is ready to read.",
    ),
    "ru": (
        "Сад открыт до заката.", "Прочитайте письмо на столе.",
        "Вернитесь на дорогу.", "Выберите другой язык.",
        "Поезд прибудет через час.", "Ключи остались в машине.",
        "Мы вернулись в деревню.", "Водитель ждёт у отеля.",
        "Касса сегодня закрыта.", "Здесь протекает река.",
        "Завтра откроется библиотека.", "Это старая фотография.",
        "Садитесь у окна.", "Наши гости приехали.",
        "Автобус уходит в пять.", "У моста поверните налево.",
        "Куда вы хотите пойти?", "Проверьте свой ответ.",
        "Сегодня хорошая погода.", "Мы можем дойти до парка.",
        "Дальше будет музей.", "Это последняя страница.",
    ),
    "ko": (
        "정원은 저녁까지 열려 있습니다.", "책상에 있는 편지를 읽으세요.",
        "큰길로 돌아가세요.", "다른 언어를 선택하세요.",
        "기차는 한 시간 후에 도착합니다.", "자동차에 열쇠를 두고 왔어요.",
        "마을로 돌아왔습니다.", "기사가 호텔에서 기다립니다.",
        "오늘은 매표소가 닫혀 있습니다.", "이곳에는 작은 강이 있습니다.",
        "도서관은 내일 문을 엽니다.", "이것은 오래된 사진입니다.",
        "창가에 앉으세요.", "손님들이 도착했습니다.",
        "마지막 버스는 다섯 시에 떠납니다.", "다리에서 왼쪽으로 가세요.",
        "어디로 가고 싶으세요?", "답을 확인해 주세요.",
        "오늘은 날씨가 좋습니다.", "공원까지 걸어갈 수 있습니다.",
        "다음 정거장은 박물관입니다.", "마지막 페이지를 읽으세요.",
    ),
}


def _representative(source, target):
    pair = validate_pair(source, target)
    if pair == DEFAULT_PAIR:
        return pair
    if source in ("ko", "ru", "uk"):
        return ("ko" if source == "ko" else "ru"), "en"
    return "en", "fr"  # Shared OCR dictionary and M2M-100 translator.


def _numbered_masks(language, width, height, centers):
    """Keep probes usable without optional Windows display-language fonts."""
    import cv2
    frame = np.full((height, width, 3), 235, np.uint8)
    masks = np.split(_subtitles(language), 2)
    for i, y in enumerate(centers):
        mask = masks[i % 2]
        x1, x2 = np.flatnonzero(mask[:, :, 0].max(0) > 100)[[0, -1]]
        patch = 255 - mask[:, x1:x2 + 1]
        frame[y - 36:y + 36, 170:170 + patch.shape[1]] = patch
        # Number each line so deduplication cannot turn a page into two lines.
        cv2.putText(frame, str(12 + i), (120, int(y) + 10), cv2.FONT_HERSHEY_SIMPLEX,
                    1, (10, 10, 10), 2, cv2.LINE_AA)
    return frame


def _sample(profile, language):
    from PIL import Image, ImageDraw, ImageFont

    width, height, count = _SIZES[profile]
    if profile == "subtitle":
        return _subtitles(language), (44, 100)
    centers = np.linspace(72, height - 64, count, dtype=int)
    try:
        font = ImageFont.truetype("malgun.ttf" if language == "ko" else "arial.ttf",
                                  40 if profile == "dense" else 34)
    except OSError:
        return _numbered_masks(language, width, height, centers), centers
    page = Image.new("RGB", (width, height), (247, 247, 247))
    draw = ImageDraw.Draw(page)
    for text, y in zip(_SENTENCES[language], centers):
        draw.text((110, int(y)), text, anchor="lm", font=font, fill=(26, 26, 26))
    return np.asarray(page).copy(), centers


def _load_translator(device, source, target, threads, *, parallel=False, group_plan=DEFAULT_GROUPS):
    if device.kind == "cpu" and group_plan.groups:
        from .group_translation import GroupTranslator
        return GroupTranslator(source, target, group_plan.groups)
    if device.kind == "dml":
        return DmlTranslator(device_index=device.index, cache_size=0)
    options = device.kwargs()
    if device.kind == "cpu":
        options["threads"] = threads
        if parallel:
            options["parallel"] = True
    return LocalTranslator(source=source, target=target, cache_size=0, **options)


def _elapsed(reader, translator, worker, devices, frame, centers):
    """Use real cumulative OCR batches and one serial translation worker."""
    submitted = set()
    pending = []
    shared_dml = (devices.ocr.kind == devices.translate.kind == "dml"
                  and devices.ocr.index == devices.translate.index)

    def publish(rows, *_):
        if not shared_dml:
            enqueue(rows)
        return True

    def enqueue(rows):
        fresh = []
        for row in rows:
            if row.text and row.text not in submitted:
                fresh.append(row.text)
                submitted.add(row.text)
        for i in range(0, len(fresh), 8):
            batch = fresh[i:i + 8]
            pending.append((worker.submit(translator.translate, batch), len(batch)))

    start = perf_counter()
    rows = reader.read_frame(frame, publish)
    enqueue(rows)
    for future, length in pending:
        translated = future.result()
        if len(translated) != length or not all(s.strip() for s in translated):
            raise RuntimeError("组合测速未返回完整译文。")
    elapsed = (perf_counter() - start) * 1000

    _check_device(reader, devices.ocr)
    _check_device(translator, devices.translate)
    if translator.cache_hits:
        raise RuntimeError("组合测速意外命中译文缓存。")
    # An incomplete scan can look extremely fast. Require each distinct source
    # row, including the very bottom one, before trusting a timing.
    if len({r.text for r in rows}) < len(centers) or any(
            not any(abs(r.box.y + r.box.h / 2 - y) < 26 for r in rows) for y in centers):
        raise RuntimeError("组合测速没有识别到完整页面。")
    return elapsed


def measure_pair(devices: Devices, source: str, target: str, threads: int,
                 *, parallel=False, group_plan=DEFAULT_GROUPS) -> dict[str, float]:
    """Measure warm OCR-to-translation latency for three screen workloads."""
    source, target = _representative(source, target)
    for stage, kinds in _ACCELERATORS.items():
        device = devices.for_stage(stage)
        if device.kind != "cpu" and (device.kind not in kinds or type(device.index) is not int
                                     or device.index < 0):
            raise ValueError("组合测速需要有效的处理设备。")
    if devices.translate.kind == "dml" and (source, target) != DEFAULT_PAIR:
        raise ValueError("DirectML 翻译仅支持英语译简体中文。")

    reader = OCRService(source=source, **devices.ocr.kwargs())
    if devices.ocr.kind == "cpu" and group_plan.workers:
        reader.workers = group_plan.workers
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="pair-translate") as worker:
        translator = worker.submit(_load_translator, devices.translate, source, target, threads,
                                   parallel=parallel, group_plan=group_plan).result()
        try:
            _check_device(reader, devices.ocr)
            _check_device(translator, devices.translate)
            scores = {}
            for profile in PROFILES:
                frame, centers = _sample(profile, source)
                # Exclude model loading and DirectML shape-specific shader setup.
                # Bound slow page probes while reducing noise on short samples.
                warmup = _elapsed(reader, translator, worker, devices, frame, centers)
                repeats = 3 if warmup < 500 or profile == "subtitle" else 1
                samples = [_elapsed(reader, translator, worker, devices, frame, centers)
                           for _ in range(repeats)]
                scores[profile] = round(median(samples), 3)
            return scores
        finally:
            if devices.translate.kind == "cpu" and group_plan.groups:
                worker.submit(translator.close).result()
