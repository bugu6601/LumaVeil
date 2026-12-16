"""Optional English speech component. Only pinned, verified archives are installed."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

MODEL = "vosk-model-small-en-us-0.15"
WHEEL = "vosk-0.3.45-py3-none-win_amd64.whl"
ARCHIVES = {
    WHEEL: ("https://files.pythonhosted.org/packages/c0/4c/deb0861f7da9696f8a255f1731bb73e9412cca29c4b3888a3fcb2a930a59/" + WHEEL,
            13997596, "6994ddc68556c7e5730c3b6f6bad13320e3519b13ce3ed2aa25a86724e7c10ac"),
    MODEL + ".zip": ("https://alphacephei.com/vosk/models/" + MODEL + ".zip",
                     41205931, "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498"),
}
FILES = {
    "libgcc_s_seh-1.dll": "201bf8a54ebb490f93ea4beb20740a483bf67036b90b5720f32d0c746a72d1e9",
    "libstdc++-6.dll": "a1d96a848a567d7657e152cfe92e2fd62da412968cc11ec8bdb04bf20ebc5747",
    "libvosk.dll": "9331c2f6a32cf77141af27c9750e79532718f51bbc2e3cea3c60f14ca4251e4e",
    "libwinpthread-1.dll": "92caeb8a4ea281c674003462a233f3b445b685b0a6f93eb11254feda2dda9cde",
    "model/am/final.mdl": "75370a0137f9daf8f469dedd7daa4513ae7a621f03240c6e512e2b50b656a7b6",
    "model/graph/disambig_tid.int": "9ad87cc166d0998f08f758f47a6223a120dfffcbee805c4849c3aa5e6bb3c0fc",
    "model/graph/HCLr.fst": "5caafba3081e1646545ac6bff0dd7a318e53dcbdc86f237909ce1d2ac1293d34",
    "model/graph/Gr.fst": "023c8b7e30704a9e37765c635c252e608a02f361235bf94abdcf2a5225d85b20",
    "model/graph/phones/word_boundary.int": "da199d9c991e0e84681ddbb34627b915b26302d50a8fdaa23c51e2bc3a50b5c3",
    "model/conf/model.conf": "8f14cb1eeb07c762c371db648c6be688d347236155ca0f64fb13b6567a8ce81f",
    "model/conf/mfcc.conf": "1e2228006d01d805ad1c267fee9f79709ca87ac51bd82b0e3f5c69ba543f0fc4",
    "model/ivector/splice.conf": "9f0c5f7c82d18eaf25d8bce470efa9f7741f88411fe428774bc0a9bb69a24756",
    "model/ivector/final.dubm": "8c5d7dd69d2122313baaf19f61f35dd3fa18b70c62ac0687e311e1c46e6daca7",
    "model/ivector/global_cmvn.stats": "33be09afcc80059847a275c3d043b51f1ab954c7c2438ddbbf4745e8ba144ff9",
    "model/ivector/final.ie": "3f37faf90c375b9e4740b569398b5829ed9cc07d19be6d441f72c3b71d7efcc6",
    "model/ivector/online_cmvn.conf": "a2f3571754b64297cb7efb2e7ca3df61995c5a45fcbb97188f90613552bb2dfe",
    "model/ivector/final.mat": "ddd83586dc5f928cda8738b922c85ffe38fc789cb5f9151a712ca12f37265382",
    "model/README": "c0cf286e4f7783306c5f6469b37db69228fb16803b03cae661edb2d7bba64ebb",
}


def root_directory():
    parent = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    return parent / "LinguaGlass" / "Speech" / "vosk-en-015-v1"


def _ordinary(path):
    if path.is_symlink() or path.is_junction():
        raise ValueError("Linked component path")


def _check_tree(root, *, complete):
    for parent in (root.parent.parent, root.parent, root):
        _ordinary(parent)
    expected_dirs = {p.as_posix() for name in FILES for p in Path(name).parents}
    if not root.is_dir():
        raise FileNotFoundError(root)
    found = set()
    for parent, dirs, children in root.walk(on_error=_raise):
        for name in dirs + children:
            path = parent / name
            _ordinary(path)
            key = path.relative_to(root).as_posix()
            if name in dirs:
                if key not in expected_dirs:
                    raise ValueError("Unexpected directory")
            elif key in FILES and path.is_file():
                found.add(key)
            else:
                raise ValueError("Unexpected file")
    if complete and found != set(FILES):
        raise ValueError("Missing file")
    return found


def _raise(error):
    raise error


def verify(root):
    for name in _check_tree(root, complete=True):
        with (root / name).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != FILES[name]:
                raise ValueError("Component changed")


def remove(root):
    # Refuse an unfamiliar directory even if it is under our application data.
    # Never remove the user's downloaded ZIP or unrelated files.
    found = _check_tree(root, complete=False)
    for name in found:
        (root / name).unlink()
    for folder, _, _ in root.walk(top_down=False):
        folder.rmdir()


def _fetch(path, source, report, cancelled):
    import urllib.request
    url, size, expected = ARCHIVES[path.name]
    if source is not None:
        if source.getinfo(path.name).file_size != size:
            raise ValueError("Unexpected component size")
        stream = source.open(path.name)
    else:
        stream = urllib.request.urlopen(url, timeout=12)
    h = hashlib.sha256()
    with stream, path.open("xb") as out:
        while True:
            if cancelled():
                raise InterruptedError
            data = stream.read(65536)
            if not data:
                break
            if out.tell() + len(data) > size:
                raise ValueError("Component too large")
            out.write(data)
            h.update(data)
            report(len(data))
    if path.stat().st_size != size or h.hexdigest() != expected:
        raise ValueError("Wrong component checksum")


def install(root, offline=None, progress=lambda n: None, cancelled=lambda: False):
    from contextlib import nullcontext
    if root.exists():
        raise FileExistsError("Component already exists")
    for folder in (root.parent.parent, root.parent, root):
        _ordinary(folder)
    root.parent.mkdir(parents=True, exist_ok=True)
    if offline and Path(offline).stat().st_size > 64 * 1024**2:
        raise ValueError("Not a speech package")
    total = sum(size for _, size, _ in ARCHIVES.values())
    received = 0

    def advance(size):
        nonlocal received
        received += size
        progress(received * 95 // total)

    with TemporaryDirectory(dir=root.parent, prefix=".voice-") as stage:
        tmp = Path(stage)
        with (ZipFile(offline) if offline else nullcontext()) as bundle:
            for name in ARCHIVES:
                _fetch(tmp / name, bundle, advance, cancelled)
        content = tmp / "content"
        content.mkdir()
        # The outer ZIP is untrusted. Only the two hash-pinned archives are
        # opened, and only the explicit output file names are ever written.
        with ZipFile(tmp / WHEEL) as engine, ZipFile(tmp / (MODEL + ".zip")) as model:
            for name in FILES:
                if cancelled():
                    raise InterruptedError
                if name.startswith("model/"):
                    data = model.read(MODEL + name[5:])
                else:
                    data = engine.read("vosk/" + name)
                target = content / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        verify(content)
        if cancelled():
            raise InterruptedError
        content.rename(root)
        progress(100)
