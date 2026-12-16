"""Group benchmark eligibility, per-candidate validation and resource cleanup."""
from types import SimpleNamespace

import pytest

from linguaglass import batch_tuning as tune, cpu_runtime


@pytest.mark.parametrize("threads", [True, 0, 1, 5, -1])
def test_reject_invalid_or_unavailable_worker_budget(monkeypatch, threads):
    monkeypatch.setattr(cpu_runtime, "available_threads", lambda: 4)
    monkeypatch.setattr(tune, "_measure", lambda *_: pytest.fail("unexpected benchmark"))
    with pytest.raises(ValueError):
        tune.tune_groups(threads)


@pytest.mark.parametrize("threads,expected", [
    (2, []),
    (3, ["2+1", "1+1+1"]),
    (4, ["2+1+1", "1+1+1+1"]),
    (5, ["3+2", "2+2+1", "2+1+1+1"]),
    (8, ["3+3+2", "2+2+2+2"]),
])
def test_equal_budget_larger_groups_first_and_native_even_dual(monkeypatch, threads, expected):
    calls = []

    def native(n, parallel):
        assert n == threads
        calls.append("dual" if parallel else "single")
        return 90. if parallel else 100.

    def grouped(groups):
        assert sum(groups) == threads
        calls.append("+".join(map(str, groups)))
        return 123.4567

    monkeypatch.setattr(cpu_runtime, "available_threads", lambda: 8)
    monkeypatch.setattr(tune, "_measure", native)
    monkeypatch.setattr(tune, "_measure_groups", grouped)
    result = tune.tune_groups(threads)
    even = threads % 2 == 0
    assert calls == ["single"] + (["dual"] if even else []) + expected
    assert result == {"single_ms": 100., "dual_ms": 90. if even else None, "parallel": even,
                      "group_scores": dict.fromkeys(expected, 123.457)}


@pytest.mark.parametrize("dual,expected", [(90., True), (90.1, False), (None, False)])
def test_native_gate_and_failed_candidate_do_not_hide_other_scores(monkeypatch, dual, expected):
    def measure(n, parallel):
        if parallel and dual is None:
            raise RuntimeError("native dual failed")
        return dual if parallel else 100.

    def grouped(groups):
        if len(groups) == 3:
            raise MemoryError()
        return 50.

    monkeypatch.setattr(cpu_runtime, "available_threads", lambda: 4)
    monkeypatch.setattr(tune, "_measure", measure)
    monkeypatch.setattr(tune, "_measure_groups", grouped)
    assert tune.tune_groups(4) == {"single_ms": 100., "dual_ms": dual, "parallel": expected,
                                   "group_scores": {"1+1+1+1": 50.}}


@pytest.mark.parametrize("fault", ["", "used", "active", "invalid", "cache", "error"])
def test_group_measurement_checks_every_round_and_closes(monkeypatch, fault):
    now, calls, closed = [0.], [], []
    durations = iter([10., .04, .07, .01])
    config = (2, 1)
    model = SimpleNamespace(device="cpu", active_groups=config, last_used_groups=config,
                            cache_hits=0, translated_lines=0, close=lambda: closed.append(True))

    def create(source, target, groups, *, cache_size):
        assert (source, target, groups, cache_size) == ("en", "zh", config, 0)
        return model

    def translate(rows):
        calls.append(tuple(rows))
        model.translated_lines += len(rows)
        now[0] += next(durations)
        if len(calls) == 3:
            if fault == "error":
                raise RuntimeError("group unavailable")
            if fault == "used":
                model.last_used_groups = (2,)
            if fault == "active":
                model.active_groups = (2,)
            if fault == "invalid":
                return ["重复"] * len(rows)
            if fault == "cache":
                model.cache_hits = 1
        return [f"译文{i}" for i in range(len(rows))]

    model.translate = translate
    monkeypatch.setattr(tune, "GroupTranslator", create)
    monkeypatch.setattr(tune, "perf_counter", lambda: now[0])
    if fault:
        with pytest.raises(RuntimeError):
            tune._measure_groups(config)
    else:
        assert tune._measure_groups(config) == pytest.approx(40.)
        assert calls == [tune._ROWS] * 4
    assert closed == [True]
