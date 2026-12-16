"""Offline development helper for a freshly extracted Yimu handoff on Windows x64."""
from __future__ import annotations

import argparse
from datetime import datetime
import shutil
from hashlib import file_digest
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "offline/python313"
PY = ROOT / ".venv/Scripts/python.exe"
WHEELS = ROOT / "offline/wheels"


def run(*args):
    print(">", " ".join(map(str, args)), flush=True)
    subprocess.run(args, cwd=ROOT, check=True)


def verify(whole=False):
    file = ROOT / "HANDOFF.json"
    if not file.is_file():
        raise ValueError("没有交接清单。请完整解压离线开发交接包。")
    info = json.loads(file.read_text("utf8"))
    failed = []
    count = 0
    for name, sha in info["files"].items():
        if not whole and not name.startswith("offline/") and name != "requirements-lock.txt":
            continue
        path = (ROOT / name).resolve()
        if not path.is_relative_to(ROOT) or not path.is_file():
            failed.append(name)
        else:
            with path.open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() != sha:
                    failed.append(name)
        count += 1
    if failed:
        raise ValueError(f"与交接基线不同或缺少 {len(failed)} 个文件。\n" + "\n".join(failed[:30]))
    print(f"SHA-256 校验通过，共 {count} 个文件。", flush=True)


def init():
    if not BASE.is_dir() or not WHEELS.is_dir():
        raise ValueError("源码阅读包未带运行环境。请先解压离线开发交接包。")
    if os.name != "nt" or sys.version_info[:2] != (3, 13) or sys.maxsize <= 2**32:
        raise ValueError("需要 Windows x64 和包内的 Python 3.13 x64。")
    if not (BASE / "python.exe").samefile(sys.executable):
        raise ValueError("请用 01 脚本或 offline\\python313\\python.exe 执行初始化。")
    print("正在校验离线依赖。不会安装到系统 Python。", flush=True)
    verify()
    venv = ROOT / ".venv"
    if venv.exists():
        config = venv / "pyvenv.cfg"
        if venv.is_symlink() or venv.is_junction() or not config.is_file():
            raise ValueError("发现未知的 .venv。为保护已有文件，请在新的空目录解压。")
        home = next((line.partition("=")[2].strip() for line in config.read_text("utf8").splitlines()
                     if line.startswith("home =")), "")
        if Path(home).resolve() != BASE.resolve():
            raise ValueError(".venv 指向其他位置。请将旧 .venv 改名留存，再运行初始化。")
    run(sys.executable, "-I", "-m", "venv", "--copies", str(venv))
    options = ("-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "install",
               "--no-index", "--no-cache-dir", "--no-deps", "--only-binary=:all:",
               "--require-hashes", "--find-links", str(WHEELS), "-r")
    run(PY, *options, "offline/pip.lock")
    run(PY, *options, "offline/packages.lock")
    run(PY, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "check")
    run(PY, "-I", "-c", "import PySide6, onnxruntime, ctranslate2, cv2, rapidocr, PyInstaller, pytest, onnx")
    run(PY, "-B", "-X", "utf8", "scripts/prepare_phrases.py", "--check")
    (ROOT / "artifacts").mkdir(exist_ok=True)
    print("开发环境已就绪。用 02 运行源码，用 03 做自动化测试。")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("task", choices=["init", "verify", "run", "test", "build"])
    task = cli.parse_args().task
    os.environ["PYTHONUTF8"] = "1"
    os.environ["PYTHONNOUSERSITE"] = "1"
    for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "YIMU_BUNDLE", "YIMU_READY_EVENT",
                "PIP_TARGET", "PIP_USER", "PIP_PREFIX", "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL"):
        os.environ.pop(key, None)
    os.environ["PIP_CONFIG_FILE"] = os.devnull
    os.environ["PIP_NO_INDEX"] = "1"
    os.environ["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    if task == "verify":
        return verify(whole=True)
    if task == "init":
        return init()
    if not PY.is_file():
        raise ValueError("请先运行 01 初始化开发环境。")
    if task == "run":
        run(PY, "-X", "utf8", "main.py")
    elif task == "test":
        run(PY, "-B", "-X", "utf8", "-m", "pytest", "-q", "--tb=short")
    elif task == "build":
        csc = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        if not csc.is_file():
            raise ValueError("缺少 .NET Framework 4.x 的 64 位 C# 编译器，无法生成搬运启动器。")
        # Same release steps as build.ps1, with no dependency on a PowerShell
        # execution policy. Publish current.txt only after a complete build.
        active = "Yimu-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        target = ROOT / "dist" / active
        if target.exists():
            raise ValueError("构建目录已存在。请稍后再试。")
        os.environ["YIMU_BUILD_NAME"] = active
        run(PY, "-X", "utf8", "-m", "PyInstaller", "--noconfirm", "LinguaGlass.spec")
        for name in ("README.md", "THIRD_PARTY.md"):
            shutil.copy2(ROOT / name, target / name)
        run(PY, "-X", "utf8", "scripts/collect_licenses.py")
        run(PY, "-X", "utf8", "scripts/prepare_transfer.py", target)
        exe = target / "译幕.exe"
        if not exe.is_file() or not (target / "transfer.json").is_file():
            raise ValueError("未找到新生成的程序或清单，请查看编译输出。")
        marker = ROOT / "dist/current.txt"
        temporary = marker.with_suffix(".txt." + active)
        temporary.write_text(active + "\n", encoding="ascii")
        temporary.replace(marker)
        print("新版程序", exe)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"\n没有完成。{error}", file=sys.stderr)
        sys.exit(1)

