"""Create an independent Windows bootstrap and the immutable release file list."""
from pathlib import Path
import os
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def compile_launcher(destination):
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    destination.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        str(compiler), "/nologo", "/optimize+", "/target:winexe", "/platform:anycpu",
        "/codepage:65001", "/reference:System.Windows.Forms.dll", "/reference:System.Web.Extensions.dll",
        "/win32icon:" + str(ROOT / "assets/linguaglass.ico"), "/out:" + str(destination),
        str(ROOT / "scripts/TransferLauncher.cs"),
    ], cwd=ROOT, check=True, creationflags=subprocess.CREATE_NO_WINDOW)


def prepare(root):
    from linguaglass.transfer import write_manifest
    if root.parent != (ROOT / "dist").resolve() or not (root / "译幕.exe").is_file():
        raise ValueError("请指定本次构建的发布目录。")
    target = root / "_internal/transfer"
    compile_launcher(target / "启动译幕.exe")
    shutil.copyfile(ROOT / "scripts/transfer_guide.txt", target / "使用说明.txt")
    write_manifest(root)
    print("Prepared portable startup check and file manifest.")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]).resolve())
