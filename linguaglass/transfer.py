"""Build and verify a relocatable Windows distribution using only the standard library."""
from __future__ import annotations

import hashlib
import json
import ntpath
import os
from pathlib import Path
import re
import stat
import tempfile
import zipfile
import zlib

from .languages import LANGUAGES

_MANIFEST = "transfer.json"
_FOLDER = "译幕 AB版/"
_OUTER = ("_internal/transfer/启动译幕.exe", "_internal/transfer/使用说明.txt")
LEXICON_FILES = {code: f"_internal/lexicons/{code}.json" for code in LANGUAGES}
BUILTIN_FILES = {key: f"_internal/lexicons/{key}.json" for key in ("daily", "game")}
LEXICON_NOTICES = tuple("_internal/lexicons/notices/" + name for name in (
    "sources.json", "CHROMIUM-LICENSE.txt", "cldr-annotations-full-LICENSE.txt",
    "cldr-localenames-full-LICENSE.txt", "cldr-numbers-full-LICENSE.txt",
))
# The full manifest includes every lexicon even in a custom or slim ZIP.
_REQUIRED = ("译幕.exe", *_OUTER, *LEXICON_FILES.values(), *BUILTIN_FILES.values(), *LEXICON_NOTICES)
_CHUNK = 2 * 1024 * 1024
_BLOCKED = {"backups", "backup", "logs", "log", "tests", "test", "preferences", "settings",
            "__pycache__", ".pytest_cache", ".venv", ".git", "备份", "日志", "偏好", "测试"}


class TransferError(RuntimeError):
    def __init__(self, path, reason):
        self.path = path
        super().__init__(f"{path}：{reason}。请重新解压完整的译幕 AB 版压缩包。")


def _validate_name(name):
    """Validate Windows names even if the build tools run on another OS."""
    if (not isinstance(name, str) or not name or "\\" in name or ":" in name
            or ntpath.isreserved(name) or re.search(r"[\ud800-\udfff]", name)
            or any(part in ("", ".", "..") for part in name.split("/"))):
        raise TransferError(_MANIFEST, "清单中包含不安全的文件路径")
    parts = name.split("/")
    top, leaf = parts[0], parts[-1].lower()
    if name in (*_REQUIRED, "README.md", "THIRD_PARTY.md", "LICENSE"):
        return
    if (top not in ("_internal", "THIRD_PARTY_LICENSES") or len(parts) < 2
            or any(part.lower() in _BLOCKED for part in parts[:-1])
            or (top == "_internal" and parts[1].casefold() == "lexicons")
            or name.startswith("_internal/transfer/")):
        raise TransferError(name, "不是可分发的程序文件")
    # Only ship runtime data. In particular, settings.svg and test.svg are
    # genuine toolbar icons. Numeric libraries also have DLLs named *tests*.
    notice = (leaf.startswith(("license", "licence", "copying", "notice", "authors", "thirdpartynotices"))
              or leaf.endswith("_license.txt"))
    if top == "THIRD_PARTY_LICENSES":
        allowed = notice or leaf in ("components.json", "model_licenses.md", "__init__.py", "_spdx.py")
    else:
        allowed = (leaf.endswith((".dll", ".pyd", ".qm", ".svg", ".ico", ".png", ".onnx",
                                  ".bin", ".model", ".pem", ".typed", ".pyi"))
                   or name == "_internal/base_library.zip"
                   or (parts[1] == "cv2" and leaf.endswith(".py"))
                   or (parts[1] == "rapidocr" and leaf.endswith((".yaml", ".gitkeep")))
                   or (parts[1] == "models" and leaf in {"config.json", "metadata.json", "readme.md",
                                                         "shared_vocabulary.json", "download-manifest.json"})
                   or leaf in {"delvewheel", "installer", "metadata", "record", "requested", "wheel",
                               "entry_points.txt", "top_level.txt", "lorem ipsum.txt", "copying", "licence"}
                   or notice)
    if (not allowed or leaf.endswith((".pyc", ".bak", ".log", ".ini", ".tmp", ".db"))
            or (leaf.rsplit(".", 1)[0] in _BLOCKED and leaf not in ("test.svg", "settings.svg"))):
        raise TransferError(name, "不应随程序分发此文件")


def _regular_file(root, name):
    """Check every component. A directory junction can redirect an ordinary file."""
    path = root
    try:
        for part in name.split("/"):
            path = path / part
            info = path.lstat()
            if (stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise TransferError(name, "不能通过链接读取程序文件")
    except OSError:
        raise TransferError(name, "文件缺失或无法访问") from None
    if not stat.S_ISREG(info.st_mode):
        raise TransferError(name, "需要普通文件")
    return path, info.st_size


def _inspect(root, name, expected=None, *, full=True, advance=None, output=None):
    path, size = _regular_file(root, name)
    if expected is not None and size != expected["size"]:
        raise TransferError(name, "文件大小与清单不符")
    if not full:
        advance(size)
        return
    digest = hashlib.sha256()
    consumed = 0
    try:
        with path.open("rb") as source:
            while chunk := source.read(_CHUNK):
                consumed += len(chunk)
                if consumed > size:
                    raise TransferError(name, "读取过程中大小发生变化")
                digest.update(chunk)
                if output is not None:
                    output.write(chunk)
                if advance:
                    advance(len(chunk))
    except InterruptedError:
        raise
    except OSError:
        if output is not None:
            raise
        raise TransferError(name, "无法读取文件") from None
    if consumed != size:
        raise TransferError(name, "读取过程中大小发生变化")
    record = {"size": size, "sha256": digest.hexdigest()}
    if expected is not None and record != expected:
        raise TransferError(name, "SHA-256 校验失败，文件已发生变化")
    return record


def _encode(files):
    return json.dumps({"version": 1, "files": files}, ensure_ascii=False, sort_keys=True,
                      indent=2).encode("utf-8")


def _validate_files(files):
    if not isinstance(files, dict) or len({key.casefold() for key in files}) != len(files):
        raise TransferError(_MANIFEST, "文件清单无效或路径重复")
    for name, item in files.items():
        _validate_name(name)
        if (not isinstance(item, dict) or set(item) != {"size", "sha256"}
                or type(item["size"]) is not int or item["size"] < 0
                or not isinstance(item["sha256"], str)
                or not re.fullmatch("[a-f0-9]{64}", item["sha256"])):
            raise TransferError(name, "清单中的大小或校验值无效")
    for name in _REQUIRED:
        if name not in files:
            raise TransferError(name, "清单缺少必要的程序文件")


def write_manifest(root: Path) -> None:
    """Run once on a clean PyInstaller folder, never on a user's installation."""
    if (root / _MANIFEST).exists():
        raise TransferError(_MANIFEST, "已有发布清单，请在全新的构建目录中制作")
    files = {}
    for folder, dirs, names in root.walk(on_error=_walk_error):
        for directory in dirs:
            path = folder / directory
            if path.is_symlink() or path.is_junction():
                raise TransferError(path.relative_to(root).as_posix(), "发布目录中不能有链接")
        for leaf in names:
            name = (folder / leaf).relative_to(root).as_posix()
            _validate_name(name)
            files[name] = _inspect(root, name)
    _validate_files(files)
    with (root / _MANIFEST).open("xb") as dest:
        dest.write(_encode(files))


def _walk_error(error):
    raise TransferError(_MANIFEST, "无法枚举发布目录") from error


def _no_duplicates(items):
    result = dict(items)
    if len(result) != len(items):
        raise TransferError(_MANIFEST, "清单包含重复条目")
    return result


def read_manifest(root: Path) -> dict:
    path, size = _regular_file(root, _MANIFEST)
    if size > 4 * 1024 * 1024:
        raise TransferError(_MANIFEST, "清单过大")
    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicates)
    except (OSError, ValueError, RecursionError):
        raise TransferError(_MANIFEST, "清单损坏或无法读取") from None
    if (not isinstance(data, dict) or set(data) != {"version", "files"}
            or type(data["version"]) is not int or data["version"] != 1):
        raise TransferError(_MANIFEST, "不支持此清单格式")
    _validate_files(data["files"])
    return data["files"]


class _Progress:
    def __init__(self, total, progress, cancelled=None):
        self.total = max(total, 1)
        self.progress = progress
        self.cancelled = cancelled
        self.done = 0
        self.last = -1
        self(0)

    def __call__(self, count):
        self.done += count
        percent = min(99, self.done * 100 // self.total)
        if self.progress and percent != self.last:
            self.progress(percent)
            self.last = percent
        if self.cancelled and self.cancelled():
            raise InterruptedError("已取消制作搬运包。")


def check_files(root: Path, *, full=False, progress=None) -> None:
    """Quick check verifies all sizes. Full check additionally hashes every byte."""
    from .packs import active_files
    files = active_files(root)
    advance = _Progress(sum(item["size"] for item in files.values()), progress)
    for name, expected in files.items():
        _inspect(root, name, expected, full=full, advance=advance)
    if progress:
        progress(100)


def _write_zip(stream, root, files, manifest, advance, state):
    from .packs import STATE
    # The two entry files are also kept under 程序 so this copy can be moved again.
    entries = {_FOLDER + name.split("/")[-1]: name for name in _OUTER}
    entries.update({_FOLDER + "程序/" + name: name for name in files})
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for destination, name in entries.items():
            advance(0)
            with archive.open(destination, "w", force_zip64=files[name]["size"] >= 2**31) as output:
                _inspect(root, name, files[name], advance=advance, output=output)
        metadata = {_FOLDER + "程序/" + _MANIFEST: manifest}
        if state:
            metadata[_FOLDER + "程序/" + STATE] = state
        for filename, content in metadata.items():
            archive.writestr(filename, content)
            advance(len(content))

    # Reading to EOF checks the CRC of each entry. Chunked reads let the user
    # cancel during verification even when a single model is hundreds of MB.
    with zipfile.ZipFile(stream, "r") as archive:
        if archive.namelist() != [*entries, *metadata]:
            raise zipfile.BadZipFile("搬运包文件列表不完整")
        for item in archive.infolist():
            with archive.open(item) as source:
                while chunk := source.read(_CHUNK):
                    advance(len(chunk))


def create_transfer(root: Path, target: Path, progress=None, cancelled=None, *, omit_packs=()) -> None:
    """Publish only after source hashes and all ZIP CRCs pass. Never scan user files."""
    from .packs import selected_files
    if cancelled and cancelled():
        raise InterruptedError("已取消制作搬运包。")
    if (target.suffix.lower() != ".zip" or target.is_symlink()
            or target.resolve().is_relative_to(root.resolve())):
        raise ValueError("请在程序目录之外选择一个 .zip 文件。")
    all_files = read_manifest(root)
    manifest = _encode(all_files)
    files, state = selected_files(root, all_files, omit_packs)
    size = sum(item["size"] for item in files.values()) + len(manifest) + len(state)
    size += sum(files[name]["size"] for name in _OUTER)
    advance = _Progress(2 * size, progress, cancelled)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".yimu-", suffix=".part",
                                         delete=False) as stream:
            temp = Path(stream.name)
            _write_zip(stream, root, files, manifest, advance, state)
        advance(0)
        os.replace(temp, target)
        temp = None
    except InterruptedError:
        raise
    except (zipfile.BadZipFile, EOFError, zlib.error):
        raise RuntimeError("搬运包 CRC 校验失败，原文件未替换。请重新制作。") from None
    except OSError:
        raise RuntimeError("读写搬运包失败，请检查剩余空间、文件占用和目录权限。") from None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    if progress:
        progress(100)
