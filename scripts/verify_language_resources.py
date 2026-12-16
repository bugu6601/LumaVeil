"""Exercise X slim startup, optional resources and re-export using a disposable copy."""
from __future__ import annotations

from hashlib import file_digest
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from linguaglass import packs, transfer
from linguaglass.lexicons import read_table
from scripts.verify_single import isolated_env
from scripts.verify_transfer import digest


SLIM = ROOT / "dist/译幕-AB-英译中精简版-Windows-x64.zip"
ADDON = ROOT / "dist/译幕-AB-可选语言资源.zip"
EXE = ROOT / "dist/译幕.exe"
OUTPUT = ROOT / "artifacts/AB-language-resources.json"
FOLDER = "译幕 AB版/"
PREFIX = FOLDER + "程序/"


def extract_slim(base, report):
    with ZipFile(SLIM) as archive:
        manifest = json.loads(archive.read(PREFIX + "transfer.json"))["files"]
        transfer._validate_files(manifest)
        removed = {name for key in packs.SLIM_REMOVALS for name in packs._FILES[key]}
        assert removed <= manifest.keys()
        expected = {PREFIX + name: data["sha256"] for name, data in manifest.items() if name not in removed}
        for leaf in ("启动译幕.exe", "使用说明.txt"):
            expected[FOLDER + leaf] = manifest["_internal/transfer/" + leaf]["sha256"]
        for leaf in ("transfer.json", packs.STATE):
            with archive.open(PREFIX + leaf) as stream:
                expected[PREFIX + leaf] = file_digest(stream, "sha256").hexdigest()
        names = archive.namelist()
        if len(names) != len(expected) or set(names) != set(expected):
            raise ValueError("Unexpected files in slim ZIP")
        if not all((base / name).resolve().is_relative_to(base / FOLDER) for name in names):
            raise ValueError("ZIP member is outside the temporary installation")
        report.update(slim_bytes=SLIM.stat().st_size, addon_bytes=ADDON.stat().st_size,
                      extracted_bytes=sum(it.file_size for it in archive.infolist()),
                      slim_files=len(names), omitted_files=len(removed))
        archive.extractall(base)
    for leaf in ("启动译幕.exe", "使用说明.txt"):
        assert digest(base / FOLDER / leaf) == expected[FOLDER + leaf]
    return expected


def verify(report):
    env = isolated_env()
    env.pop("YIMU_BUNDLE", None)
    env.pop("YIMU_READY_EVENT", None)
    with TemporaryDirectory(prefix="译幕 资源验证 ") as td:
        base = Path(td).resolve()
        for var in ("APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
            folder = base / var
            folder.mkdir()
            env[var] = str(folder)
        expected = extract_slim(base, report)
        root = base / PREFIX
        program = root / "译幕.exe"
        launcher = base / FOLDER / "启动译幕.exe"
        slim_missing = packs.SLIM_REMOVALS
        basic = set(packs.PACKS) - slim_missing
        assert basic == {"lex_en", "lex_zh", "daily", "game"}
        sizes = packs.pack_sizes(root)
        report.update(pack_bytes=sizes, saved_model_bytes=sum(sizes[k] for k in packs.MODEL_PACKS),
                      saved_lexicon_bytes=sum(sizes[k] for k in slim_missing if k in packs.LEXICON_PACKS))

        def run(tag, flag, exe=program):
            path = base / (tag + ".json")
            started = monotonic()
            result = subprocess.run([str(exe), flag, str(path)], cwd=base, env=env,
                                    creationflags=subprocess.CREATE_NO_WINDOW, timeout=260,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            info = json.loads(path.read_text("utf-8-sig")) if path.is_file() else {}
            report[tag] = dict(info, exit=result.returncode, seconds=round(monotonic() - started, 2))
            print(tag, result.returncode, report[tag]["seconds"], flush=True)
            assert result.returncode == 0 and info.get("passed") is True, tag
            return info

        def check_window(tag, missing, counts):
            assert packs.missing_packs(root) == missing
            data = run(tag, "--check-startup")
            assert data["removed_packs"] == sorted(missing) and data["languages"] == counts
            assert data["title"] == (None if "game" in missing else "古墓丽影") and data["default_full_screen"]
            assert data["chrome_label"] and data["personal_list_empty"] and data["lexicon"]
            assert data["switch"] and data["screen_recovery"]
            assert "SHA-256" in data["checks"][0]["message"]

        run("launcher", "--preflight", launcher)
        check_window("slim", slim_missing, [1, 1])
        # The diagnostic feeds generated pixels to the pipeline, never a real screen.
        page = run("page", "--check-page")
        assert page["visible"] and page["matches"]
        if page["size"][0] >= 2000 and page["size"][1] >= 1400:
            assert page["dense"]["displayed"] >= 52 and page["dense"]["footer"]

        # Only the temporary installation is modified. Both release files are
        # read as ZIPs and selected payloads are verified against the local hashes.
        packs.restore_packs(root, {"lex_ja"}, ADDON)
        assert packs.missing_packs(root) == slim_missing - {"lex_ja"}
        assert all(not (root / name).exists() for name in packs._FILES["multi"])
        packs.restore_packs(root, slim_missing - {"lex_ja"}, ADDON)
        check_window("addon_restored", set(), [23, 23])
        report["lexicon_terms"] = {}
        with ZipFile(ADDON) as archive:
            for name in transfer.LEXICON_NOTICES:
                assert archive.read("Yimu/" + name) == (root / name).read_bytes()
        for code in transfer.LEXICON_FILES:
            report["lexicon_terms"][code] = len(read_table(root / "_internal/lexicons", code))
        packs.remove_packs(root, {"lex_ko", "lex_ja"})
        check_window("without_two_lexicons", {"lex_ko", "lex_ja"}, [23, 23])
        packs.restore_packs(root, {"lex_ko", "lex_ja"}, EXE)
        before = sum((root / name).stat().st_size for key in packs.DICTIONARIES for name in packs._FILES[key])
        packs.remove_packs(root, packs.DICTIONARIES)
        check_window("no_dictionaries", packs.DICTIONARIES, [23, 23])
        assert not list((root / "_internal/lexicons").glob("*.json"))
        assert not (root / packs._STAGE).exists()
        report["removed_dictionary_bytes"] = before
        packs.restore_packs(root, packs.DICTIONARIES, ADDON)
        packs.remove_packs(root, basic)
        packs.restore_packs(root, basic, ADDON)
        ocr = {"ko", "eslav"}
        packs.remove_packs(root, ocr)
        check_window("without_extra_ocr", ocr, [20, 23])
        packs.restore_packs(root, ocr, EXE)
        assert not packs.missing_packs(root)
        transfer.check_files(root, full=True)
        report["exe_ocr_restored"] = True
        packs.remove_packs(root, slim_missing)
        assert packs.missing_packs(root) == slim_missing
        assert digest(root / packs.STATE) == expected[PREFIX + packs.STATE]

        # An actual re-export after a full install/remove cycle must still
        # contain only the original slim payload, including its removal marker.
        target = base / "二次搬运.zip"
        subprocess.run([str(program), "--make-transfer", str(target)], cwd=base, env=env,
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=600, check=True)
        with ZipFile(target) as archive:
            assert len(archive.namelist()) == len(expected) and set(archive.namelist()) == set(expected)
            for name, wanted in expected.items():
                with archive.open(name) as stream:
                    assert file_digest(stream, "sha256").hexdigest() == wanted, name
        report["second_zip_identical_files"] = len(expected)
    report["passed"] = True


if __name__ == "__main__":
    result = {"passed": False}
    try:
        verify(result)
    finally:
        OUTPUT.parent.mkdir(exist_ok=True)
        OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
        print(OUTPUT, result["passed"])
