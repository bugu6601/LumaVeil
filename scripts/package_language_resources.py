"""Build an English-to-Chinese-only ZIP and the matching offline resource add-on."""
from __future__ import annotations
from hashlib import file_digest
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.restore_release import current_release
from linguaglass import packs, transfer


def main():
    build = current_release(ROOT)
    slim = ROOT / "dist/译幕-AB-英译中精简版-Windows-x64.zip"
    resources = ROOT / "dist/译幕-AB-可选语言资源.zip"
    if (slim.exists() or resources.exists() or packs.missing_packs(build)
            or "译幕 AB 版" not in (build / "README.md").read_text("utf8")):
        raise ValueError("Use a fresh complete AB release and versioned output paths")
    manifest = transfer.read_manifest(build)
    files = [name for names in packs._FILES.values() for name in names]
    files.extend(transfer.LEXICON_NOTICES)
    files.extend(n for n in manifest if n in ("_internal/models/m2m100/LICENSE", "THIRD_PARTY.md")
                 or n.startswith("THIRD_PARTY_LICENSES/"))
    with NamedTemporaryFile(dir=resources.parent, delete=False, suffix=".part") as temp:
        path = Path(temp.name)
    try:
        with ZipFile(path, mode="w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
            for name in sorted(files):
                archive.write(build / name, "Yimu/" + name)
            archive.writestr("使用说明.txt", ("译幕 AB 版 · 可选语言资源\r\n\r\n"
                "包含可选翻译与识别模型、日常与游戏词库、23 种语言的扩展词库。无需解压，不能单独启动。\r\n"
                "在程序「词库管理 → 语言资源」选择恢复，选中本 ZIP 即可。"
                "可单独恢复词库，也可以恢复全部资源。\r\n"
                "使用扩展词条时，请同时安装原文和译文的词库。\r\n").encode("utf-8-sig"))
        with ZipFile(path) as archive:
            for name in files:
                with archive.open("Yimu/" + name) as source:
                    if file_digest(source, "sha256").hexdigest() != manifest[name]["sha256"]:
                        raise ValueError("Checksum mismatch: " + name)
        path.rename(resources)
    finally:
        path.unlink(missing_ok=True)
    print(resources, resources.stat().st_size, flush=True)
    transfer.create_transfer(build, slim, omit_packs=packs.SLIM_REMOVALS)
    print(slim, slim.stat().st_size)


if __name__ == "__main__":
    main()
