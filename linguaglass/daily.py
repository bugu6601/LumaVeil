"""Load removable English terms. An absent pack leaves no text in the application."""
import hashlib
import json
import logging
from pathlib import Path

_HASHES = {'daily': '13cd456ba3e771c6b016b2bf1251c98e6071f7d27d696a885495f001021b8c3f', 'game': '9de61c0347665695b34c411169b266d732633a7e39a98f29b0fb22e1e6b4b2fe'}

DAILY: dict[str, str] = {}
PRODUCTS: dict[str, str] = {}
TITLES: dict[str, str] = {}


def _read(folder, name):
    try:
        with (folder / (name + ".json")).open("rb") as stream:
            data = stream.read(128 * 1024)
        if hashlib.sha256(data).hexdigest() != _HASHES[name]:
            raise ValueError("资源校验失败")
        return json.loads(data)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("%s 词库无法读取，已跳过 %s", name, exc)
        return {}


def reload_data(root=None):
    base = Path(root) / "_internal" if root else Path(__file__).resolve().parents[1]
    folder = base / "lexicons"
    day = _read(folder, "daily")
    products = day.get("products", {})
    for target, data in ((PRODUCTS, products), (DAILY, {**products, **day.get("phrases", {})}),
                         (TITLES, _read(folder, "game"))):
        target.clear()
        target.update(data)


reload_data()
