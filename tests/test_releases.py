"""Never switch the real installation or write to a user's backup in tests."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from scripts.restore_release import current_release, select_release, verify_release
from scripts.snapshot import project_files, snapshot, verify


def test_version_is_consistent_in_both_launchers_and_transfer_instructions():
    from linguaglass import __version__, transfer

    scripts = Path(__file__).resolve().parents[1] / "scripts"
    guide = (scripts / "transfer_guide.txt").read_text("utf-8-sig")
    product, title, _ = guide.splitlines()[0].split("　", 2)
    assert transfer._FOLDER == product.removesuffix(" 版") + "版/"
    assert f"「{transfer._FOLDER.rstrip('/')}」" in guide
    for name in ("SingleLauncher.cs", "TransferLauncher.cs"):
        launcher = (scripts / name).read_text("utf-8-sig")
        assert f'AssemblyProduct("{product}")' in launcher
        assert f'AssemblyVersion("{__version__}.0")' in launcher
        assert title in launcher


def test_backup_keeps_legacy_packages_until_each_replacement_exists(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    old = dist / "译幕-AA-多语词库完整版-Windows-x64.zip"
    new = dist / "译幕-AB-多语词库完整版-Windows-x64.zip"
    resources = dist / "译幕-AA-可选语言资源.zip"
    old.touch()
    resources.touch()
    assert set(project_files(tmp_path)) == {old, resources}
    new.touch()
    assert set(project_files(tmp_path)) == {new, resources}


@pytest.mark.parametrize("motion,legacy,opt_in", [
    (None, False, None), ("auto", True, False), ("on", False, True), ("off", True, True),
])
def test_versioned_build_and_backup_launcher(tmp_path, monkeypatch, motion, legacy, opt_in):
    from PySide6 import QtCore
    settings = QtCore.QSettings(str(tmp_path / "own.ini"), QtCore.QSettings.IniFormat)
    settings.setValue("performance/groups", '{"mode":"manual","groups":[2,1]}')
    settings.setValue("regions/test", '{"width": 768}')
    scenes = '[{"name":"游戏预设","enabled":true}]'
    settings.setValue("ui/scenes", scenes)
    settings.setValue("ui/glass", legacy)
    if opt_in is not None:
        settings.setValue("ui/glass_opt_in", opt_in)
    if motion is not None:
        settings.setValue("ui/glass_motion", motion)
    monkeypatch.setattr(QtCore, "QSettings", lambda *_: settings)
    app = tmp_path / "dist/Yimu-20261212-010203"
    app.mkdir(parents=True)
    (app / "译幕.exe").write_bytes(b"initial")
    archive = tmp_path / "dist/译幕-AB-多语词库完整版-Windows-x64.zip"
    archive.write_bytes(b"release")
    (tmp_path / "dist/current.txt").write_text(app.name + "\n", encoding="ascii")
    (tmp_path / "main.py").touch()
    (tmp_path / "linguaglass").mkdir()
    (tmp_path / "linguaglass/pipeline.py").touch()
    assert current_release(tmp_path) == app
    folder = snapshot(tmp_path, "before-test")
    verify(folder)
    assert (folder / "project/dist" / archive.name).read_bytes() == b"release"
    if os.name == "nt":
        prefs = json.loads((folder / "preferences.json").read_text("utf8"))
        assert "performance/groups" in prefs and "regions/test" in prefs
        assert prefs["ui/scenes"] == scenes and prefs["ui/glass"] is legacy
        if opt_in is None:
            assert "ui/glass_opt_in" not in prefs
        else:
            assert prefs["ui/glass_opt_in"] is opt_in
        if motion is None:
            assert "ui/glass_motion" not in prefs
        else:
            assert prefs["ui/glass_motion"] == motion
    backup_exe = folder / "project/dist/Yimu/译幕.exe"
    assert backup_exe.read_bytes() == b"initial"
    (app / "译幕.exe").write_bytes(b"updated")
    marker = tmp_path / "backups/selected.txt"
    launcher = tmp_path / "启动译幕.vbs"
    shutil.copy2(Path(__file__).resolve().parents[1] / launcher.name, launcher)

    def check_target(path):
        if os.name == "nt":
            raw = subprocess.check_output(["cscript.exe", "//Nologo", str(launcher),
                                           "--print-target"], creationflags=subprocess.CREATE_NO_WINDOW,
                                          stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
            assert raw.strip() == str(path).encode("mbcs", errors="replace")

    check_target(app / "译幕.exe")
    select_release(tmp_path, folder.name)
    assert marker.read_text("utf-16") == folder.name
    check_target(backup_exe)
    select_release(tmp_path, "latest")
    check_target(app / "译幕.exe")
    backup_exe.write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="校验失败"):
        select_release(tmp_path, folder.name)
    assert marker.read_text("utf-16") == "latest"
    with pytest.raises(ValueError):
        verify_release(tmp_path, "../other")


def test_release_path_rejects_external_folder(tmp_path):
    assert current_release(tmp_path) == tmp_path / "dist/Yimu"
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist/current.txt").write_text("../project", encoding="ascii")
    with pytest.raises(ValueError):
        current_release(tmp_path)
