"""Run the same CPU checks as the Windows --check-languages diagnostic."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from linguaglass.language_check import check_languages


if __name__ == "__main__":
    raise SystemExit(check_languages(ROOT / "artifacts/language-verification.json"))
