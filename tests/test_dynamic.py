"""Whole-line dynamic classification, without a translation engine or a display."""
from dataclasses import FrozenInstanceError

import pytest

from linguaglass.dynamic import classify
from linguaglass.languages import LANGUAGES


EN = ("en", "zh")
ZH = ("zh", "en")


@pytest.mark.parametrize("line", [
    "18.0 MB", "20.6 GB ( 4.0 GB )", "20.6GB(4.0GB)", "MB", "GB", "GHz", "1.200,7 MiB",
    "3.89GHz", "3.89 GHz", "３．３ ＧＨｚ", "100%",
    "CPU 89%", "GPU 0 - 3D 43%", "CPU: 9.2％ 4.2 GHz", "RAM 85% (7.6/8.9 GB)",
    "82°C", "82 ℃", "85 ° F", "6600 mAh", "120 FPS", "120 Hz", "3840 × 2160", "1600x900",
    "05:43:09", "10:28 PM", "19/20", "1,024", "１２３", "١٢٫٥", "−12.5％", "≤1%",
    "RTX 5060", "NVIDIA GeForce RTX 4060 Laptop GPU", "Intel(R) Core(TM) i7-12700H",
    "AMD Ryzen 7 8845HS", "i9-14900K", "Radeon RX 7900 XTX",
    r"C:\Windows\System32", r"C:\Program Files\Yimu\test.exe", r"\\server\share\photo.jpg",
    "https://example.org/page/1",
])
def test_monitor_readouts_and_identifiers_are_language_independent(line):
    for source in LANGUAGES:
        pair = (source, "zh" if source != "zh" else "en")
        plan = classify(line, pair)
        assert plan.skip and not plan.parts
        assert plan.render(()) == line


@pytest.mark.parametrize("line,part,value,expected", [
    ("Memory 18.0 GB", "Memory", "内存", "内存 18.0 GB"),
    ("CPU Usage 56%", "CPU Usage", "CPU 使用率", "CPU 使用率 56%"),
    ("Download speed 36 MB/s", "Download speed", "下载速度", "下载速度 36 兆字节/秒"),
    ("Available 128.6 GB", "Available", "可用", "可用 128.6 GB"),
    ("Temperature: -3°C", "Temperature", "温度", "温度: -3°C"),
    ("Score: 1050", "Score", "分数", "分数: 1050"),
    ("Memory (8.4 GB)", "Memory", "内存", "内存 (8.4 GB)"),
    ("Time remaining 00:01:19", "Time remaining", "剩余时间", "剩余时间 00:01:19"),
    ("Network speed: 69 MB/s", "Network speed", "网速", "网速: 69 兆字节/秒"),
    ("Obtained Iron", "Iron", "铁", "获得了铁"),
    ("Obtained: Gold Ore!", "Gold Ore", "金矿石", "获得了金矿石！"),
])
def test_only_real_language_fragments_need_translation(line, part, value, expected):
    plan = classify(line, EN)
    assert not plan.skip and plan.parts == (part,)
    assert plan.render((value,)) == expected


def test_generic_colon_labels_preserve_language_pair_and_format():
    plan = classify("Mémoire : 7,6 GiB", ("fr", "de"))
    assert plan.parts == ("Mémoire",)
    assert plan.render(("Speicher",)) == "Speicher : 7,6 GiB"
    assert classify("内存8.7GB", ZH).render(("Memory",)) == "Memory 8.7GB"
    assert classify("Memory 5 GB", ("en", "ja")).render(("メモリ",)) == "メモリ 5 GB"


@pytest.mark.parametrize("line,expected", [
    ("50 hamburgers", "50个汉堡"), ("1 hamburger", "1个汉堡"),
    ("zero hamburgers", "0个汉堡"), ("You have 48 hamburgers.", "你有48个汉堡。"),
    ("I have forty-eight apples!", "我有48个苹果！"), ("fifty files", "50个文件"),
    ("One minute", "1分钟"), ("twenty five minutes", "25分钟"),
    ("Welcome, Jack", "欢迎，Jack"), ("Player A joined", "玩家 A 加入了游戏"),
    ("Player Alex2 left the game.", "玩家 Alex2 离开了游戏"),
    ("Downloading file B", "正在下载文件 B"),
    ("Downloading update-01.zip (80%)", "正在下载 update-01.zip (80%)"),
])
def test_known_english_counters_and_identifiers_need_no_model(line, expected):
    plan = classify(line, EN)
    assert not plan.skip and not plan.parts
    assert plan.render(()) == expected
    assert classify(line, ("en", "fr")) is None


@pytest.mark.parametrize("line,expected", [
    ("五十个汉堡", "50 hamburgers"), ("四十八个汉堡", "48 hamburgers"),
    ("六十个汉堡", "60 hamburgers"), ("一个汉堡", "1 hamburger"), ("零个汉堡", "0 hamburgers"),
    ("我有两百个苹果。", "I have 200 apples."), ("你有1个汉堡！", "You have 1 hamburger!"),
    ("十个文件夹", "10 folders"), ("一千零一十条消息", "1010 messages"),
    ("九千九百九十九秒", "9999 seconds"), ("１２分钟", "12 minutes"),
])
def test_chinese_counters_are_converted_with_english_inflection(line, expected):
    plan = classify(line, ZH)
    assert not plan.skip and not plan.parts
    assert plan.render(()) == expected
    assert classify(line, ("zh", "ja")) is None


@pytest.mark.parametrize("line", [
    "one", "One", "一", "五十", "一条河", "三四个汉堡", "一百二个汉堡", "不到五十个汉堡",
    "四十几分钟", "我没有一个汉堡", "一个汉堡也没有", "你有一个汉堡吗？",
    "CPU performance", "This drive has 20 GB", "About 50 hamburgers", "50 red apples",
    "5 MB left", "There are 18 MB left.", "Don't download 3 GB", "2 minutes ago",
    "Storage: 10 GB free", "Available at 10 o'clock", "X marks the spot", "20 players left",
    "Download failed: no space", "Downloading file failed", "1 hamburgers", "2 hamburger",
    "Player not joined", "Obtained Nothing", "Welcome, everyone", "3 MB of data",
    "Model X", "RTX 5060 is not available", "level 2 boss", "HP has increased by 100%",
    "https://example.com is unavailable", r"C:\temp\file.txt not found", "Item 42",
])
def test_ambiguous_or_unrecognised_text_falls_back_to_normal_translation(line):
    assert classify(line, EN) is None
    assert classify(line, ZH) is None


def test_history_uses_template_identity_and_cache_has_no_output_state():
    for pair, values in [
        (EN, ("1 hamburger", "50 hamburgers", "forty-eight hamburgers")),
        (EN, ("Memory 18 GB", "Memory 21.6 GB ( 6 GB )")),
        (ZH, ("五十个汉堡", "四十八个汉堡", "六十个汉堡")),
    ]:
        assert len({classify(s, pair).key for s in values}) == 1
    first = classify("Memory 18 GB", EN)
    assert first is classify("Memory 18 GB", EN)
    assert first.key != classify("Available 18 GB", EN).key
    assert first.render(("内存",)) != first.render(("内存容量",))
    with pytest.raises(FrozenInstanceError):
        first.skip = True
    with pytest.raises(ValueError):
        first.render(())
