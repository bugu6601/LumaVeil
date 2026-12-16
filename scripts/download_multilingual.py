"""Install the pinned, MIT-licensed M2M-100 CT2 conversion without running remote code."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import file_digest
from pathlib import Path
import time
from urllib.request import Request, urlopen

SOURCE = ("https://huggingface.co/mydubber-org/m2m100-418M-ct2-int8/"
          "resolve/71ff251591f41fa743595db5577a144460d77296/")
FILES = {
    "LICENSE": (1086, "52412d7bc7ce4157ea628bbaacb8829e0a9cb3c58f57f99176126bc8cf2bfc85"),
    "config.json": (233, "72901fbd8abd89fb5cf4a388f26fc681f5c4c58a1e1a88b30b879f107270e7ee"),
    "sentencepiece.bpe.model": (2423393, "d8f7c76ed2a5e0822be39f0a4f95a55eb19c78f4593ce609e2edbc2aea4d380a"),
    "shared_vocabulary.json": (2924622, "18916ac68f9ac8fbd5250ca603dcb3861aac8672924d93a8dadc82eb3147f941"),
    "model.bin": (490667752, "590e9c7e229e84de8affe7b15487660a286d3d76e44a4ca10e33099b198d9a76"),
}
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "models/m2m100"
WORK = ROOT / "build/m2m100-download"
BLOCK = 8 * 1024 * 1024


def matches(path, size, expected):
    if not path.is_file() or path.stat().st_size != size:
        return False
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest() == expected


def fetch(name, start, size):
    part = WORK / f"{name}.{start}"
    stop = min(start + BLOCK, size)
    if part.exists() and part.stat().st_size == stop - start:
        return
    headers = {"Range": f"bytes={start}-{stop-1}"} if size > BLOCK else {}
    for retry in range(5):
        try:
            with urlopen(Request(SOURCE + name, headers=headers), timeout=95) as response:
                if headers and response.headers.get("Content-Range") != f"bytes {start}-{stop-1}/{size}":
                    raise ValueError("Unexpected download range")
                data = response.read(stop - start + 1)
                if len(data) != stop - start:
                    raise ValueError("Incomplete download")
                part.write_bytes(data)
                return
        except (OSError, ValueError) as exc:
            if retry == 4:
                raise
            print(name, start, type(exc).__name__, flush=True)
            time.sleep(retry + 1)


def install():
    WORK.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    pending = {name: spec for name, spec in FILES.items() if not matches(OUT / name, *spec)}
    with ThreadPoolExecutor(max_workers=10) as pool:
        jobs = [pool.submit(fetch, name, start, size) for name, (size, _) in pending.items()
                for start in range(0, size, BLOCK)]
        for i, future in enumerate(as_completed(jobs), 1):
            future.result()
            print(f"{i}/{len(jobs)}", flush=True)
    for name, (size, expected) in pending.items():
        tmp = WORK / (name + ".part")
        parts = [WORK / f"{name}.{start}" for start in range(0, size, BLOCK)]
        with tmp.open("wb") as target:
            for part in parts:
                target.write(part.read_bytes())
        if not matches(tmp, size, expected):
            for part in parts:
                part.unlink(missing_ok=True)
            raise ValueError(f"SHA-256 mismatch for {name}")
        tmp.replace(OUT / name)
        for part in parts:
            part.unlink(missing_ok=True)
    print("Verified multilingual model", flush=True)


if __name__ == "__main__":
    install()
