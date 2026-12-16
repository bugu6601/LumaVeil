"""Manage optional offline models and lexicons without changing transfer.json."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import stat
import zipfile
import zlib

from . import transfer
from .languages import DEFAULT_PAIR, LANGUAGES


MODEL_PACKS = {"multi": "多语言翻译", "ko": "韩语识别", "eslav": "俄语和乌克兰语识别"}
LEXICON_PACKS = {"lex_" + code: name + "扩展词库" for code, name in LANGUAGES.items()}
BUILTIN_PACKS = {"daily": "日常词库", "game": "游戏词库"}
DICTIONARIES = frozenset((*BUILTIN_PACKS, *LEXICON_PACKS))
PACKS = {**MODEL_PACKS, **BUILTIN_PACKS, **LEXICON_PACKS}
SLIM_REMOVALS = frozenset(PACKS).difference(BUILTIN_PACKS, ("lex_" + code for code in DEFAULT_PAIR))
STATE = "removed-packs.txt"
_STAGE = ".yimu-changing-packs"
# Never derive a deletion path from a UI value, ZIP member or manifest entry.
# The dedicated English -> Chinese engines, shared OCR and licenses stay installed.
_FILES = {
    "multi": tuple("_internal/models/m2m100/" + name for name in (
        "config.json", "model.bin", "sentencepiece.bpe.model", "shared_vocabulary.json")),
    "ko": ("_internal/models/ocr/korean_PP-OCRv5_rec_mobile.onnx",),
    "eslav": ("_internal/models/ocr/eslav_PP-OCRv5_rec_mobile.onnx",),
    **{key: (name,) for key, name in transfer.BUILTIN_FILES.items()},
    **{"lex_" + code: (name,) for code, name in transfer.LEXICON_FILES.items()},
}


def _keys(keys):
    keys = frozenset((keys,) if isinstance(keys, str) else keys)
    if not keys.issubset(_FILES):
        raise ValueError("请选择有效的可选语言包。")
    return keys


def _file_identity(root, name):
    path, _ = transfer._regular_file(root, name)
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _paths(keys, manifest):
    names = [name for key in sorted(keys) for name in _FILES[key]]
    for name in names:
        if name not in manifest:
            raise transfer.TransferError(name, "完整清单缺少语言包文件")
    return names


def encode_state(keys):
    return "".join(key + "\n" for key in sorted(keys)).encode("ascii")


def _check_destination(root, name, *, create=False):
    """A slim ZIP can legitimately omit now-empty directories. Reject links."""
    path = root
    for part in name.split("/")[:-1]:
        path = path / part
        if create:
            path.mkdir(exist_ok=True)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        if (not stat.S_ISDIR(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise transfer.TransferError(name, "语言包路径含链接或无效目录")
    try:
        (root / name).lstat()
    except FileNotFoundError:
        return
    raise transfer.TransferError(name, "已卸载的文件仍存在，不能覆盖")


def missing_packs(root: Path | None) -> frozenset[str]:
    """Fast read for the language controls. Absent files alone never signify removal."""
    if root is None:
        return frozenset()
    try:
        (root / STATE).lstat()
    except FileNotFoundError:
        return frozenset()
    path, size = transfer._regular_file(root, STATE)
    if not 0 < size <= len(encode_state(PACKS)):
        raise transfer.TransferError(STATE, "语言包记录大小无效")
    raw = path.read_bytes()
    try:
        keys = _keys(raw.decode("ascii").splitlines())
    except ValueError:
        keys = frozenset()
    if not keys or raw != encode_state(keys):
        raise transfer.TransferError(STATE, "语言包记录无效")
    for key in keys:
        for name in _FILES[key]:
            _check_destination(root, name)
    return keys


def pack_sizes(root: Path | None) -> dict[str, int]:
    if root is None:
        folder = Path(__file__).resolve().parents[1]
        def size(name):
            path = folder / name.removeprefix("_internal/")
            return path.stat().st_size if path.is_file() else 0
    else:
        manifest = transfer.read_manifest(root)
        def size(name):
            return manifest.get(name, {}).get("size", 0)
    return {key: sum(map(size, names)) for key, names in _FILES.items()}


def selected_files(root, manifest, omit_packs=()):
    """Return files that ship and the small removal record to carry with them."""
    if os.path.lexists(root / _STAGE):
        raise transfer.TransferError(_STAGE, "语言包正在变更，请稍后重试。若上次操作意外中断")
    missing = missing_packs(root) | _keys(omit_packs)
    skip = set(_paths(missing, manifest))
    return {k: v for k, v in manifest.items() if k not in skip}, encode_state(missing)


def active_files(root: Path) -> dict:
    return selected_files(root, transfer.read_manifest(root))[0]


def _allowed_root(root):
    if root is None:
        raise ValueError("请在已解压的发行版中管理语言包。")
    root = Path(root).absolute()
    resolved = root.resolve(strict=True)
    if (root.is_symlink() or root.is_junction()
            or any(part.casefold() in ("backups", "备份") for part in resolved.parts)
            or (resolved / "linguaglass").is_dir() or (resolved / "main.py").is_file()):
        raise ValueError("不能修改源码、链接或历史备份中的语言包。请在独立发行版中操作。")
    transfer._regular_file(resolved, "译幕.exe")
    return resolved


@contextmanager
def _staging(root):
    # mkdir is also an inter-process lock. Never use or clean an existing stage.
    stage = root / _STAGE
    try:
        stage.mkdir()
    except FileExistsError:
        raise RuntimeError("另一个语言包操作尚未完成，请稍后重试。") from None
    moved = []
    staged_names = {STATE, *(Path(n).name for names in _FILES.values() for n in names)}
    keep = False
    try:
        yield stage, moved
    except BaseException:
        # Reverse only renames made by this transaction. If Windows refuses
        # rollback, keep the staged originals rather than deleting them.
        keep = True
        for src, dst in reversed(moved):
            if os.path.lexists(src):
                raise RuntimeError("原文件正在使用，已保留临时文件。请重新解压完整包。")
            dst.rename(src)
        keep = False
        raise
    finally:
        if not keep:
            for path in stage.iterdir():
                if path.name in staged_names:
                    path.unlink()
            stage.rmdir()


def _read_archive(archive, name, item, target, advance):
    # A previous portable ZIP can supply the same resource. Only the current
    # installation's manifest defines the expected size and SHA-256.
    folders = (transfer._FOLDER, "译幕 P版/", "译幕 Q版/", "译幕 R版/", "译幕 S版/", "译幕 T版/",
               "译幕 U版/", "译幕 V版/", "译幕 W版/", "译幕 X版/", "译幕 Y版/", "译幕 Z版/", "译幕 AA版/")
    paths = {folder + "程序/" + name for folder in folders}
    paths.add("Yimu/" + name)
    matches = [info for info in archive.infolist() if info.filename in paths]
    if len(matches) != 1 or matches[0].file_size != item["size"]:
        raise ValueError("所选文件缺少对应资源或版本不匹配，请使用 AB 版完整包或离线语言包。")
    digest = hashlib.sha256()
    total = 0
    with archive.open(matches[0]) as source, target.open("xb") as dest:
        while chunk := source.read(transfer._CHUNK):
            total += len(chunk)
            if total > item["size"]:
                raise ValueError("资源大小超出清单记录，恢复已取消。")
            digest.update(chunk)
            dest.write(chunk)
            advance(len(chunk))
    if total != item["size"] or digest.hexdigest() != item["sha256"]:
        raise ValueError("资源未通过 SHA-256 校验，请使用匹配的 AB 版完整包或离线语言包。")


def _change(root, keys, archive, progress):
    root = _allowed_root(root)
    keys = _keys(keys)
    if not keys:
        raise ValueError("请至少选择一个语言包。")
    with _staging(root) as (stage, moved):
        manifest = transfer.read_manifest(root)
        missing = missing_packs(root)
        if (keys & missing if archive is None else keys - missing):
            raise ValueError("语言包状态已变化，请刷新后重新选择。")
        names = _paths(keys, manifest)
        advance = transfer._Progress(sum(manifest[n]["size"] for n in names), progress)
        checked = {}
        # Verify all selected resources before moving even the first original.
        for name in names:
            if archive is None:
                checked[name] = _file_identity(root, name)
                transfer._inspect(root, name, manifest[name], advance=advance)
            else:
                _read_archive(archive, name, manifest[name], stage / Path(name).name, advance)
        remaining = missing ^ keys
        if remaining:
            with (stage / STATE).open("xb") as f:
                f.write(encode_state(remaining))
        for name in names:
            temporary = stage / Path(name).name
            if archive is None:
                if _file_identity(root, name) != checked[name]:
                    raise transfer.TransferError(name, "语言包在校验期间发生变化，已取消删除")
                src, dst = root / name, temporary
            else:
                _check_destination(root, name, create=True)
                src, dst = temporary, root / name
            src.rename(dst)
            moved.append((src, dst))
        # Commit last. On failure the previous state still describes the files.
        if remaining:
            os.replace(stage / STATE, root / STATE)
        else:
            (root / STATE).unlink()
    if progress:
        progress(100)


def remove_packs(root: Path, keys, progress=None):
    """Remove only matching, hash-verified optional files from this installation."""
    _change(root, keys, None, progress)


def restore_packs(root: Path, keys, zip_path: Path, progress=None):
    """Read only selected, manifest-verified resources from an offline ZIP."""
    try:
        with zipfile.ZipFile(zip_path) as archive:
            _change(root, keys, archive, progress)
    except (zipfile.BadZipFile, EOFError, zlib.error):
        raise ValueError("无法校验语言包，请使用 AB 版完整包或离线语言包。") from None
