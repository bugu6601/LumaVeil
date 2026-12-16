"""Create an offline Windows developer kit and a smaller AI reading ZIP. No personal profiles."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import os
import re
import sys
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "交接包"
CORE = (
    "AGENTS.md", "AI_HANDOFF.md", "00-接手说明.md", "README.md", "RESTORE.md",
    "PLAN.md", "THIRD_PARTY.md", "VALIDATION.md", "main.py", "setup.ps1",
    "build.ps1", "LinguaGlass.spec", "pytest.ini", ".gitignore", "启动译幕.vbs",
    "恢复旧版.vbs", "requirements.txt", "requirements-dev.txt", "requirements-lock.txt",
)
COMMANDS = {
    "01-初始化开发环境.cmd": "init", "02-运行修改后的源码.cmd": "run",
    "03-运行自动测试.cmd": "test", "04-构建文件夹版.cmd": "build",
    "05-校验原始交接包.cmd": "verify",
}


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def command(action):
    text = """@echo off
setlocal
pushd "%~dp0" || exit /b 1
if not exist "offline\\python313\\python.exe" (
  echo Please extract the entire offline developer ZIP into a writable local folder.
  pause
  exit /b 1
)
"offline\\python313\\python.exe" -I -B -X utf8 scripts\\devkit.py TASK
set "code=%errorlevel%"
popd
if /I not "%~1"=="--no-pause" pause
exit /b %code%
"""
    return text.replace("TASK", action).replace("\n", "\r\n").encode("ascii")


def tree(directory, excluded=()):
    if not directory.is_dir() or directory.is_symlink() or directory.is_junction():
        raise ValueError(f"Expected an ordinary directory: {directory}")
    for parent, dirs, children in directory.walk():
        dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", ".pytest_cache", ".git", *excluded))
        for name in dirs:
            node = parent / name
            if node.is_junction() or node.is_symlink():
                raise ValueError(node)
        for name in sorted(children):
            p = parent / name
            if p.is_symlink() or not p.is_file():
                raise ValueError(p)
            if p.suffix not in (".pyc", ".pyo"):
                yield p


def sources():
    files = {name: ROOT / name for name in CORE}
    for folder, exts in {
        "linguaglass": {".py"}, "tests": {".py"},
        "scripts": {".py", ".tsv", ".cs", ".txt"}, "assets": {".svg", ".png", ".ico"},
        "lexicons": {".json", ".txt"},
    }.items():
        for p in tree(ROOT / folder):
            if p.suffix in exts:
                files[p.relative_to(ROOT).as_posix()] = p
    public = ROOT / "scripts/public_repo"
    if public.is_dir():
        folders = [public]
    elif (ROOT / ".github").is_dir():
        folders = [ROOT / ".github", ROOT / "docs"]
        for name in ("AGENTS.md", "AI_HANDOFF.md", "00-接手说明.md", "RESTORE.md",
                     "PLAN.md", "VALIDATION.md"):
            if not files[name].is_file():
                files.pop(name)
        for name in ("CHANGELOG.md", "LICENSE", "SECURITY.md", "CONTRIBUTING.md", ".gitattributes"):
            files[name] = ROOT / name
    else:
        folders = []
    for folder in folders:
        for p in tree(folder):
            if (p.suffix in (".md", ".yml", ".yaml", ".png", ".lock", ".args")
                    or p.name in ("LICENSE", ".gitattributes")):
                files[p.relative_to(ROOT).as_posix()] = p
    return files


def add_python(files, base, wheels):
    if not (base / "python313.dll").is_file():
        raise ValueError("Expected CPython 3.13 x64")
    prefix = "offline/python313/"
    for name in ("python.exe", "pythonw.exe", "python3.dll", "python313.dll",
                 "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
        files[prefix + name] = base / name
    for folder in ("DLLs", "Lib", "include", "libs", "tcl"):
        for f in tree(base / folder, excluded=("site-packages", "test", "tests")):
            if f.name in ("usercustomize.py", "sitecustomize.py") or f.suffix in (".pth", ".pyc", ".log"):
                continue
            files[prefix + f.relative_to(base).as_posix()] = f
    items = {}
    for wheel in wheels.glob("*.whl"):
        name, version, *_ = wheel.name.split("-")
        key = name.lower().replace("_", "-") + "==" + version
        if key in items:
            raise ValueError("Multiple wheels for " + key)
        items[key] = wheel
    pins = [s.strip() for s in (ROOT / "requirements-lock.txt").read_text("utf-8-sig").splitlines()
            if s.strip() and not s.startswith("#")]
    for dest, packages in [("pip.lock", ["pip==26.2.2"]), ("packages.lock", pins)]:
        result = []
        for package in packages:
            wheel = items[package.lower().replace("_", "-")]
            files["offline/wheels/" + wheel.name] = wheel
            result.append(f"{package} --hash=sha256:{digest(wheel)}\n")
        files["offline/" + dest] = "".join(result).encode("ascii")


def add_resources(files):
    # Include the current complete runtime by its immutable allowlist.
    # Never glob the rest of dist or the machine-specific development cache.
    name = (ROOT / "dist/current.txt").read_text("ascii").strip()
    if not re.fullmatch(r"Yimu-\d{8}-\d{6}", name):
        raise ValueError(name)
    runtime = ROOT / "dist" / name
    manifest = json.loads((runtime / "transfer.json").read_text("utf8"))["files"]
    files["dist/current.txt"] = ROOT / "dist/current.txt"
    files[f"dist/{name}/transfer.json"] = runtime / "transfer.json"
    for member, expected in manifest.items():
        rel = PurePosixPath(member)
        p = runtime / rel
        if (not p.resolve().is_relative_to(runtime.resolve()) or "\\" in member
                or rel.is_absolute() or ".." in rel.parts or digest(p) != expected["sha256"]):
            raise ValueError(f"Missing or changed runtime file. Rebuild before exporting: {member}")
        files[f"dist/{name}/{member}"] = p
    for file in tree(ROOT / "models"):
        key = file.relative_to(ROOT).as_posix()
        if "_internal/" + key not in manifest or digest(file) != manifest["_internal/" + key]["sha256"]:
            raise ValueError("Rebuild to sync model " + key)
        files[key] = file
    for key in files:
        if key.startswith(("lexicons/", "assets/")) and (
                "_internal/" + key not in manifest or digest(files[key]) != manifest["_internal/" + key]["sha256"]):
            raise ValueError("Rebuild to sync " + key)
    lex = ROOT / "build/lexicon-input"
    hashes = json.loads((ROOT / "lexicons/notices/sources.json").read_text("utf8"))["source_sha256"]
    for filename, expected in hashes.items():
        if not (lex / filename).resolve().is_relative_to(lex.resolve()) or digest(lex / filename) != expected:
            raise ValueError(filename)
    for file in tree(lex):
        if file.name in hashes or file.name == "CHROMIUM-LICENSE" or (
                file.name.startswith("cldr-") and file.suffix == ".json"):
            files[file.relative_to(ROOT).as_posix()] = file
    files.update({filename: command(task) for filename, task in COMMANDS.items()})
    return name


def _safe_key(key):
    path = PurePosixPath(key)
    return (bool(path.parts) and not path.is_absolute() and path.as_posix() == key
            and ".." not in path.parts and not any(c in key for c in "\\:\0"))


class DeflateCache:
    """Read raw DEFLATE streams from an earlier, trusted offline handoff."""

    def __init__(self, old):
        self.old = old
        self.copied = 0
        self.members = {}
        index = old.getinfo("Yimu/HANDOFF.json")
        if index.file_size > 32 * 1024 * 1024 or index.flag_bits & 1:
            raise ValueError("Unsupported cache index")
        data = json.loads(old.read(index))
        if not isinstance(data, dict) or data.get("edition") != "offline" or not isinstance(data.get("files"), dict):
            raise ValueError("Expected an offline handoff")
        for key, sha in data["files"].items():
            if not _safe_key(key) or not isinstance(sha, str):
                continue
            member = old.NameToInfo.get("Yimu/" + key)
            if (member and member.compress_type == zipfile.ZIP_DEFLATED
                    and not member.flag_bits & ~0x808):  # UTF-8, optional data descriptor
                self.members[sha, member.file_size] = member

    def copy(self, out, path, name, sha):
        source = self.members.get((sha, path.stat().st_size))
        if source is None:
            return False
        # Use only a raw stream. Never transplant paths, flags, extra fields,
        # offsets or timestamps. ZipFile.open validates and skips the local
        # header (including ZIP64 extras), leaving the file at the payload.
        info = zipfile.ZipInfo.from_file(path, name)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.CRC, info.compress_size = source.CRC, source.compress_size
        info.header_offset = out.start_dir
        with self.old.open(source):
            out.fp.seek(info.header_offset)
            out.fp.write(info.FileHeader())
            left = info.compress_size
            while left:
                block = self.old.fp.read(min(left, 1024 * 1024))
                if not block:
                    raise zipfile.BadZipFile("Truncated cached stream")
                out.fp.write(block)
                left -= len(block)
        # zipfile has no raw-write API. Register this fresh record in the
        # seekable writer and let zipfile emit the central directory and ZIP64.
        out.start_dir = out.fp.tell()
        out.filelist.append(info)
        out.NameToInfo[info.filename] = info
        self.copied += 1
        return True


def _write_and_check(stream, files, edition, release, cache=None):
    checksums = {}
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED, compresslevel=1, allowZip64=True) as out:
        for key, entry in files.items():
            if not _safe_key(key) or key == "HANDOFF.json" or key in checksums:
                raise ValueError(key)
            name = "Yimu/" + key
            if isinstance(entry, bytes):
                checksums[key] = hashlib.sha256(entry).hexdigest()
                out.writestr(name, entry)
            else:
                if not entry.is_file() or entry.is_symlink():
                    raise ValueError(entry)
                checksums[key] = digest(entry)
                mode = zipfile.ZIP_STORED if entry.suffix in (".whl", ".tgz", ".zip", ".png") else zipfile.ZIP_DEFLATED
                if cache and mode == zipfile.ZIP_DEFLATED and cache.copy(out, entry, name, checksums[key]):
                    continue
                out.write(entry, name, compress_type=mode)
        index = json.dumps(dict(edition=edition, release=release, files=checksums),
                           indent=2, ensure_ascii=False).encode("utf8")
        out.writestr("Yimu/HANDOFF.json", index)
    with zipfile.ZipFile(stream) as check:
        if len(check.namelist()) != len(checksums) + 1 or check.read("Yimu/HANDOFF.json") != index:
            raise ValueError("ZIP manifest mismatch")
        for key, expected in checksums.items():
            with check.open("Yimu/" + key) as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                    raise ValueError(f"ZIP checksum mismatch: {key}")


def archive(destination, files, edition, release, *, reuse_zip=None):
    partial = destination.with_suffix(".zip.part")
    if destination.exists():
        raise FileExistsError(destination)
    with partial.open("x+b") as stream:
        if reuse_zip is not None:
            try:
                with zipfile.ZipFile(reuse_zip) as old:
                    cache = DeflateCache(old)
                    _write_and_check(stream, files, edition, release, cache)
                    print(f"Reused {cache.copied} verified DEFLATE streams.", flush=True)
            except (OSError, ValueError, KeyError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error) as exc:
                print(f"Cache unavailable ({exc}). Rebuilding normally.", flush=True)
                stream.seek(0)
                stream.truncate()
                _write_and_check(stream, files, edition, release)
        else:
            _write_and_check(stream, files, edition, release)
    partial.rename(destination)
    print(destination.name, len(files), destination.stat().st_size, "files verified", flush=True)
    return digest(destination)


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--label", required=True, help="New version label, for example AB-1.21.1")
    cli.add_argument("--python-home", type=Path, default=ROOT / "offline/python313")
    cli.add_argument("--wheels", type=Path, default=ROOT / "offline/wheels")
    cli.add_argument("--reuse-zip", type=Path, help="Reuse matching DEFLATE streams from a trusted prior offline handoff")
    args = cli.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,48}", args.label):
        raise ValueError("Invalid release label")
    OUT.mkdir(exist_ok=True)
    title = "译幕-" + args.label
    full = OUT / (title + "-离线开发交接包-Windows-x64.zip")
    light = OUT / (title + "-AI源码阅读包.zip")
    sums = OUT / (title + "-SHA256.txt")
    if any(p.exists() for p in (full, light, sums)):
        raise FileExistsError("Choose a new --label to avoid replacing an existing package.")
    files = sources()
    text = archive(light, files, "reading", None) + "  " + light.name + "\n"
    release = add_resources(files)
    add_python(files, args.python_home.resolve(), args.wheels.resolve())
    text += archive(full, files, "offline", release, reuse_zip=args.reuse_zip) + "  " + full.name + "\n"
    sums.write_text(text, encoding="utf-8-sig")
    print(text)


if __name__ == "__main__":
    main()

