"""Developer-only download of language data. The installed app is strictly offline."""
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
import sys
import time
from urllib.request import urlopen
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from linguaglass.languages import LANGUAGES

CACHE = ROOT / "build" / "lexicon-input"
PACKAGES = ["cldr-localenames-full", "cldr-numbers-full", "cldr-annotations-full",
            "cldr-units-full", "cldr-dates-full"]
RELEASE = "49.0.0"
CHROMIUM = "https://chromium.googlesource.com/chromium/src/+/main/"
ORIGIN = "https://raw.githubusercontent.com/chromium/chromium/main/"
BUNDLES = {"browser": "chrome/app/resources/generated_resources_",
           "web": "components/strings/components_strings_",
           "ui": "ui/strings/translations/ui_strings_",
           "accessibility": "ui/strings/translations/ax_strings_"}
TRANS = {"en": "en-GB", "pt": "pt-BR", "zh": "zh-CN"}


def fetch(path, url, *, git=False, integrity=None):
    if path.exists():
        return
    for attempt in range(4):
        try:
            time.sleep(.35)
            link = url
            if git:
                link = (ORIGIN + url) if attempt % 2 else CHROMIUM + url + "?format=TEXT"
            with urlopen(link, timeout=25) as resp:
                payload = resp.read(16_000_000)
            if git and link.startswith(CHROMIUM):
                payload = base64.b64decode(payload)
            if integrity:
                assert "sha512-" + base64.b64encode(hashlib.sha512(payload).digest()).decode() == integrity
            if path.suffix == ".xtb":
                assert payload.startswith(b'<?xml') and b"</translationbundle>" in payload and b'<!ENTITY' not in payload
            if path.name == "CHROMIUM-LICENSE":
                assert b"Chromium Authors" in payload
            path.write_bytes(payload)
            return
        except Exception as e:
            if attempt == 3:
                raise RuntimeError(path.name) from e
            time.sleep((attempt + 1) * (5 if isinstance(e, HTTPError) and e.code == 429 else 1.8))


def download_cldr(package):
    desc = CACHE / (package + ".json")
    fetch(desc, f"https://registry.npmjs.org/{package}/{RELEASE}")
    info = json.loads(desc.read_bytes())["dist"]
    fetch(CACHE / (package + ".tgz"), f"https://registry.npmjs.org/{package}/-/{package}-{RELEASE}.tgz",
          integrity=info["integrity"])


def main():
    CACHE.mkdir(exist_ok=True, parents=True)
    errors = []
    with ThreadPoolExecutor(4) as pool:
        tasks = [pool.submit(download_cldr, name) for name in PACKAGES]
        tasks.append(pool.submit(fetch, CACHE / "CHROMIUM-LICENSE", "LICENSE", git=True))
        for kind, prefix in BUNDLES.items():
            for code in LANGUAGES:
                filename = CACHE / f"{kind}-{code}.xtb"
                tasks.append(pool.submit(fetch, filename, prefix + TRANS.get(code, code) + ".xtb", git=True))
        for index, f in enumerate(as_completed(tasks)):
            try:
                f.result()
            except Exception as exc:
                print("Failed", exc, exc.__cause__, flush=True)
                errors.append(str(exc))
            if index % 5 == 0:
                print(index + 1, "/", len(tasks), flush=True)
    if errors:
        raise RuntimeError(errors)


if __name__ == "__main__":
    main()

