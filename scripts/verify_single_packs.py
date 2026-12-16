"""Probe the real X .NET launcher's read-only Ready check against a disposable cache."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.restore_release import current_release
from linguaglass.packs import DICTIONARIES, _FILES, LEXICON_PACKS, MODEL_PACKS, SLIM_REMOVALS, STATE, encode_state


EXE = ROOT / "dist/译幕.exe"
REPORT = ROOT / "artifacts/AB-single-packs.json"

# Framework reflection is local to the helper process. Never invoke the user
# entry point, Prepare(), or any application embedded in the launcher's ZIP.
HARNESS = r"""
using System;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;

internal static class Probe
{
    const BindingFlags Flags = BindingFlags.Static | BindingFlags.NonPublic;

    static string Digest(Stream stream) {
        using (var hash = SHA256.Create())
            return BitConverter.ToString(hash.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
    }

    static string InCache(string cache, string name) {
        string file = Path.GetFullPath(Path.Combine(cache, name.Replace('/', '\\')));
        if (!file.StartsWith(cache + "\\Yimu\\", StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("Test path escapes the disposable cache");
        return file;
    }

    static void Main(string[] args) {
        string dir = Directory.GetCurrentDirectory();
        string cache = Path.Combine(dir, "cache");
        if (Directory.Exists(cache)) throw new InvalidDataException("Expected new temporary directory");
        Assembly assembly = Assembly.LoadFile(args[0]);
        if (assembly.GetName().Version.ToString() != "1.21.1.0")
            throw new InvalidDataException("Expected AB launcher");
        Type launcher = assembly.GetType("SingleLauncher", true);
        RuntimeHelpers.RunClassConstructor(launcher.TypeHandle);
        FieldInfo dest = launcher.GetField("Destination", Flags);
        dest.SetValue(null, cache);
        if ((string)dest.GetValue(null) != cache)
            throw new InvalidOperationException("Cache redirection failed");
        MethodInfo ready = launcher.GetMethod("Ready", Flags);
        using (var stream = assembly.GetManifestResourceStream("Yimu.zip"))
        using (var zip = new ZipArchive(stream, ZipArchiveMode.Read)) {
            using (var manifest = zip.GetEntry("Yimu/transfer.json").Open())
                if (Digest(manifest) != args[1]) throw new InvalidDataException("Different release");
            // Ready checks lengths of all files and hashes the main application.
            // Reproduce only those bytes it actually reads. No models are loaded.
            foreach (var entry in zip.Entries) {
                string file = InCache(cache, entry.FullName);
                Directory.CreateDirectory(Path.GetDirectoryName(file));
                using (var output = new FileStream(file, FileMode.CreateNew, FileAccess.Write)) {
                    if (entry.FullName == "Yimu/译幕.exe") {
                        using (var source = entry.Open()) source.CopyTo(output);
                    } else output.SetLength(entry.Length);
                }
            }
            Console.WriteLine("entries " + zip.Entries.Count);
            foreach (string test in File.ReadAllLines(Path.Combine(dir, "tests.txt"))) {
                string[] fields = test.Split('|');
                string marker = InCache(cache, "Yimu/" + args[2]);
                string record = Path.Combine(dir, fields[0] + ".txt");
                if (File.Exists(record)) File.Copy(record, marker);
                for (int i = 1; i < fields.Length; i++)
                    File.Move(InCache(cache, "Yimu/" + fields[i]), Path.Combine(dir, "held" + i));
                bool actual = (bool)ready.Invoke(null, new object[]{zip});
                Console.WriteLine(fields[0] + " " + (actual ? "ready" : "incomplete"));
                for (int i = 1; i < fields.Length; i++)
                    File.Move(Path.Combine(dir, "held" + i), InCache(cache, "Yimu/" + fields[i]));
                if (File.Exists(marker)) File.Delete(marker);
            }
        }
    }
}
"""


def cases(folder):
    expected = {}
    script = []

    def add(tag, omitted, marker, should_accept):
        expected[tag] = "ready" if should_accept else "incomplete"
        script.append("|".join([tag, *omitted]))
        if marker:
            (folder / (tag + ".txt")).write_bytes(marker)

    def valid(tag, missing):
        names = [name for key in sorted(missing) for name in _FILES[key]]
        add("removed_" + tag, names, encode_state(missing), True)

    # Exhaust the three model switches, and test each lexicon independently.
    # All 2**28 combinations would make release verification impractical.
    keys = set(_FILES)
    for mask in range(1 << len(MODEL_PACKS)):
        missing = [key for i, key in enumerate(MODEL_PACKS) if mask & (1 << i)]
        valid("_".join(missing) or "none", missing)
    for key in sorted(DICTIONARIES):
        valid(key, {key})
    valid("every_lexicon", LEXICON_PACKS)
    valid("no_dictionaries", DICTIONARIES)
    valid("slim", SLIM_REMOVALS)
    valid("all", keys)
    valid("ocr_and_terms", {"ko", "lex_ko", "lex_ru", "lex_zh"})
    for key, names in _FILES.items():
        add("no_marker_" + key, names, b"", False)
        add("other_marker_" + key, names, encode_state(keys - {key}), False)
    add("oversized_marker", _FILES["ko"], b"ko\n" + b"x" * 257, False)
    add("unknown_lexicon", [], b"lex_xx\n", False)
    add("marker_but_file_exists", [], b"lex_de\n", False)
    add("repeated_key", _FILES["lex_fr"], b"lex_fr\nlex_fr\n", False)
    add("missing_newline", _FILES["lex_fr"], b"lex_fr", False)
    add("out_of_order", [*_FILES["lex_fr"], *_FILES["ko"]], b"lex_fr\nko\n", False)
    add("core_missing", ["_internal/models/translate-en_zh/model/model.bin"], b"", False)
    add("license_missing", ["_internal/models/m2m100/LICENSE"], b"", False)
    add("lexicon_notice_missing", ["_internal/lexicons/notices/sources.json"], b"", False)
    add("after_restore", [], b"", True)
    (folder / "tests.txt").write_text("\n".join(script), encoding="ascii")
    return expected


def verify(data):
    release = current_release(ROOT)
    manifest = release / "transfer.json"
    if ("译幕 AB 版" not in (release / "README.md").read_text("utf8")
            or EXE.stat().st_mtime_ns <= manifest.stat().st_mtime_ns):
        raise RuntimeError("AB launcher not yet published")
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with TemporaryDirectory(prefix="check-AB-", dir=ROOT / "build") as name:
        folder = Path(name).resolve()
        env = dict(os.environ, TEMP=str(folder), TMP=str(folder), LOCALAPPDATA=str(folder))
        source, probe = folder / "Probe.cs", folder / "Probe.exe"
        source.write_text(HARNESS, encoding="utf-8-sig")
        expected = cases(folder)
        opts = dict(cwd=folder, env=env, creationflags=subprocess.CREATE_NO_WINDOW,
                    check=True, timeout=150, stdin=subprocess.DEVNULL)
        subprocess.run([str(compiler), "/nologo", "/target:exe", "/platform:x64",
                        "/reference:System.IO.Compression.dll", "/out:" + str(probe), str(source)], **opts)
        result = subprocess.run([str(probe), str(EXE), hashlib.sha256(manifest.read_bytes()).hexdigest(),
                                 STATE], stdout=subprocess.PIPE, encoding="ascii", **opts)
        observed = dict(row.split() for row in result.stdout.splitlines())
        data.update(version="1.21.1.0", method="SingleLauncher.Ready", isolated=True,
                    embedded_entries=int(observed.pop("entries")), results=observed,
                    fixture="Original ZIP directory, original main EXE, size-only placeholders for other files")
        if observed != expected:
            raise RuntimeError("Unexpected Ready response")
    data["passed"] = True


if __name__ == "__main__":
    report = {"passed": False}
    try:
        verify(report)
    finally:
        payload = json.dumps(report, ensure_ascii=False, indent=2)
        REPORT.write_text(payload, encoding="utf8")
        print(payload)
