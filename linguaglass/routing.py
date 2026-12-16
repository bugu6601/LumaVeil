"""Pick a measured OCR/translation combination and react to sustained changes."""
from collections import deque
from itertools import product
from statistics import median

from .devices import CPU, Devices
from .workload import choose_devices
from .pair_benchmark import PROFILES


PROFILE_NAMES = dict(zip(PROFILES, ("字幕", "网页", "密集页")))


def profile_for(region, rows=None):
    pixels = region.width * region.height if region is not None else 0
    if rows is None:
        return "dense" if pixels >= 4_000_000 else "page" if pixels >= 700_000 else "subtitle"
    # A game can have just one subtitle even when a 4K screen is selected.
    if rows <= 2:
        return "subtitle"
    return "dense" if rows >= 10 or (rows >= 5 and pixels >= 4_000_000) else "page"


def candidates(inventory, scores):
    """Keep the stage winners, CPU and a discrete pair in a bounded shortlist."""
    pools = {}
    for stage in ("ocr", "translate"):
        timings = scores.get(stage, {})
        pool = [d for d in (CPU, *inventory.choices(stage)) if d.key in timings]
        if not pool:
            return []
        pools[stage] = sorted(pool, key=lambda d: timings[d.key])
    ranked = []
    def add(ocr, translator):
        route = Devices(ocr, translator)
        if ocr in pools["ocr"] and translator in pools["translate"] and route not in ranked:
            ranked.append(route)

    winner = choose_devices(inventory, scores)
    add(winner.ocr, winner.translate)
    add(inventory.preferred("ocr"), inventory.preferred("translate"))
    add(CPU, CPU)
    # Include a fast split across adapters, even if a single-device benchmark
    # would rank the translator or the detector second on short strings.
    for stage in ("translate", "ocr"):
        for device in pools[stage]:
            if device != CPU and device != winner.for_stage(stage):
                if stage == "translate":
                    add(winner.ocr, device)
                else:
                    add(device, winner.translate)
                break
    for ocr, translate in product(pools["ocr"], pools["translate"]):
        add(ocr, translate)
        if len(ranked) >= 4:
            break
    return ranked[:4]


class AdaptiveRoutes:
    """Session-only load estimates. Never store text, images or live timings."""
    def __init__(self):
        self.profile = None
        self.observed = deque(maxlen=3)
        self.last_switch = -float("inf")
        self.costs = {}
        self.penalties = {}
        self.last_id = None
        self.warm = False

    def observe(self, stats, region, current, measured, now):
        sample = stats.get("completed_scan")
        if not sample or (self.last_id is not None and sample["id"] <= self.last_id) or len(measured) < 2:
            return current
        self.last_id = sample["id"]
        lines = sample["rows"]
        if not lines or stats.get("ocr_fallback") or stats.get("translate_fallback"):
            return current
        category = profile_for(region, lines)
        self.observed.append(category)
        if self.warm and sample["fresh"] and not sample["partial"]:
            # Compare complete uncached screens of similar size and text length.
            # Cold model starts, cached scrolls and single spikes cannot trigger
            # migration by themselves.
            size = max(1, sample["chars"] // 80)
            key = (category, current, min(12, lines // 3), min(20, size))
            times = self.costs.setdefault(key, deque(maxlen=9))
            times.append(sample["ms"])
            if len(times) >= 6:
                earlier, latest = median(list(times)[:-3]), median(list(times)[-3:])
                if latest > max(earlier * 1.6, earlier + 35):
                    self.penalties[(category, current)] = (min(3, latest / earlier), now + 90)
        self.warm = True
        if len(self.observed) < 3 or len(set(self.observed)) != 1:
            return current
        self.profile = category
        if not sample["fresh"] or now - self.last_switch < 30:
            return current
        def score(route):
            factor, expiry = self.penalties.get((category, route), (1., 0.))
            return measured[route][category] * (factor if now < expiry else 1.)
        choice = min(measured, key=score)
        if choice == current or (current in measured and score(choice) > score(current) * .85):
            return current
        self.last_switch = now
        self.warm = False
        return choice
