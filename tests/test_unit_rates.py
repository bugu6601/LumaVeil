"""Offline transfer-rate formatting and boundaries for dynamic text."""
import pytest

from linguaglass.dynamic import classify, split_rate
from linguaglass.languages import DEFAULT_PAIR, LANGUAGES


@pytest.mark.parametrize("text,expected", [
    ("0.2 MB/秒", "0.2 兆字节/秒"),
    ("0.2 MB/秒 已用", "0.2 兆字节/秒 已用"),
    ("0.2 MB/s.", "0.2 兆字节/秒."),
    ("0.7 MB/s", "0.7 兆字节/秒"),
    ("０．２　ＭＢ／秒", "0.2 兆字节/秒"),
    ("0.2 M B / S", "0.2 兆字节/秒"),
    ("0.2MＢ∕s", "0.2 兆字节/秒"),
    ("每秒0.2MB", "0.2 兆字节/秒"),
    ("每 秒 0.2 MB/s", "0.2 兆字节/秒"),
    ("0.2MB 每秒", "0.2 兆字节/秒"),
    ("1,250.8 KiB/s", "1,250.8 二进制千字节/秒"),
    ("1\u202f024,6 MB/s", "1\u202f024,6 兆字节/秒"),
    ("1 MiB / 秒", "1 二进制兆字节/秒"),
    ("2 Mib/s", "2 二进制兆比特/秒"),
    ("3 mebibytes per second", "3 二进制兆字节/秒"),
    ("397 Mbps", "397 兆比特/秒"),
    ("8.4 Gbit/s", "8.4 吉比特/秒"),
    ("4 MBps", "4 兆字节/秒"),
    ("2 mb/s", "2 兆比特/秒"),
    ("1 kB/SEC", "1 千字节/秒"),
    ("3 KB/sec.", "3 千字节/秒."),
    ("50 kilobits per second", "50 千比特/秒"),
    ("125 BYTES per SECOND", "125 字节/秒"),
    ("125 bits/second", "125 比特/秒"),
    ("0 B/s", "0 字节/秒"),
    ("0 b/s", "0 比特/秒"),
    ("3 兆字节/s", "3 兆字节/秒"),
    ("0.4 MB/s (3.2 Mbps)", "0.4 兆字节/秒 (3.2 兆比特/秒)"),
    ("↓1.0 GB/s ↑2.5 MB/秒", "↓1.0 吉字节/秒 ↑2.5 兆字节/秒"),
    ("下载速度：0.2 MB/秒", "下载速度：0.2 兆字节/秒"),
    ("上传速度每秒 1.2 MB", "上传速度1.2 兆字节/秒"),
    ("MB/秒", "兆字节/秒"),
    ("MB/s", "兆字节/秒"),
    ("(MiB/s)", "(二进制兆字节/秒)"),
])
def test_english_rates_need_no_model(text, expected):
    plan = classify(text, DEFAULT_PAIR)
    assert not plan.skip and not plan.parts and plan.key.startswith(("rate:", "label:"))
    assert plan.render(()) == expected


@pytest.mark.parametrize("text", [
    "0.2 MB/秒", "0.7 MB/s", "1,250.8 KiB/s", "1\u202f024,6 MB/s", "(MiB/s)", "397 Mbps", "8.4 Gbit/s",
])
def test_other_directions_leave_numeric_readings_intact(text):
    for source in LANGUAGES:
        plan = classify(text, (source, "zh" if source not in ("zh", "en") else "ja"))
        assert plan.skip and not plan.parts and plan.render(()) == text


@pytest.mark.parametrize("text,expected", [
    ("Download speed 0.2 MB/秒", "网速 0.2 兆字节/秒"),
    ("Download speed 每秒 0.2 MB", "网速 0.2 兆字节/秒"),
    ("Download speed:0.2 MB/s", "网速:0.2 兆字节/秒"),
    ("Download speed0.2MB/s", "网速0.2 兆字节/秒"),
    ("Download speed：0.2 MiB/s", "网速：0.2 二进制兆字节/秒"),
])
def test_only_the_label_needs_a_glossary_or_model(text, expected):
    plan = classify(text, DEFAULT_PAIR)
    assert not plan.skip and plan.parts == ("Download speed",)
    assert plan.key == "label:download speed"
    assert plan.render(("网速",)) == expected


def test_rate_history_merges_values_but_not_different_labels_or_headers():
    keys = [classify(s, DEFAULT_PAIR).key for s in ("1 KB/s", "4.0 MB/秒", "2 Mbps")]
    assert len(set(keys)) == 1
    for template in ("{} MB/秒 已用", "{} MB/s.", "Download speed {} MB/s"):
        assert len({classify(template.format(n), DEFAULT_PAIR).key for n in ("0.2", "1.1", "24")}) == 1
    others = ("Download 4 MB/s", "Upload 4 MB/s", "MB/s")
    assert len(set(keys + [classify(s, DEFAULT_PAIR).key for s in others])) == 4


@pytest.mark.parametrize("text", [
    "18.0 MB", "20.6 GB (4.0 GB)", "3.89 GHz", "83％", "1.5 MiB", "42 bytes", "31 ms", "0.2 兆字节/秒",
])
def test_unchanged_readings_need_no_overlay(text):
    plan = classify(text, DEFAULT_PAIR)
    assert plan.skip and plan.render(()) == text


@pytest.mark.parametrize("prefix,reading,suffix,expected", [
    ("Limit to ", "0.2 MB/秒", " while gaming.", "0.2 兆字节/秒"),
    ("Up to ", "1 Gbit/s", ".", "1 吉比特/秒"),
    ("ﬁleＸ：", "０．２ ＭＢ／ｓ", " → done", "0.2 兆字节/秒"),
    ("当前", "每秒 0.2 MB", "，请等待。", "0.2 兆字节/秒"),
    ("", "1.25 MiB/s", " is insufficient.", "1.25 二进制兆字节/秒"),
])
def test_single_rate_extraction_preserves_surrounding_text(prefix, reading, suffix, expected):
    text = prefix + reading + suffix
    assert split_rate(text) == (prefix, expected, suffix)
    assert classify(text, DEFAULT_PAIR) is None


@pytest.mark.parametrize("text", [
    "20.6 GB (4.0 GB)", "Only MB/s here", "5 MB/session", "10 MB/speed", "30 MB/suffix",
    "99 MB/squared", "Use 4 MB/s²", "0.2 MB/s.exe", "0.2MB/s/file", "3 Mbps_extra",
    "device0.2MB/s", "v2.3 MB/s", "1e-3 MB/s", "2 MB/s and 5 MB/s", "3 Mbps vs 4 MB/s",
    "https://example.org/2MB/s", r"C:\rates\3MB/s", "1 MB/month", "15 MB", "2 TB total",
    "7" * 1990 + " MB/s", " " * 1990 + "MB/s", "x" * 2000 + " 1 MB/s",
])
def test_split_rate_rejects_identifiers_ambiguous_units_and_multiple_values(text):
    assert split_rate(text) is None
