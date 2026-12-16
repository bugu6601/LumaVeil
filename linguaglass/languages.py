"""Language tags shared by the UI, OCR and the two local translation models."""

LANGUAGES = {
    "en": "英语", "zh": "简体中文", "ja": "日语", "ko": "韩语",
    "fr": "法语", "de": "德语", "es": "西班牙语", "ru": "俄语",
    "it": "意大利语", "pt": "葡萄牙语", "nl": "荷兰语", "pl": "波兰语",
    "uk": "乌克兰语", "tr": "土耳其语", "id": "印度尼西亚语", "ms": "马来语",
    "sv": "瑞典语", "da": "丹麦语", "no": "挪威语", "fi": "芬兰语",
    "cs": "捷克语", "ro": "罗马尼亚语", "hu": "匈牙利语",
}
DEFAULT_PAIR = ("en", "zh")


def validate_pair(source, target):
    if source not in LANGUAGES or target not in LANGUAGES:
        raise ValueError("请选择支持的原文和目标语言。")
    if source == target:
        raise ValueError("原文和译文需要使用不同的语言。")
    return source, target
