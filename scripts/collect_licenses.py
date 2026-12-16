"""Retain installed third-party license texts in the portable distribution."""
import importlib.metadata
import json
import os
from pathlib import Path
import shutil

root = Path(__file__).resolve().parents[1] / "dist" / os.environ.get("YIMU_BUILD_NAME", "Yimu") / "THIRD_PARTY_LICENSES"
root.mkdir(parents=True, exist_ok=True)
entries = []
for distribution in importlib.metadata.distributions():
    name = distribution.metadata.get("Name", "unknown")
    record = {"name": name, "version": distribution.version, "files": []}
    for item in distribution.files or []:
        path = Path(str(item))
        if path.is_absolute() or ".." in path.parts or "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        if not any(part.lower().startswith(("license", "licence", "copying", "notice", "thirdpartynotices")) for part in path.parts):
            continue
        source = Path(distribution.locate_file(item))
        if source.is_file():
            dest = root / name / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)
            record["files"].append(str(path))
    entries.append(record)
(root / "components.json").write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"Retained notices for {len(entries)} installed distributions")
