"""Exercise only tiny generated release folders under tmp_path."""
import json
import os
from pathlib import Path
import zipfile

import pytest

from linguaglass import packs, preflight, transfer
from linguaglass.languages import LANGUAGES


KEEP = {
    "译幕.exe": b"app",
    "_internal/transfer/启动译幕.exe": b"launcher",
    "_internal/transfer/使用说明.txt": b"guide",
    "_internal/models/m2m100/LICENSE": b"license",
    "_internal/models/translate-en_zh/model/model.bin": b"en-to-zh",
    "_internal/models/directml/decoder.onnx": b"engine",
    "_internal/rapidocr/models/shared.onnx": b"shared",
    **{name: b"notice" for name in transfer.LEXICON_NOTICES},
}
OPTIONAL = {name: name.encode() * 40 for files in packs._FILES.values() for name in files}
for name in transfer.BUILTIN_FILES.values():
    OPTIONAL[name] = (Path(__file__).parents[1] / name.removeprefix("_internal/")).read_bytes()
for code, name in transfer.LEXICON_FILES.items():
    OPTIONAL[name] = json.dumps({"version": 1, "language": code, "terms": {"demo": f"Example {code}"}}).encode()
ALL = {**KEEP, **OPTIONAL}


@pytest.fixture
def root(tmp_path):
    root = tmp_path / "译幕 发行版" / "程序"
    for name, data in ALL.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    transfer.write_manifest(root)
    return root


def check(root, missing):
    assert packs.missing_packs(root) == frozenset(missing)
    ignored = {name for key in missing for name in packs._FILES[key]}
    for name, data in ALL.items():
        if name in ignored:
            assert not (root / name).exists()
        else:
            assert (root / name).read_bytes() == data
    assert not (root / packs._STAGE).exists()
    assert set(packs.active_files(root)) == set(ALL) - ignored
    transfer.check_files(root, full=True)
    assert preflight.check_release(root, None)["status"] == "ok"


def offline_zip(target, payload=OPTIONAL):
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in payload.items():
            archive.writestr("Yimu/" + name, data)
        archive.writestr("Yimu/../../outside.txt", "unrelated")
        archive.writestr("Yimu/译幕.exe", "must not overwrite")
    return target


def test_one_lexicon_per_language_and_distinct_slim_configuration():
    assert len(packs.LEXICON_PACKS) == len(LANGUAGES) == 23
    assert set(packs.PACKS) - packs.SLIM_REMOVALS == {"lex_en", "lex_zh", "daily", "game"}
    for code in LANGUAGES:
        assert packs._FILES["lex_" + code] == (f"_internal/lexicons/{code}.json",)


@pytest.mark.parametrize("selection", [{"daily"}, {"game"}, packs.DICTIONARIES, {"multi"}, {"ko"}, {"eslav"}, {"lex_ko"}, {"lex_en"},
                                       {"multi", "ko"}, {"lex_ru", "lex_uk", "eslav"}, set(packs.PACKS)])
def test_remove_and_restore_only_selected_resources(root, tmp_path, selection):
    full = tmp_path / "完整.zip"
    transfer.create_transfer(root, full)
    sizes = packs.pack_sizes(root)
    manifest = (root / "transfer.json").read_bytes()
    assert sizes == {k: sum(len(OPTIONAL[name]) for name in names) for k, names in packs._FILES.items()}
    progress = []
    packs.remove_packs(root, selection, progress.append)
    assert progress[0] == 0 and progress == sorted(set(progress)) and progress[-1] == 100
    check(root, selection)
    assert packs.pack_sizes(root) == sizes
    assert (root / "transfer.json").read_bytes() == manifest
    progress.clear()
    packs.restore_packs(root, selection, full, progress.append)
    check(root, set())
    assert progress[0] == 0 and progress == sorted(set(progress)) and progress[-1] == 100
    assert not (root / packs.STATE).exists()
    assert (root / "transfer.json").read_bytes() == manifest


def test_slim_copy_is_autonomous_and_can_be_extended(root, tmp_path):
    target = tmp_path / "仅英译中.zip"
    progress = []
    transfer.create_transfer(root, target, progress.append, omit_packs=packs.SLIM_REMOVALS)
    assert progress[0] == 0 and progress[-1] == 100
    check(root, set())
    with zipfile.ZipFile(target) as archive:
        assert archive.testzip() is None
        prefix = "译幕 AB版/程序/"
        assert archive.read(prefix + packs.STATE) == packs.encode_state(packs.SLIM_REMOVALS)
        assert {name for name in OPTIONAL if prefix + name in archive.namelist()} == {
            "_internal/lexicons/en.json", "_internal/lexicons/zh.json", *transfer.BUILTIN_FILES.values()}
        archive.extractall(tmp_path)
    slim = tmp_path / "译幕 AB版" / "程序"
    check(slim, packs.SLIM_REMOVALS)
    second = tmp_path / "二次.zip"
    transfer.create_transfer(slim, second)
    with zipfile.ZipFile(second) as archive, zipfile.ZipFile(target) as reference:
        assert {n: archive.read(n) for n in archive.namelist()} == {
            n: reference.read(n) for n in reference.namelist()}
    with pytest.raises(ValueError):
        packs.restore_packs(slim, {"multi"}, target)
    check(slim, packs.SLIM_REMOVALS)
    offline = offline_zip(tmp_path / "补充包.zip")
    packs.restore_packs(slim, {"lex_ja"}, offline)
    check(slim, packs.SLIM_REMOVALS - {"lex_ja"})
    packs.restore_packs(slim, {"multi"}, offline)
    check(slim, packs.SLIM_REMOVALS - {"lex_ja", "multi"})
    packs.restore_packs(slim, packs.missing_packs(slim), offline)
    check(slim, set())
    assert not (tmp_path / "outside.txt").exists()


@pytest.mark.parametrize("version", ["P", "Q", "R", "S", "T", "U", "V", "W", "X", "Y", "Z", "AA"])
def test_prior_transfer_only_restores_unique_current_resource(root, tmp_path, version):
    name = packs._FILES["lex_ja"][0]
    key = {"lex_ja"}
    resource = OPTIONAL[name]
    package = tmp_path / "previous.zip"
    member = f"译幕 {version}版/程序/{name}"
    packs.remove_packs(root, key)
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(member, b"x" * len(resource))
    with pytest.raises(ValueError, match="SHA-256"):
        packs.restore_packs(root, key, package)
    check(root, key)
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(member, resource)
        archive.writestr(transfer._FOLDER + "程序/" + name, resource)
    with pytest.raises(ValueError, match="版本不匹配"):
        packs.restore_packs(root, key, package)
    check(root, key)
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(member, resource)
    packs.restore_packs(root, key, package)
    check(root, set())


def test_embedded_zip_is_never_executed(root, tmp_path):
    src = offline_zip(tmp_path / "资源.zip")
    bundled = tmp_path / "模拟单文件.exe"
    bundled.write_bytes(b"untrusted prefix" + src.read_bytes() + b"suffix")
    packs.remove_packs(root, packs.PACKS)
    packs.restore_packs(root, packs.PACKS, bundled)
    check(root, set())


def test_restore_checks_exact_sha_and_rollback_after_multiple_files(root, tmp_path):
    name = packs._FILES["multi"][-1]
    damaged = offline_zip(tmp_path / "bad.zip", {**OPTIONAL, name: b"x" * len(OPTIONAL[name])})
    packs.remove_packs(root, packs.PACKS)
    with pytest.raises(ValueError, match="SHA-256"):
        packs.restore_packs(root, packs.PACKS, damaged)
    check(root, packs.PACKS)


def test_modified_model_and_foreign_files_never_get_deleted(root):
    path = root / packs._FILES["multi"][-1]
    changed = b"x" * path.stat().st_size
    path.write_bytes(changed)
    other = path.parent / "my-model.bin"
    other.write_bytes(b"private")
    with pytest.raises(transfer.TransferError, match="SHA-256"):
        packs.remove_packs(root, packs.PACKS)
    assert path.read_bytes() == changed and other.read_bytes() == b"private"
    assert not (root / packs.STATE).exists()
    path.write_bytes(OPTIONAL[packs._FILES["multi"][-1]])
    packs.remove_packs(root, {"multi"})
    check(root, {"multi"})
    assert other.read_bytes() == b"private"


def test_file_replaced_between_verification_and_removal_is_preserved(root):
    target = root / packs._FILES["eslav"][0]

    def change(value):
        if value == 99:
            target.write_bytes(b"replaced")

    with pytest.raises(transfer.TransferError, match="校验期间"):
        packs.remove_packs(root, packs.PACKS, change)
    assert target.read_bytes() == b"replaced"
    assert not (root / packs.STATE).exists() and not (root / packs._STAGE).exists()


def test_preflight_and_cache_never_confuse_damage_with_removal(root, tmp_path):
    cache = tmp_path / "cache.txt"
    preflight.check_release(root, None, cache)
    original = cache.read_bytes()
    packs.remove_packs(root, {"ko"})
    first = preflight.check_release(root, None, cache)
    assert "SHA-256" in first["message"] and cache.read_bytes() != original
    assert "SHA-256" not in preflight.check_release(root, None, cache)["message"]
    (root / packs._FILES["eslav"][0]).unlink()
    with pytest.raises(transfer.TransferError, match="缺失"):
        preflight.check_release(root, None, cache)


def test_accidental_lexicon_loss_is_not_an_uninstall(root, tmp_path):
    name = packs._FILES["lex_ja"][0]
    (root / name).unlink()
    assert "lex_ja" not in packs.missing_packs(root)
    with pytest.raises(transfer.TransferError, match="缺失"):
        preflight.check_release(root, None)
    with pytest.raises(transfer.TransferError, match="缺失"):
        transfer.create_transfer(root, tmp_path / "incomplete.zip")


def test_bad_lexicon_cannot_replace_its_neighbour_or_personal_files(root, tmp_path):
    selected = {"lex_en", "lex_zh"}
    packs.remove_packs(root, selected)
    name = packs._FILES["lex_zh"][0]
    tampered = {**OPTIONAL, name: b"?" * len(OPTIONAL[name])}
    local = (root / name).with_name("personal.json")
    local.write_bytes(b"mine")
    with pytest.raises(ValueError, match="SHA-256"):
        packs.restore_packs(root, selected, offline_zip(tmp_path / "wrong.zip", tampered))
    check(root, selected)
    assert local.read_bytes() == b"mine"


@pytest.mark.parametrize("record", [b"", b"invalid\n", b"ko\nko\n", b"../settings.ini", b"\xff", b"x" * 1000,
                                    b"ko\n", b"lex_de\n", b"lex_xx\n", b"lex_en\nlex_en\n", b"lex_fr\nlex_en\n"])
def test_bad_or_forged_record_is_rejected(root, record):
    (root / packs.STATE).write_bytes(record)
    with pytest.raises(transfer.TransferError):
        transfer.check_files(root)
    assert all((root / name).read_bytes() == data for name, data in ALL.items())


def test_linked_model_parent_cannot_remove_or_restore_elsewhere(root, tmp_path):
    folder = root / "_internal/models"
    moved = tmp_path / "outside"
    folder.rename(moved)
    try:
        folder.symlink_to(moved, target_is_directory=True)
    except OSError:
        pytest.skip("Host cannot create links")
    with pytest.raises(transfer.TransferError, match="链接"):
        packs.remove_packs(root, packs.PACKS)
    folder.unlink()
    moved.rename(folder)
    packs.remove_packs(root, packs.PACKS)
    folder.rename(moved)
    folder.symlink_to(moved, target_is_directory=True)
    with pytest.raises(transfer.TransferError, match="链接"):
        packs.restore_packs(root, packs.PACKS, offline_zip(tmp_path / "offline.zip"))


@pytest.mark.parametrize("restore", [True, False])
def test_rename_failure_rolls_back_previous_changes(root, tmp_path, monkeypatch, restore):
    original = Path.rename
    counter = []
    if restore:
        packs.remove_packs(root, packs.PACKS)
    def rename(path, target):
        counter.append(target)
        if len(counter) == 3:
            raise PermissionError("held by model runtime")
        return original(path, target)
    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(PermissionError):
        if restore:
            packs.restore_packs(root, packs.PACKS, offline_zip(tmp_path / "offline.zip"))
        else:
            packs.remove_packs(root, packs.PACKS)
    check(root, packs.PACKS if restore else set())


def test_failed_publish_restores_all_models(root, monkeypatch):
    def fail(*args):
        raise PermissionError
    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(PermissionError):
        packs.remove_packs(root, packs.PACKS)
    check(root, set())


def test_concurrent_operation_cannot_change_read_or_clean_other_stage(root, tmp_path):
    foreign = root / packs._STAGE
    foreign.mkdir()
    (foreign / "model.bin").write_bytes(b"other process")
    with pytest.raises(RuntimeError):
        packs.remove_packs(root, packs.PACKS)
    with pytest.raises(transfer.TransferError):
        transfer.create_transfer(root, tmp_path / "out.zip")
    assert (foreign / "model.bin").read_bytes() == b"other process"


def test_source_and_backup_may_not_be_modified(root, tmp_path):
    with pytest.raises(ValueError):
        packs.remove_packs(None, {"multi"})
    assert packs.missing_packs(None) == frozenset()
    (root / "main.py").touch()
    with pytest.raises(ValueError):
        packs.remove_packs(root, {"multi"})
    (root / "main.py").unlink()
    backup = tmp_path / "backups" / "project"
    backup.parent.mkdir()
    root.rename(backup)
    with pytest.raises(ValueError):
        packs.remove_packs(backup, {"multi"})
    check(backup, set())


@pytest.mark.parametrize("selection", [set(), {"ko", "other"}, {"../../private"}])
def test_invalid_selection_cannot_change_models(root, selection):
    with pytest.raises(ValueError):
        packs.remove_packs(root, selection)
    check(root, set())


def test_reexport_no_vocabulary_keeps_the_models_and_no_recovery_copy(root, tmp_path):
    packs.remove_packs(root, packs.DICTIONARIES)
    check(root, packs.DICTIONARIES)
    assert set(packs.PACKS) - packs.missing_packs(root) == set(packs.MODEL_PACKS)
    dest = tmp_path / "clean.zip"
    transfer.create_transfer(root, dest)
    prefix = transfer._FOLDER + "程序/"
    with zipfile.ZipFile(dest) as archive:
        assert archive.read(prefix + packs.STATE) == packs.encode_state(packs.DICTIONARIES)
        assert not any(prefix + path in archive.namelist()
                       for key in packs.DICTIONARIES for path in packs._FILES[key])
        assert all(archive.read(prefix + path) == OPTIONAL[path]
                   for key in packs.MODEL_PACKS for path in packs._FILES[key])
        assert {entry.removeprefix(prefix) for entry in archive.namelist()
                if entry.startswith(prefix + "_internal/lexicons/")} == set(transfer.LEXICON_NOTICES)
        archive.extractall(tmp_path / "next")
    copied = tmp_path / "next" / prefix
    check(copied, packs.DICTIONARIES)
    with pytest.raises(ValueError, match="缺少对应资源"):
        packs.restore_packs(copied, {"daily"}, dest)
    check(copied, packs.DICTIONARIES)
