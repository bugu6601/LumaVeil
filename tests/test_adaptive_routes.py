"""Exercise route selection using in-memory timings and temporary preferences only."""
import pytest
from PySide6.QtCore import QSettings

from linguaglass import performance
from linguaglass.devices import CPU, Device, Devices, Inventory
from linguaglass.performance import Job, Measurements
from linguaglass.routing import AdaptiveRoutes, candidates, profile_for
from linguaglass.types import CaptureRegion


ARC = Device("dml", 0, "igpu", "Arc")
RTX = Device("dml", 1, "dgpu", "RTX", True)
CUDA = Device("cuda", 0, "cuda", "RTX")
INVENTORY = Inventory((RTX, ARC), (CUDA, ARC))
SPLIT = Devices(ARC, CPU)
GPU = Devices(RTX, CUDA)
SCREEN = CaptureRegion(-3072, 0, 3072, 1920)
PAIR = ("en", "zh")
SCORES = {
    SPLIT: {"subtitle": 50, "page": 80, "dense": 150},
    GPU: {"subtitle": 100, "page": 70, "dense": 70},
}


def test_candidates_include_measured_winner_discrete_cpu_and_split():
    scores = {"ocr": {ARC.key: 10, RTX.key: 50, "cpu": 40},
              "translate": {"cpu": 15, CUDA.key: 30, ARC.key: 50}}
    assert candidates(INVENTORY, scores) == [SPLIT, GPU, Devices(), Devices(ARC, CUDA)]
    # A failed stage, a disconnected GPU or a stale cache key cannot enter a pair.
    del scores["ocr"][RTX.key]
    assert all(r.ocr != RTX for r in candidates(INVENTORY, scores))
    assert candidates(Inventory(), scores) == [Devices()]
    assert candidates(INVENTORY, {"ocr": scores["ocr"]}) == []


@pytest.mark.parametrize("width,height,rows,expected", [
    (640, 144, None, "subtitle"), (1920, 1080, None, "page"),
    (3072, 1920, None, "dense"), (3072, 1920, 2, "subtitle"),
    (1920, 1080, 6, "page"), (3072, 1920, 6, "dense"), (1200, 650, 22, "dense"),
])
def test_row_count_refines_initial_screen_estimate(width, height, rows, expected):
    assert profile_for(CaptureRegion(-width, 0, width, height), rows) == expected


def scan(serial, rows=2, ms=80, *, chars=45, fresh=True, partial=False, **stats):
    return dict(completed_scan=dict(id=serial, rows=rows, ms=ms, chars=chars,
                                    fresh=fresh, partial=partial), **stats)


def test_three_independent_votes_and_30_second_cooldown():
    routes = AdaptiveRoutes()
    assert routes.observe({}, SCREEN, GPU, SCORES, 0) == GPU
    for serial in (1, 1, 1, 2, 2):
        assert routes.observe(scan(serial), SCREEN, GPU, SCORES, serial) == GPU
    assert routes.observe(scan(3), SCREEN, GPU, SCORES, 3) == SPLIT
    assert routes.profile == "subtitle"
    for serial, now in [(4, 6), (5, 10), (6, 31), (7, 32.9)]:
        assert routes.observe(scan(serial, 22), SCREEN, SPLIT, SCORES, now) == SPLIT
    assert routes.observe(scan(8, 22), SCREEN, SPLIT, SCORES, 33) == GPU
    assert routes.profile == "dense"


def test_alternating_profiles_fallback_and_isolated_spikes_do_not_switch():
    routes = AdaptiveRoutes()
    for i in range(1, 13):
        assert routes.observe(scan(i, 1 if i % 2 else 22), SCREEN, GPU, SCORES, i) == GPU
    for i in range(13, 19):
        bad = scan(i, ocr_fallback="failed") if i % 2 else scan(i, translate_fallback="failed")
        assert routes.observe(bad, SCREEN, GPU, SCORES, i) == GPU
    for i in range(19, 30):
        assert routes.observe(scan(i, 22, 900 if i == 25 else 60), SCREEN, GPU, SCORES, i) == GPU
    assert not routes.penalties


def test_small_measured_advantage_does_not_justify_reloading_models():
    routes = AdaptiveRoutes()
    for i in range(10):
        assert routes.observe(scan(i, 4), SCREEN, SPLIT, SCORES, i) == SPLIT
    assert routes.profile == "page"  # 70 vs 80 ms is less than a 15% gain.


def test_cached_partial_and_unlike_scans_cannot_create_load_penalties():
    routes = AdaptiveRoutes()
    for i in range(16):
        stats = scan(i, ms=5000 if i == 0 or i >= 4 else 60, fresh=i < 4 or i >= 7,
                     partial=7 <= i < 10, chars=1600 if i >= 10 else 45)
        assert routes.observe(stats, SCREEN, SPLIT, SCORES, i) == SPLIT
    assert not routes.penalties
    timings = [ms for samples in routes.costs.values() for ms in samples]
    assert timings.count(5000) == 6  # Only the distinct long-text group.
    assert timings.count(60) == 3


def test_sustained_slowdown_switches_then_expires():
    routes = AdaptiveRoutes()
    for i, ms in enumerate((2000, 60, 60, 60, 190, 190)):
        assert routes.observe(scan(i, ms=ms), SCREEN, SPLIT, SCORES, i) == SPLIT
    assert routes.observe(scan(6, ms=190), SCREEN, SPLIT, SCORES, 6) == GPU
    assert routes.observe(scan(7), SCREEN, GPU, SCORES, 70) == GPU
    assert routes.observe(scan(8), SCREEN, GPU, SCORES, 97) == SPLIT


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(performance, "_cpu_name", lambda: "Test CPU")
    monkeypatch.setattr(performance, "available_threads", lambda: 12)
    return Measurements(QSettings(str(tmp_path / "bench.ini"), QSettings.IniFormat))


def test_cache_tracks_cpu_threads_parallel_mode_and_translator_family(cache):
    for r, scores in SCORES.items():
        cache.saved[cache.key(Job("pair", r.ocr, r.translate), PAIR, 4)] = scores
    cache.save()
    cache = Measurements(cache.settings)
    assert cache.pair_scores(SCORES, PAIR, 4) == SCORES
    assert cache.pair_scores(SCORES, PAIR, 2) == {GPU: SCORES[GPU]}
    assert not cache.pair_scores(SCORES, ("en", "fr"), 4)
    cache.saved[cache.key(Job("batches"), PAIR, 4)] = dict(
        parallel=True, single_ms=100, dual_ms=80)
    assert cache.pair_scores(SCORES, PAIR, 4) == {GPU: SCORES[GPU]}


def test_pair_cache_respects_ocr_families_and_anonymous_adapters(cache):
    job = Job("pair", Device("dml", 1, "session-1", "Duplicate"), CPU)
    key = cache.key(job, ("ru", "zh"), 2)
    cache.saved[key] = SCORES[SPLIT]
    assert cache.read(job, ("uk", "en"), 2) == SCORES[SPLIT]
    assert cache.read(job, ("ko", "zh"), 2) is None
    cache.reset_anonymous_devices()
    assert cache.read(job, ("ru", "zh"), 2) is None


@pytest.mark.parametrize("bad", [None, 0, -1, float("nan"), float("inf"), True, "1.2"])
def test_partial_or_malformed_pair_scores_are_ignored(cache, bad):
    job = Job("pair", ARC, CPU)
    cache.saved[cache.key(job, PAIR, 4)] = dict(SCORES[SPLIT], dense=bad)
    assert not cache.pair_scores([SPLIT], PAIR, 4)


def test_older_frame_ids_and_cached_only_scrolls_never_trigger_a_switch():
    routes = AdaptiveRoutes()
    for serial in (1, 2, 1, 2):
        assert routes.observe(scan(serial), SCREEN, GPU, SCORES, serial) == GPU
    for serial in (3, 4, 5):
        stats = scan(serial, partial=True, fresh=False)
        assert routes.observe(stats, SCREEN, GPU, SCORES, serial) == GPU
    assert routes.profile == "subtitle"
    assert routes.observe(scan(6, partial=True), SCREEN, GPU, SCORES, 6) == SPLIT
