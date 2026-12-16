"""CPU group scheduling, resource limits and partial failure recovery."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import threading

import pytest

from linguaglass import group_translation as groups
from linguaglass.batch_tuning import _ROWS


@pytest.fixture
def engines(monkeypatch):
    loaded = []

    class FakeTranslator:
        def __init__(self, *, source, target, device, threads, cache_size):
            assert device == "cpu" and cache_size == 0
            self.pair, self.threads = (source, target), threads
            self.calls = []
            loaded.append(self)

        def translate(self, rows):
            self.calls.append(tuple(rows))
            return ["译" + row for row in rows]

    monkeypatch.setattr(groups, "LocalTranslator", FakeTranslator)
    monkeypatch.setattr(groups, "available_threads", lambda: 16)
    monkeypatch.setattr(groups, "_available_bytes", lambda: 16 << 30)
    return loaded


@pytest.mark.parametrize("config", [(), (1,), (1, 2, 3, 4, 5), (1, -1), (0, 2),
                                    (1, True), (2.0, 1), (1, "2"), None])
def test_reject_invalid_groups_before_loading(engines, config):
    with pytest.raises(ValueError):
        groups.GroupTranslator("en", "zh", config)
    assert not engines


def test_single_row_and_cache_do_not_load_unused_groups(engines):
    with closing(groups.GroupTranslator("ja", "en", (2, 3, 1), cache_size=2)) as model:
        assert (model.device, model.device_index) == ("cpu", 0)
        assert model.translate([]) == []
        assert model.last_used_groups == ()
        assert model.translate([" ", " a  b ", "a b", ""]) == ["", "译a b", "译a b", ""]
        assert model.translate(["a b", "c"]) == ["译a b", "译c"]
        assert model.last_used_groups == (2,)
        assert "最多 3 组" in model.backend and "本批 1 组" in model.backend
        assert model.cache_hits == 1 and model.translated_lines == 2
        assert len(engines) == 1 and engines[0].calls == [("a b",), ("c",)]
        assert model.translate(["c", "d", "e"]) == ["译c", "译d", "译e"]
        assert model.last_used_groups == (2, 3)
        assert [m.threads for m in engines] == [2, 3]
        assert all(m.pair == ("ja", "en") for m in engines)
        assert model.translate(["a b"]) == ["译a b"]
        assert model.cache_hits == 2 and model.translated_lines == 5
        assert model.active_groups == (2, 3, 1) and "2+3+1" in model.backend
        assert model.translate(["a b"]) == ["译a b"]
        assert model.last_used_groups == () and "本批 0 组" in model.backend


@pytest.mark.parametrize("config", [(2, 3), (2, 3, 1), (2, 3, 1, 2)])
def test_groups_overlap_take_pending_work_and_keep_source_order(monkeypatch, engines, config):
    with closing(groups.GroupTranslator("en", "zh", config)) as model:
        barrier = threading.Barrier(len(config), timeout=5)
        finished = threading.Event()
        original = groups.LocalTranslator.translate

        def run(engine, rows):
            if not engine.calls:
                barrier.wait()
            if engine is engines[0]:
                assert finished.wait(5)
            result = original(engine, rows)
            if len(config) == 4 or len(engine.calls) > 1:
                finished.set()
            return result

        monkeypatch.setattr(groups.LocalTranslator, "translate", run)
        rows = list(reversed(_ROWS)) + [_ROWS[2], " "]
        assert model.translate(rows) == ["译" + row.strip() if row.strip() else "" for row in rows]
        assert [m.threads for m in engines] == list(config)
        assert model.active_groups == model.last_used_groups == config and model.translated_lines == 8
        assert len(engines[0].calls) == 1 and all(m.calls for m in engines)
        assert Counter(row for m in engines for call in m.calls for row in call) == Counter(_ROWS)


@pytest.mark.parametrize("limit,expected", [(1, (1,)), (4, (2,)), (5, (2, 3))])
def test_affinity_shrink_keeps_a_working_first_group(monkeypatch, engines, limit, expected):
    monkeypatch.setattr(groups, "available_threads", lambda: limit)
    with closing(groups.GroupTranslator("en", "zh", (2, 3, 1))) as model:
        assert model.translate(list(_ROWS)) == ["译" + row for row in _ROWS]
        assert tuple(m.threads for m in engines) == model.active_groups == expected
        assert "线程不足" in model.backend


@pytest.mark.parametrize("available", [None, 0, 2 << 30])
def test_large_model_requires_extra_headroom(monkeypatch, engines, available):
    monkeypatch.setattr(groups, "_available_bytes", lambda: available)
    with closing(groups.GroupTranslator("ja", "zh", (2, 3, 1))) as model:
        assert model.translate(["a", "b", "c"]) == ["译a", "译b", "译c"]
        assert model.active_groups == (2,) and len(engines) == 1
        assert "内存" in model.backend


def test_recheck_memory_before_each_load_and_under_pressure(monkeypatch, engines):
    readings = iter([8 << 30, 1 << 30, 100 << 20])
    monkeypatch.setattr(groups, "_available_bytes", lambda: next(readings))
    with closing(groups.GroupTranslator("ja", "zh", (2, 3, 1))) as model:
        assert model.translate(["a", "b", "c"]) == ["译a", "译b", "译c"]
        assert model.active_groups == (2, 3) and len(engines) == 2
        assert model.translate(["d"]) == ["译d"]
        assert model.active_groups == (2,) and model._models == engines[:1]


def test_secondary_load_failure_is_not_retried_each_frame(monkeypatch, engines):
    with closing(groups.GroupTranslator("en", "zh", (2, 3, 1))) as model:
        attempts = []

        def fail(count):
            attempts.append(count)
            raise MemoryError()

        monkeypatch.setattr(model, "_load", fail)
        for _ in range(2):
            assert model.translate(["a", "b", "c"]) == ["译a", "译b", "译c"]
        assert model.active_groups == (2,) and attempts == [3] and "内存" in model.backend


@pytest.mark.parametrize("bad", [2, 3, 1])
def test_retry_only_incomplete_rows_and_retire_failed_group(monkeypatch, engines, bad):
    original = groups.LocalTranslator.translate

    def translate(engine, rows):
        if engine.threads == bad:
            if bad == 2:
                raise RuntimeError("backend failed")
            return [] if bad == 3 else [""] * len(rows)
        return original(engine, rows)

    monkeypatch.setattr(groups.LocalTranslator, "translate", translate)
    with closing(groups.GroupTranslator("en", "zh", (2, 3, 1))) as model:
        assert model.translate(list(_ROWS)) == ["译" + row for row in _ROWS]
        assert Counter(row for m in engines for call in m.calls for row in call) == Counter(_ROWS)
        surviving = tuple(n for n in (2, 3, 1) if n != bad)
        assert model.active_groups == model.last_used_groups == surviving
        assert "失败" in model.backend
        assert model.translate(["another"]) == ["译another"]
        assert model.last_used_groups == surviving[:1]


def test_unrecoverable_failure_surfaces_to_pipeline(monkeypatch, engines):
    monkeypatch.setattr(groups.LocalTranslator, "translate", lambda *_: [])
    with closing(groups.GroupTranslator("en", "zh", (2, 3))) as model:
        with pytest.raises(RuntimeError, match="所有"):
            model.translate(["a", "b"])
        assert model.translated_lines == 0


@pytest.mark.parametrize("rows", [["one"], ["one", "two"]])
def test_idle_loaded_worker_recovers_when_every_scheduled_group_fails(monkeypatch, engines, rows):
    with closing(groups.GroupTranslator("en", "zh", (2, 3, 1))) as model:
        model.translate(["a", "b", "c"])
        for engine in engines[:len(rows)]:
            monkeypatch.setattr(engine, "translate", lambda _: [])
        assert model.translate(rows) == ["译" + row for row in rows]
        assert model.active_groups == (2, 3, 1)[len(rows):]
        assert model.last_used_groups == model.active_groups[:1]
        assert len(engines) == 3


def test_idle_eviction_keeps_the_selected_groups_and_close_is_final(engines):
    model = groups.GroupTranslator("en", "zh", (2, 3, 1))
    with closing(model):
        model.translate(["a", "b", "c"])
        model._timer.cancel()
        model._last_used[2] -= groups._IDLE_SECONDS
        model._release_idle()
        assert model._models == engines[:2]
        model._timer.cancel()
        model._last_used[1] -= groups._IDLE_SECONDS
        model._release_idle()
        assert model._models == engines[:1] and model.active_groups == (2, 3, 1)
        model.translate(["c", "d"])
        assert [m.threads for m in engines] == [2, 3, 1, 3]
    assert model._timer is None and not model._models
    model.close()
    with pytest.raises(RuntimeError, match="已释放"):
        model.translate(["a"])


def test_close_waits_for_active_workers(monkeypatch, engines):
    model = groups.GroupTranslator("en", "zh", (2, 3))
    started, closing_now, proceed = threading.Event(), threading.Event(), threading.Event()
    original = engines[0].translate

    def blocked(rows):
        started.set()
        assert proceed.wait(5)
        return original(rows)

    def stop():
        closing_now.set()
        model.close()

    monkeypatch.setattr(engines[0], "translate", blocked)
    with closing(model), ThreadPoolExecutor(max_workers=2) as pool:
        result = pool.submit(model.translate, ["a", "b"])
        try:
            assert started.wait(5)
            stopped = pool.submit(stop)
            assert closing_now.wait(5) and not stopped.done()
        finally:
            proceed.set()
        assert result.result(5) == ["译a", "译b"]
        stopped.result(5)
        assert not model._models and model._timer is None


def test_real_cpu_groups_english_to_chinese():
    if (groups.available_threads() < 6 or not (groups.default_model_dir() / "model/model.bin").is_file()
            or (groups._available_bytes() or 0) < 2 * groups._load_budget(("en", "zh"))):
        pytest.skip("Offline model or CPU group resources unavailable")
    with closing(groups.GroupTranslator("en", "zh", (2, 3, 1))) as model:
        assert "门" in model.translate([_ROWS[0]])[0] and len(model._models) == 1
        values = model.translate(list(_ROWS))
        assert len(set(values)) == 8 and "门" in values[0] and "图书馆" in values[2]
        assert model.active_groups == model.last_used_groups == (2, 3, 1)
        assert [m.translated_lines > 0 for m in model._models] == [True] * 3
        assert model.cache_hits == 0 and model.translated_lines == 9
