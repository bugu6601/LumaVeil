"""Create a verified independent copy of the current source, models and release."""
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys

if __package__:
    from .restore_release import current_release
else:
    from restore_release import current_release


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def project_files(root):
    for path in root.iterdir():
        if path.is_file() and (path.suffix.lower() in {
                ".md", ".ps1", ".py", ".vbs", ".spec", ".bat", ".toml", ".cmd"
        } or path.name in (".gitignore", "pytest.ini") or path.match("requirements*.txt")):
            yield path
    for folder in ("linguaglass", "assets", "scripts", "tests", "models", "lexicons", current_release(root)):
        for path in (root / folder).rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                yield path
    for filename in ("译幕-Windows-x64.zip", "译幕.exe"):
        archive = root / "dist" / filename
        if archive.is_file():
            yield archive
    # An upgrade may still have AA archives until the first AB packaging run.
    for suffix in ("多语词库完整版-Windows-x64.zip", "英译中精简版-Windows-x64.zip",
                   "可选语言资源.zip", "仅词库-23种语言.zip"):
        for version in ("AB", "AA"):
            archive = root / "dist" / f"译幕-{version}-{suffix}"
            if archive.is_file():
                yield archive
                break


def verify(folder):
    manifest = json.loads((folder / "sha256.json").read_text("utf-8"))
    for name, expected in manifest.items():
        path = (folder / name).resolve()
        if not path.is_relative_to(folder.resolve()) or digest(path) != expected:
            raise RuntimeError(f"Backup verification failed: {name}")
    print(f"Verified {len(manifest)} files in {folder}")


def snapshot(root, label):
    if not re.fullmatch(r"[\w-]+", label):
        raise ValueError("Use letters, digits, underscores or hyphens in the label")
    files = sorted(project_files(root))
    if root / "main.py" not in files or root / "linguaglass/pipeline.py" not in files:
        raise RuntimeError("Source not found")
    destination = root / "backups" / (datetime.now().strftime("%Y%m%d-%H%M%S-") + label)
    destination.mkdir(parents=True, exist_ok=False)
    print(destination, flush=True)
    hashes = {}
    active = current_release(root)
    for src in files:
        # Use the same canonical path in every backup, independent of the
        # release directory name or an older process still running on disk.
        relative = (Path("dist/Yimu") / src.relative_to(active)
                    if src.is_relative_to(active) else src.relative_to(root))
        path = destination / "project" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, path)
        hashes[path.relative_to(destination).as_posix()] = digest(src)
    if sys.platform == "win32":
        from PySide6.QtCore import QSettings
        settings = QSettings("LinguaGlass", "LinguaGlass")
        keys = ("glossary/v1", "glossary/v2", "theme", "ui/sidebar_collapsed", "ui/scenes",
                "placement", "font_size", "match_font", "translation/context",
                "device", "devices/ocr", "devices/translate",
                "language/source", "language/target", "interval_ms", "performance/mode",
                "performance/threads", "performance/groups", "performance/results")
        keys += tuple(k for k in settings.allKeys() if k.startswith(("regions/", "video/")))
        values = {k: settings.value(k) for k in keys if settings.contains(k)}
        # Preserve independent choices for the legacy and opt-in releases.
        for key in ("ui/glass", "ui/glass_opt_in"):
            if settings.contains(key):
                values[key] = settings.value(key, type=bool)
        if settings.contains("ui/glass_motion"):
            values["ui/glass_motion"] = settings.value("ui/glass_motion", type=str)
        prefs = destination / "preferences.json"
        prefs.write_text(json.dumps(values, ensure_ascii=False, indent=2), "utf-8")
        hashes[prefs.name] = digest(prefs)
    (destination / "sha256.json").write_text(json.dumps(hashes, ensure_ascii=False, indent=2), "utf-8")
    verify(destination)
    (destination / "VERIFIED").write_text(datetime.now().isoformat(), "ascii")
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("label", nargs="?", default="before-change")
    parser.add_argument("--verify", type=Path)
    args = parser.parse_args()
    if args.verify:
        verify(args.verify)
    else:
        snapshot(Path(__file__).resolve().parents[1], args.label)
