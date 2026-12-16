"""Small fixture distributions only. These tests never read the user's release or preferences."""
import hashlib
import json
import os
from pathlib import Path
import zipfile

import pytest

from linguaglass import transfer


FILES = {
    "译幕.exe": b"app",
    "_internal/transfer/启动译幕.exe": b"launcher",
    "_internal/transfer/使用说明.txt": "请双击启动译幕.exe".encode(),
    "_internal/翻译 引擎.dll": b"dependency",
    "_internal/models/m2m100/model.bin": bytes(range(256)) * 120,
    "_internal/assets/test.svg": b"test button",
    "_internal/assets/settings.svg": b"settings button",
    "LICENSE": b"GPL-3.0",
    "THIRD_PARTY_LICENSES/component/LICENSE.txt": b"license",
    **{name: code.encode() for code, name in transfer.LEXICON_FILES.items()},
    **{name: key.encode() for key, name in transfer.BUILTIN_FILES.items()},
    **{name: b"notice" for name in transfer.LEXICON_NOTICES},
}
MODEL = "_internal/models/m2m100/model.bin"


@pytest.fixture
def release(tmp_path):
    root = tmp_path / "中文 路径" / "程序"
    for name, data in FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


@pytest.fixture
def installed(release):
    transfer.write_manifest(release)
    return release


def assert_progress(values):
    assert values[0] == 0 and values[-1] == 100
    assert all(type(v) is int for v in values)
    assert values == sorted(set(values))


def test_manifest_contains_only_portable_file_metadata(installed):
    data = json.loads((installed / "transfer.json").read_text("utf-8"))
    expected = {name: {"size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
                for name, content in FILES.items()}
    assert data == {"version": 1, "files": expected}
    assert transfer.read_manifest(installed) == expected
    for full in (False, True):
        progress = []
        transfer.check_files(installed, full=full, progress=progress.append)
        assert_progress(progress)


def test_build_cannot_recertify_a_changed_installation(installed):
    manifest = installed / "transfer.json"
    original = manifest.read_bytes()
    (installed / "译幕.exe").write_bytes(b"new")
    with pytest.raises(transfer.TransferError, match="已有发布清单"):
        transfer.write_manifest(installed)
    assert manifest.read_bytes() == original


def test_source_changed_between_stat_and_copy_is_rejected(installed, monkeypatch):
    original = transfer._regular_file

    def change(root, name):
        path, size = original(root, name)
        if name == MODEL:
            path.write_bytes(b"truncated")
        return path, size

    monkeypatch.setattr(transfer, "_regular_file", change)
    target = installed.parent / "existing.zip"
    target.write_bytes(b"previous")
    with pytest.raises(transfer.TransferError, match="读取过程中"):
        transfer.create_transfer(installed, target)
    assert target.read_bytes() == b"previous" and not list(target.parent.glob("*.part"))


@pytest.mark.parametrize("name", ["backups/a.zip", "tests/test_release.py", "preferences.json",
                                  "_internal/backup/secret.dll", "_internal/settings.ini",
                                  "_internal/日志/翻译.log", "_internal/transfer/hidden.exe",
                                  "_internal/lexicons/personal.json", "_internal/lexicons/zz.json",
                                  "_internal/lexicons/other/en.json", "_internal/lexicons/extra.dll",
                                  "THIRD_PARTY_LICENSES/module/__pycache__/LICENSE.pyc"])
def test_unclean_build_is_rejected(release, name):
    path = release / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"private")
    with pytest.raises(transfer.TransferError) as exc:
        transfer.write_manifest(release)
    assert exc.value.path == name and not (release / "transfer.json").exists()


def test_transfer_ignores_later_files_and_the_extracted_copy_can_transfer_again(installed, monkeypatch):
    for name in ("backups/copy.zip", "_internal/another.dll", "settings.ini", "logs/log.txt"):
        path = installed / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"never pack this")
    monkeypatch.setattr(transfer, "_CHUNK", 311)
    transfer.check_files(installed, full=True)
    target = installed.parent / "译幕 第一次.zip"
    target.write_bytes(b"old package")
    progress = []
    transfer.create_transfer(installed, target, progress=progress.append)
    assert_progress(progress)
    assert len(progress) > 80  # A large model contributes many updates, not a single file tick.
    base = "译幕 AB版/"
    expected = {base + "程序/" + name: value for name, value in FILES.items()}
    expected[base + "程序/transfer.json"] = (installed / "transfer.json").read_bytes()
    for leaf in ("启动译幕.exe", "使用说明.txt"):
        expected[base + leaf] = FILES["_internal/transfer/" + leaf]
    with zipfile.ZipFile(target) as archive:
        assert archive.testzip() is None
        assert len(archive.namelist()) == len(expected)
        assert {n: archive.read(n) for n in archive.namelist()} == expected
        archive.extractall(installed.parent)
    restored = installed.parent / base / "程序"
    transfer.check_files(restored, full=True)
    new = installed.parent / "译幕 再次搬运.zip"
    transfer.create_transfer(restored, new)
    with zipfile.ZipFile(new) as archive:
        assert {n: archive.read(n) for n in archive.namelist()} == expected


@pytest.mark.parametrize("change", ["missing", "truncated", "same_size"])
def test_corrupt_model_is_identified_without_overwriting_old_package(installed, change):
    model = installed / MODEL
    if change == "missing":
        model.unlink()
    elif change == "truncated":
        model.write_bytes(b"bad")
    else:
        model.write_bytes(b"x" * len(FILES[MODEL]))
        transfer.check_files(installed)  # The quick check deliberately does not hash.
    with pytest.raises(transfer.TransferError, match="重新解压") as exc:
        transfer.check_files(installed, full=change == "same_size")
    assert exc.value.path == MODEL and MODEL in str(exc.value)
    target = installed.parent / "original.zip"
    target.write_bytes(b"old")
    with pytest.raises(transfer.TransferError, match="重新解压"):
        transfer.create_transfer(installed, target)
    assert target.read_bytes() == b"old" and not list(target.parent.glob("*.part"))


@pytest.mark.parametrize("name", ["../secret.dll", "_internal/../secret.dll", "_internal/./bad.dll",
                                  "/etc/data.dll", "C:/a.dll", r"_internal\bad.dll",
                                  "_internal/x.dll:stream.dll", "_internal/NUL.dll",
                                  "_internal/backups/private.dll", "_internal//bad.dll", "preferences.json",
                                  "_internal/\x00file.dll", "_internal/bad./x.dll",
                                  "_internal/\ud800.dll"])
def test_modified_manifest_cannot_add_unsafe_paths(installed, name):
    path = installed / "transfer.json"
    manifest = json.loads(path.read_text("utf-8"))
    manifest["files"][name] = manifest["files"]["译幕.exe"]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(transfer.TransferError):
        transfer.create_transfer(installed, installed.parent / "unsafe.zip")
    assert not (installed.parent / "unsafe.zip").exists()


@pytest.mark.parametrize("fault", ["syntax", "missing", "size", "digest", "unexpected",
                                    "duplicate", "case", "launcher", "lexicon"])
def test_broken_metadata_is_rejected(installed, fault):
    path = installed / "transfer.json"
    manifest = json.loads(path.read_text("utf-8"))
    files = manifest["files"]
    if fault == "size":
        files[MODEL]["size"] = True
    if fault == "digest":
        files[MODEL]["sha256"] = "xyz"
    if fault == "unexpected":
        manifest["local_settings"] = "private"
    if fault == "case":
        files[MODEL.upper()] = files[MODEL]
    if fault == "launcher":
        del files["_internal/transfer/启动译幕.exe"]
    if fault == "lexicon":
        del files["_internal/lexicons/en.json"]
    text = json.dumps(manifest)
    if fault == "duplicate":
        text = '{"version": 1, ' + text[1:]
    path.write_text("{" if fault == "syntax" else text, encoding="utf-8")
    if fault == "missing":
        path.unlink()
    with pytest.raises(transfer.TransferError, match="重新解压"):
        transfer.check_files(installed)


def test_linked_model_directory_is_not_followed(installed):
    models = installed / "_internal/models"
    moved = installed.parent / "outside"
    models.rename(moved)
    try:
        models.symlink_to(moved, target_is_directory=True)
    except OSError:
        pytest.skip("This host cannot create directory links")
    with pytest.raises(transfer.TransferError, match="链接"):
        transfer.check_files(installed)


@pytest.mark.parametrize("threshold", [0, 20, 75, 99])
def test_cancel_during_writing_or_crc_keeps_the_previous_package(installed, monkeypatch, threshold):
    monkeypatch.setattr(transfer, "_CHUNK", 311)
    target = installed.parent / "original.zip"
    target.write_bytes(b"previous")
    progress = [0]
    with pytest.raises(InterruptedError, match="取消"):
        transfer.create_transfer(installed, target, progress.append, lambda: progress[-1] >= threshold)
    assert progress[-1] < 100 and target.read_bytes() == b"previous"
    assert not list(target.parent.glob("*.part"))


def test_bad_zip_crc_blocks_publication(installed, monkeypatch):
    target = installed.parent / "original.zip"
    target.write_bytes(b"keep")
    original = zipfile.ZipFile.infolist

    def corrupt_crc(archive):
        items = original(archive)
        if archive.mode == "r":
            items[0].CRC ^= 1
        return items

    monkeypatch.setattr(zipfile.ZipFile, "infolist", corrupt_crc)
    with pytest.raises(RuntimeError, match="CRC"):
        transfer.create_transfer(installed, target)
    assert target.read_bytes() == b"keep" and not list(target.parent.glob("*.part"))


def test_failed_atomic_replace_cleans_up_only_the_temp_file(installed, monkeypatch):
    target = installed.parent / "original.zip"
    target.write_bytes(b"previous")

    def locked(source, destination):
        assert Path(source).parent == target.parent and destination == target
        raise PermissionError("locked")

    monkeypatch.setattr(os, "replace", locked)
    with pytest.raises(RuntimeError, match="占用"):
        transfer.create_transfer(installed, target)
    assert target.read_bytes() == b"previous" and not list(target.parent.glob("*.part"))


def test_cannot_overwrite_program_files(installed):
    with pytest.raises(ValueError):
        transfer.create_transfer(installed, installed / "_internal/base_library.zip")
    with pytest.raises(ValueError):
        transfer.create_transfer(installed, installed.parent / "启动译幕.exe")
