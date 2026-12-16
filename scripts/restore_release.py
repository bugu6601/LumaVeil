"""Select a verified backup without overwriting the current build or preferences."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile


def current_release(root: Path) -> Path:
    marker = root / "dist/current.txt"
    name = marker.read_text("ascii").strip() if marker.is_file() else "Yimu"
    if not re.fullmatch(r"Yimu(?:-\d{8}-\d{6})?", name):
        raise ValueError("当前发布版本的路径无效。")
    return root / "dist" / name


def releases(root: Path) -> list[str]:
    backups = root / "backups"
    if not backups.is_dir():
        return []
    return sorted((folder.name for folder in backups.iterdir()
                   if re.fullmatch(r"\d{8}-\d{6}-[\w-]+", folder.name)
                   and not folder.is_junction() and not folder.is_symlink()
                   and (folder / "VERIFIED").is_file()
                   and (folder / "project/dist/Yimu/译幕.exe").is_file()), reverse=True)


def verify_release(root: Path, tag: str, on_progress=None) -> None:
    if tag == "latest":
        if not (current_release(root) / "译幕.exe").is_file():
            raise ValueError("没有找到当前版本的程序。")
        return
    if tag not in releases(root):
        raise ValueError("没有找到该备份，或备份尚未完成。")
    folder = root / "backups" / tag
    manifest = json.loads((folder / "sha256.json").read_text("utf-8"))
    prefix = "project/dist/Yimu/"
    if not isinstance(manifest, dict) or prefix + "译幕.exe" not in manifest:
        raise ValueError("备份的文件清单不完整。")
    expected = {k: v for k, v in manifest.items() if k.startswith(prefix)}
    total = len(expected)
    for path in (folder / prefix).rglob("*"):
        if not path.is_file():
            continue
        name = path.relative_to(folder).as_posix()
        if not path.resolve().is_relative_to(folder.resolve()):
            raise ValueError(f"文件位于备份目录之外。{name}")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected.pop(name, None):
                raise ValueError(f"备份校验失败。文件有变动。{name}")
        if on_progress:
            on_progress(total - len(expected), total)
    if expected:
        raise ValueError(f"该版本缺少 {len(expected)} 个文件。")


def select_release(root: Path, tag: str, on_progress=None) -> None:
    verify_release(root, tag, on_progress)
    folder = root / "backups"
    folder.mkdir(exist_ok=True)
    # FSO.OpenTextFile(..., -1) expects a UTF-16 file with a byte order mark.
    with NamedTemporaryFile(dir=folder, delete=False) as output:
        temp = Path(output.name)
        output.write(tag.encode("utf-16"))
    try:
        temp.replace(folder / "selected.txt")
    finally:
        temp.unlink(missing_ok=True)


def choose_version():
    from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox, QProgressDialog

    root = (Path(sys.executable).resolve().parent.parent.parent if getattr(sys, "frozen", False)
            else Path(__file__).resolve().parents[1])
    app = QApplication.instance() or QApplication([])
    title = "译幕 · 选择启动版本"
    try:
        if not (root / "启动译幕.vbs").is_file() or (root.parent / "VERIFIED").is_file():
            raise ValueError("请从项目根目录双击「恢复旧版.vbs」。")
        marker = root / "backups/selected.txt"
        active = marker.read_text("utf-16") if marker.is_file() else "latest"
        choices = ["当前最新版", *releases(root)]
        dialog = QInputDialog()
        dialog.setWindowTitle(title)
        dialog.setLabelText("选择下次双击「启动译幕」时使用的版本。\n所有版本和当前设置都会保留。")
        dialog.setComboBoxItems(choices)
        dialog.setTextValue(active if active in choices else choices[0])
        dialog.setOkButtonText("应用选择")
        dialog.setCancelButtonText("取消")
        if not dialog.exec():
            return
        choice = dialog.textValue()
        progress = QProgressDialog("正在校验程序文件，请稍候…", "", 0, 0)
        progress.setCancelButton(None)
        progress.setWindowTitle(title)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.show()
        app.processEvents()

        def update(done, total):
            progress.setMaximum(total)
            progress.setValue(done)
            app.processEvents()
            if progress.wasCanceled():
                raise InterruptedError("已取消。")

        try:
            select_release(root, "latest" if choice == choices[0] else choice, update)
        finally:
            progress.close()
    except (OSError, ValueError) as exc:
        QMessageBox.warning(None, title, f"切换失败，原有启动版本未改变。\n{exc}")
        return
    QMessageBox.information(None, title, "已保存。退出运行中的译幕后，双击「启动译幕.vbs」即可。")


if __name__ == "__main__":
    choose_version()
