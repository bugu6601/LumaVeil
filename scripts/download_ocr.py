"""Install supplemental offline recognizers from RapidOCR 3.10.1's model catalog."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from urllib.request import Request, urlopen


DEST = Path(__file__).resolve().parents[1] / "models" / "ocr"
BASE = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/"
MODELS = {
    "korean_PP-OCRv5_rec_mobile.onnx": (
        13488748, "cd6e2ea50f6943ca7271eb8c56a877a5a90720b7047fe9c41a2e541a25773c9b"),
    "eslav_PP-OCRv5_rec_mobile.onnx": (
        7911802, "08705d6721849b1347d26187f15a5e362c431963a2a62bfff4feac578c489aab"),
}


def install(name, size, digest):
    target = DEST / name
    if target.is_file() and target.stat().st_size == size and sha256(target.read_bytes()).hexdigest() == digest:
        print(f"Verified {name}")
        return
    print(f"Downloading {name}", flush=True)
    chunk = 1024 * 1024

    def fetch(start):
        end = min(start + chunk, size) - 1
        request = Request(BASE + name, headers={"Range": f"bytes={start}-{end}"})
        for attempt in range(3):
            try:
                with urlopen(request, timeout=45) as response:
                    if response.status != 206 or response.headers.get("Content-Range") != f"bytes {start}-{end}/{size}":
                        raise ValueError("Unexpected response range")
                    data = response.read(end - start + 2)
                    if len(data) != end - start + 1:
                        raise ValueError("Incomplete model download")
                    return data
            except (OSError, ValueError):
                if attempt == 2:
                    raise
                sleep(attempt + 1)

    DEST.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        data = b"".join(pool.map(fetch, range(0, size, chunk)))
    if sha256(data).hexdigest() != digest:
        raise ValueError(f"Model verification failed for {name}")
    with TemporaryDirectory(dir=DEST) as work:
        staged = Path(work) / name
        staged.write_bytes(data)
        staged.replace(target)
    print(f"Verified and installed {name}")


if __name__ == "__main__":
    for filename, (length, checksum) in MODELS.items():
        install(filename, length, checksum)
