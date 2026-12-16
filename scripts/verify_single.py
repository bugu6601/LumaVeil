"""Check the standalone Windows launcher without capturing the desktop or starting the GUI."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
EXE = ROOT / "dist" / "译幕.exe"
ZIP = ROOT / "dist" / "译幕-Windows-x64.zip"
REPORT = ROOT / "artifacts" / "AB-single-verification.json"


def isolated_env():
    env = os.environ.copy()
    for key in list(env):
        if key.upper().startswith(("PYTHON", "CONDA_", "VIRTUAL_ENV", "CUDA_PATH", "QT_", "QML", "_PYI_")):
            del env[key]
    windows = Path(os.environ["SystemRoot"])
    env["PATH"] = os.pathsep.join(map(str, (windows / "System32", windows, windows / "System32/Wbem")))
    return env


def inspect_cache(cache, files):
    """Check each packaged file and detect replacements, including preserved ZIP timestamps."""
    snapshot = {}
    for name, size in files.items():
        stat = (cache / name).stat()
        if stat.st_size != size:
            raise ValueError("Cached file size mismatch")
        snapshot[name] = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
    return snapshot


def check(report):
    env = isolated_env()
    with ZIP.open("rb") as stream:
        version = hashlib.file_digest(stream, "sha256").hexdigest()[:16]
    cache = Path(env["LOCALAPPDATA"]) / "Yimu/versions" / version
    with ZipFile(ZIP) as archive:
        files = {info.filename: info.file_size for info in archive.infolist() if not info.is_dir()}
    if "Yimu/译幕.exe" not in files:
        raise ValueError("Missing application in reference ZIP")
    report["cache_preexisting"] = (cache / "Yimu/译幕.exe").exists()
    report["files_checked"] = len(files)
    report["exe_bytes"] = EXE.stat().st_size
    with TemporaryDirectory(prefix="译幕 单文件 ") as temp:
        folder = Path(temp).resolve()
        program = folder / "独立启动" / EXE.name
        program.parent.mkdir()
        shutil.copyfile(EXE, program)

        def run(step, flag):
            report["step"] = step
            output = folder / f"{step}.json"
            started = perf_counter()
            ret = subprocess.run([str(program), flag, str(output)], cwd=folder, env=env,
                                 creationflags=subprocess.CREATE_NO_WINDOW, timeout=240,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            report[step] = {"wall_ms": round((perf_counter() - started) * 1000), "exit_code": ret.returncode}
            if ret.returncode:
                raise RuntimeError("Diagnostic process failed")
            try:
                return json.loads(output.read_text(encoding="utf-8-sig"))
            finally:
                # The raw inventory includes adapter identifiers. Never retain it in artifacts.
                output.unlink(missing_ok=True)

        for step in ("first", "second"):
            data = run(step, "--self-test")
            pairs = list(zip(data.get("texts", []), data.get("translations", [])))
            match = next(((src, dst) for src, dst in pairs if "open the door" in src.lower() and "门" in dst), None)
            if not (data.get("passed") and data.get("network_disabled") and match):
                raise ValueError("Unexpected offline OCR or translation result")
            report[step].update(source=match[0], translation=match[1], inference_ms=data.get("elapsed_ms"))
            current = inspect_cache(cache, files)
            if step == "first":
                initial = current
            else:
                report["cache_reused"] = current == initial
                if not report["cache_reused"]:
                    raise ValueError("Second launch rewrote cached files")

        video = run("video", "--check-video")
        if not video.get("passed"):
            raise ValueError("Packaged video replay failed")
        report["video"].update(log=video["log"])
        languages = run("languages", "--check-languages")
        if not languages.get("passed") or languages["runtime_passed"] != languages["directions"]:
            raise ValueError("Packaged CPU multilingual verification failed")
        report["languages"].update(languages=languages["languages"], device=languages["device"],
                                   passed=languages["runtime_passed"], review=languages["review"])
        devices = run("probe", "--probe-devices")
        if not all(isinstance(devices.get(k), list) for k in ("dml", "cuda", "warnings")):
            raise ValueError("Invalid device inventory")
        report["probe"].update(dml_count=len(devices["dml"]), cuda_count=len(devices["cuda"]),
                               warning_count=len(devices["warnings"]),
                               dml_models=bool(devices.get("dml_translation")))
        if inspect_cache(cache, files) != initial:
            raise ValueError("Device discovery rewrote cached files")
    report.update(step="done", passed=True)


def main():
    report = {"passed": False, "step": "setup"}
    try:
        check(report)
    except Exception as exc:
        report["error"] = type(exc).__name__
    REPORT.parent.mkdir(exist_ok=True)
    payload = json.dumps(report, indent=2, ensure_ascii=False)
    REPORT.write_text(payload, encoding="utf-8")
    print(payload)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
