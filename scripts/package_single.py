"""Embed the verified Windows x64 release into an independent GUI executable."""
from hashlib import file_digest
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from package_portable import DIST, PACKAGE, TARGET, REQUIRED


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def main():
    root = DIST.parent
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    if not compiler.is_file():
        raise FileNotFoundError(compiler)
    with ZipFile(TARGET) as archive:
        for name in REQUIRED:
            if archive.getinfo("Yimu/" + name).file_size != (PACKAGE / name).stat().st_size:
                raise ValueError("Refresh the portable archive before packaging")
        with archive.open("Yimu/译幕.exe") as program:
            exe_hash = file_digest(program, "sha256").hexdigest()
        if exe_hash != digest(PACKAGE / "译幕.exe"):
            raise ValueError("Archive does not contain the current program")
    package_hash = digest(TARGET)
    (root / "build").mkdir(exist_ok=True)
    with TemporaryDirectory(dir=root / "build") as work:
        output = Path(work) / "译幕.exe"
        constants = Path(work) / "Package.cs"
        constants.write_text(
            'internal static class Package {\n'
            f'    internal const string ZipHash = "{package_hash}";\n'
            f'    internal const string ExeHash = "{exe_hash}";\n'
            '}\n', encoding="utf-8")
        subprocess.run([
            str(compiler), "/nologo", "/optimize+", "/target:winexe", "/platform:x64",
            "/codepage:65001", "/reference:System.IO.Compression.dll",
            "/reference:System.Windows.Forms.dll", "/reference:System.Drawing.dll",
            "/win32icon:" + str(root / "assets/linguaglass.ico"),
            "/out:" + str(output), "/resource:" + str(TARGET) + ",Yimu.zip",
            str(root / "scripts/SingleLauncher.cs"), str(constants),
        ], cwd=root, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if output.stat().st_size <= TARGET.stat().st_size:
            raise ValueError("Missing embedded archive")
        target = DIST / "译幕.exe"
        output.replace(target)
    print(f"{target} | {target.stat().st_size:,} bytes | {digest(target)}")


if __name__ == "__main__":
    main()
