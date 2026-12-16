"""Build the optional English speech pack from pinned original upstream files."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile, ZIP_STORED

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from linguaglass.video_audio_pack import ARCHIVES, install, remove

LICENSES = {
    "COPYING": ("https://raw.githubusercontent.com/alphacep/vosk-api/master/COPYING",
                "bb618af833c817ab01c1564bd3ec75ba4b4f9cf30910a4a2168e30a674ee8cc6"),
    "COPYING.RUNTIME": ("https://raw.githubusercontent.com/gcc-mirror/gcc/master/COPYING.RUNTIME",
                        "9d6b43ce4d8de0c878bf16b54d8e7a10d9bd42b75178153e3af6a815bdc90f74"),
    "COPYING3": ("https://raw.githubusercontent.com/gcc-mirror/gcc/master/COPYING3",
                 "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903"),
    "winpthreads-COPYING": ("https://raw.githubusercontent.com/mingw-w64/mingw-w64/master/mingw-w64-libraries/winpthreads/COPYING",
                            "63263614cdd29f2f93cba85e992f041b31f9fc7b4033692f31269489a8a1b177"),
}

NOTES = """译幕 · 英语语音识别组件（Windows x64）

保持 ZIP 原样。在译幕的视频字幕设置中选择「导入离线包」，校验后按需开启语音识别。
该组件默认关闭。开启后识别默认播放设备上混合输出的英语，可能包含其他程序的声音。
不使用麦克风。语音识别在本地处理，不保存录音。使用时需要额外 CPU 和内存。
安装约占用 125 MB。停止后点「删除语音包」可移除已安装的模型及运行库，原 ZIP 自行保管。

本包包含以下未经改动的上游原件，单独再分发时请保留文件和许可声明。
Vosk 0.3.45 Windows x64 by Alpha Cephei Inc. 及 vosk-model-small-en-us-0.15
Apache License 2.0 见 COPYING
https://pypi.org/project/vosk/0.3.45/
https://github.com/alphacep/vosk-api
https://alphacephei.com/vosk/models
GCC 运行库 libgcc_s_seh-1 和 libstdc++-6，许可参见 COPYING3 和 COPYING.RUNTIME
https://gcc.gnu.org/
MinGW-w64 winpthreads，许可参见 winpthreads-COPYING
https://www.mingw-w64.org/
"""


def build(folder, output):
    if output.exists():
        raise FileExistsError(output)
    folder.mkdir(parents=True, exist_ok=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    files = {name: (url, checksum) for name, (url, _, checksum) in ARCHIVES.items()}
    files.update(LICENSES)
    with TemporaryDirectory(dir=output.parent) as td:
        pack = Path(td) / "audio.zip"
        sources = []
        with ZipFile(pack, "x", ZIP_STORED) as z:
            for name, (url, checksum) in files.items():
                source = folder / name
                if source.exists():
                    data = source.read_bytes()
                else:
                    with urlopen(url, timeout=30) as response:
                        data = response.read(48 * 1024**2)
                if hashlib.sha256(data).hexdigest() != checksum:
                    raise ValueError("Checksum mismatch " + name)
                z.writestr(name, data)
                sources.append(f"{name}\n{url}\nSHA-256  {checksum}")
            z.writestr("使用说明与许可.txt", (NOTES + "\n\n".join(sources) + "\n").encode("utf-8-sig"))
        dest = Path(td) / "check"
        install(dest, pack)
        remove(dest)
        pack.rename(output)
    with output.open("rb") as f:
        print(output, output.stat().st_size, hashlib.file_digest(f, "sha256").hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=ROOT / "artifacts/AB-audio")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/AB-audio/译幕-AB-英语语音包.zip")
    args = parser.parse_args()
    build(args.cache, args.output)
