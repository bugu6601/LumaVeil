"""Optional, small restore-only archive, with the exact installed resource paths and notices."""
from hashlib import file_digest
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from linguaglass import transfer, packs
from linguaglass.lexicons import ActiveLexicon
from scripts.restore_release import current_release


def main():
    release = current_release(ROOT)
    archive = ROOT / "dist/译幕-AB-仅词库-23种语言.zip"
    manifest = transfer.read_manifest(release)
    keys = set(packs.DICTIONARIES)
    required = [*transfer.LEXICON_FILES.values(), *transfer.BUILTIN_FILES.values(), *transfer.LEXICON_NOTICES, "THIRD_PARTY.md"]
    assert all(n in manifest for n in required) and len(keys) == 25
    with ZipFile(archive, "x", compression=ZIP_DEFLATED, compresslevel=6) as z:
        for n in required:
            z.write(release / n, "Yimu/" + n)
        z.writestr("使用说明.txt", (
            "译幕 AB 版 · 日常、游戏及 23 种语言的扩展词库\r\n\r\n"
            "本文件仅用于离线恢复词库，不能单独运行，不需要解压。\r\n"
            "请先暂停翻译，在「词库管理 → 语言资源」中找到需要的词库，"
            "选「恢复」并选择此 ZIP。原文和译文的词库都要保留。\r\n"
            "此包不含翻译和识别模型。精简版要增加翻译方向，请选用完整的可选语言资源包。\r\n"
            "来源和许可证见 Yimu/THIRD_PARTY.md 及 Yimu/_internal/lexicons/notices/。\r\n"
        ).encode("utf-8-sig"))
    with ZipFile(archive) as z:
        for n in required:
            with z.open("Yimu/" + n) as f:
                assert file_digest(f, "sha256").hexdigest() == manifest[n]["sha256"]
    # No real installation is changed. Only the optional resources are restored
    # into a disposable skeleton. The local manifest controls every file.
    with TemporaryDirectory() as tmp:
        install = Path(tmp)
        (install / "译幕.exe").write_bytes(b"test")
        (install / "transfer.json").write_bytes((release / "transfer.json").read_bytes())
        (install / packs.STATE).write_bytes(packs.encode_state(keys))
        packs.restore_packs(install, keys, archive)
        assert not packs.missing_packs(install)
        bank = ActiveLexicon(install)
        assert bank.select(("ja", "zh"), set())["こんにちは"] == "你好"
        packs.remove_packs(install, {"lex_ja"})
        assert not bank.select(("ja", "zh"), packs.missing_packs(install))
        packs.restore_packs(install, {"lex_ja"}, archive)
        assert bank.select(("ja", "zh"), set())["こんにちは"] == "你好"
    print(archive, archive.stat().st_size, "verified")


if __name__ == "__main__":
    main()

