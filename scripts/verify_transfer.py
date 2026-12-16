"""Exercise the actual transport ZIP in a clean, temporary Windows directory."""
from __future__ import annotations

from hashlib import file_digest
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic
from zipfile import ZipFile

if __package__:
    from .verify_single import isolated_env, ROOT
else:
    from verify_single import isolated_env, ROOT

PACKAGE = ROOT / "dist/译幕-AB-多语词库完整版-Windows-x64.zip"
OUTPUT = ROOT / "artifacts/AB-transfer-verification.json"


def digest(path):
    with path.open("rb") as f:
        return file_digest(f, "sha256").hexdigest()


def verify(report):
    report.update(bytes=PACKAGE.stat().st_size, sha256=digest(PACKAGE))
    env = isolated_env()
    with TemporaryDirectory(prefix="译幕 搬运验证 ") as td:
        base = Path(td).resolve()
        folder = base / "译幕 AB版"
        launcher = folder / "启动译幕.exe"
        root = folder / "程序"
        program = root / "译幕.exe"
        (base / "local").mkdir()
        (base / "temp").mkdir()
        env.update(LOCALAPPDATA=str(base / "local"), TEMP=str(base / "temp"), TMP=str(base / "temp"))
        with ZipFile(PACKAGE) as archive:
            manifest = json.loads(archive.read("译幕 AB版/程序/transfer.json"))["files"]
            expected = {"译幕 AB版/程序/" + name for name in manifest}
            expected.update(["译幕 AB版/启动译幕.exe", "译幕 AB版/使用说明.txt", "译幕 AB版/程序/transfer.json"])
            assert set(archive.namelist()) == expected and len(expected) == len(archive.namelist())
            assert all((base / path).resolve().is_relative_to(folder) for path in expected)
            report.update(files=len(expected), extracted_bytes=sum(i.file_size for i in archive.infolist()))
            archive.extractall(base)
        for name in ("启动译幕.exe", "使用说明.txt"):
            assert digest(folder / name) == manifest["_internal/transfer/" + name]["sha256"]

        def run(tag, exe, flag="--preflight", expected=0):
            output = base / (tag + " 验证结果.json")
            start = monotonic()
            result = subprocess.run([str(exe), flag, str(output)], cwd=base, env=env,
                                    creationflags=subprocess.CREATE_NO_WINDOW, timeout=210,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            info = json.loads(output.read_text(encoding="utf-8-sig")) if output.is_file() else {}
            report[tag] = {"exit": result.returncode, "seconds": round(monotonic() - start, 2), **info}
            print(tag, result.returncode, report[tag]["seconds"], flush=True)
            assert result.returncode == expected and info.get("passed") is (expected == 0), tag
            return info

        only = base / "只有启动器" / launcher.name
        only.parent.mkdir()
        shutil.copyfile(launcher, only)
        missing = run("incomplete", only, expected=1)
        assert "程序\\译幕.exe" in missing["checks"][0]["message"]
        good = run("startup", launcher)
        assert all(i["status"] != "error" for i in good["checks"])
        assert "SHA-256" in good["checks"][0]["message"]
        first = run("first_open", launcher, "--check-launch")
        second = run("second_open", launcher, "--check-launch")
        assert first["health_ran"] and not first["reused"]
        assert second["reused"] and not second["health_ran"] and not second["gpu_probe"]
        assert not second["tune_scheduled"] and first["gpu_counts"] == second["gpu_counts"]
        window = run("window", program, "--check-startup")
        assert window["controls"] == ["设备自检", "制作搬运包"]
        assert window["default_full_screen"] and window["switch"] and window["screen_recovery"]
        config = root / "_internal/models/m2m100/config.json"
        saved = config.read_bytes()
        try:
            config.write_bytes(bytes([saved[0] ^ 1]) + saved[1:])
            bad = run("damaged", launcher, expected=1)
            issue = bad["checks"][0]["message"]
            assert "SHA-256" in issue and "m2m100/config.json" in issue
        finally:
            config.write_bytes(saved)
        # The page test only uses generated in-memory frames and isolated settings.
        run("video", launcher, "--check-video")
        run("page", program, "--check-page")
        run("groups", program, "--check-groups")
        # A second-generation ZIP must include exactly the original runtime.
        (root / "private-test.log").write_text("sample only", encoding="utf8")
        target = base / "新机 制作.zip"
        subprocess.run([str(program), "--make-transfer", str(target)], cwd=base, env=env,
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=600, check=True)
        # ZIP entry timestamps may change. Compare every uncompressed payload.
        with ZipFile(target) as archive:
            assert len(archive.namelist()) == len(expected) and set(archive.namelist()) == expected
            for name in expected:
                path = Path(name).relative_to("译幕 AB版").as_posix()
                if path == "程序/transfer.json":
                    expected_hash = digest(root / "transfer.json")
                elif "/" not in path:
                    expected_hash = manifest["_internal/transfer/" + path]["sha256"]
                else:
                    expected_hash = manifest[path.removeprefix("程序/")]["sha256"]
                with archive.open(name) as payload:
                    assert file_digest(payload, "sha256").hexdigest() == expected_hash, name
            report["second_zip_identical_files"] = len(expected)
    report["passed"] = True


if __name__ == "__main__":
    data = {"passed": False}
    try:
        verify(data)
    finally:
        OUTPUT.parent.mkdir(exist_ok=True)
        OUTPUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
        print(OUTPUT, data["passed"])
