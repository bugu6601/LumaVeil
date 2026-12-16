"""Download the official, versioned Argos English→Chinese model (stdlib only)."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import stat
import tempfile
import time
import urllib.request
import zipfile

MODEL_URL = "https://data.argosopentech.com/argospm/v1/translate-en_zh-1_9.argosmodel"
INDEX_URL = "https://raw.githubusercontent.com/argosopentech/argospm-index/main/index.json"
DEFAULT_DEST = Path(__file__).resolve().parents[1] / "models" / "translate-en_zh"
MAX_ARCHIVE = 512 * 1024 * 1024
MAX_UNPACKED = 1024 * 1024 * 1024
# This release is immutable. The expected digest is also published in the
# Hugging Face mirror's LFS pointer; it is checked against the official download.
EXPECTED_BYTES = 70743021
EXPECTED_SHA256 = "433e7c4f034d87fbe2353161e05f18646d7999452f801a4e1f0378522b9850ab"


def download_archive(target: Path) -> tuple[str, int]:
    """Fetch bounded HTTP ranges to avoid stalls on one long-lived connection."""
    block = 1024 * 1024

    def fetch(start: int) -> tuple[int, bytes]:
        end = min(start + block, EXPECTED_BYTES) - 1
        for attempt in range(3):
            try:
                request = urllib.request.Request(MODEL_URL, headers={"Range": f"bytes={start}-{end}"})
                with urllib.request.urlopen(request, timeout=30) as response:
                    if response.status != 206 or response.headers.get("Content-Range") != f"bytes {start}-{end}/{EXPECTED_BYTES}":
                        raise ValueError("Model server returned an unexpected byte range")
                    data = response.read(end - start + 2)
                if len(data) != end - start + 1:
                    raise ValueError("Model server returned an incomplete byte range")
                return start, data
            except (OSError, ValueError):
                if attempt == 2:
                    raise
                time.sleep(1 + attempt)
        raise RuntimeError("Unreachable")

    completed = 0
    last_report = 0
    with target.open("w+b") as handle, ThreadPoolExecutor(max_workers=4) as pool:
        handle.truncate(EXPECTED_BYTES)
        jobs = [pool.submit(fetch, start) for start in range(0, EXPECTED_BYTES, block)]
        for job in as_completed(jobs):
            start, data = job.result()
            handle.seek(start)
            handle.write(data)
            completed += len(data)
            if completed - last_report >= 10 * block:
                print(f"Downloaded {completed // block} / {EXPECTED_BYTES // block} MiB", flush=True)
                last_report = completed
        handle.flush()
        handle.seek(0)
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    if digest != EXPECTED_SHA256:
        raise ValueError("Downloaded model failed SHA-256 verification")
    return digest, completed


def safe_members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    members = archive.infolist()
    total = 0
    for member in members:
        name = member.filename
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name:
            raise ValueError(f"Unsafe archive path: {name}")
        if stat.S_ISLNK(member.external_attr >> 16):
            raise ValueError(f"Archive contains a symlink: {name}")
        total += member.file_size
        if total > MAX_UNPACKED:
            raise ValueError("Model archive exceeds the allowed expanded size")
    return members


def install_model(destination: Path = DEFAULT_DEST) -> Path:
    destination = destination.resolve()
    if (destination / "model" / "model.bin").is_file() and (destination / "sentencepiece.model").is_file() and (destination / "metadata.json").is_file():
        print(f"Model already present: {destination}", flush=True)
        return destination
    if destination.exists() and any(destination.iterdir()):
        raise RuntimeError(f"Incomplete model folder: {destination}. Move it aside before downloading again.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Staging stays inside the destination parent and commits only after validation.
    with tempfile.TemporaryDirectory(prefix=".download-en_zh-", dir=destination.parent) as staging_dir:
        staging = Path(staging_dir).resolve()
        if not staging.is_relative_to(destination.parent):
            raise RuntimeError("Invalid staging directory")
        downloaded = staging / "model.argosmodel"
        print(f"Downloading {MODEL_URL}", flush=True)
        digest, downloaded_bytes = download_archive(downloaded)
        content = staging / "content"
        content.mkdir()
        with zipfile.ZipFile(downloaded) as archive:
            members = safe_members(archive)
            metadata_members = [m for m in members if PurePosixPath(m.filename).name == "metadata.json"]
            if len(metadata_members) != 1:
                raise ValueError("Model must contain exactly one metadata.json")
            package_root = PurePosixPath(metadata_members[0].filename).parent
            metadata = json.loads(archive.read(metadata_members[0]).decode("utf-8"))
            if metadata.get("from_code") != "en" or metadata.get("to_code") != "zh":
                raise ValueError("Downloaded model is not English→Chinese")
            for member in members:
                path = PurePosixPath(member.filename)
                if member.is_dir() or not path.is_relative_to(package_root):
                    continue
                relative = path.relative_to(package_root)
                # Sentence segmentation data is not needed for short OCR lines.
                if len(relative.parts) > 1 and relative.parts[0] != "model":
                    continue
                target = (content / Path(*relative.parts)).resolve()
                if not target.is_relative_to(content):
                    raise ValueError("Unsafe extracted path")
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)
        for required in ("model/model.bin", "sentencepiece.model", "metadata.json"):
            if not (content / required).is_file():
                raise ValueError(f"Incomplete model: missing {required}")
        manifest = {
            "source_url": MODEL_URL, "index_url": INDEX_URL,
            "sha256": digest, "archive_bytes": downloaded_bytes,
            "downloaded_at": datetime.now(timezone.utc).isoformat(),
            "note": "HTTPS download verified against the pinned release SHA-256.",
            "files": {
                str(path.relative_to(content)).replace("\\", "/"): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in content.rglob("*") if path.is_file()
            },
        }
        (content / "download-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        if destination.exists():
            destination.rmdir()  # Only an empty destination is allowed above.
        content.rename(destination)
        print(f"Installed: {destination}\nSHA-256: {digest}", flush=True)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=DEFAULT_DEST)
    arguments = parser.parse_args()
    install_model(arguments.destination)
