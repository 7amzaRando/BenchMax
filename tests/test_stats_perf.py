"""Perf-focused pins for the stats/details path.

Kept intentionally small and robust — no DB sleeps, no wall-clock waits, no
network. If a pin here proves flaky on a machine, delete the pin (not the
assertion's spirit) and say so in the PR/commit notes.

Pins:
  a) token-chart builder decimates 1200-sample inputs to <=500 points
     (small inputs byte-identical to the pre-decimation shape);
  b) retry_of coercion normalizes "5", 5.0 and 5 identically across the
     three probes — load_retry_chain / _retry_of_from_params /
     _find_retry_children (plus a garbage value);
  c) _compute_batch_stats_sql memo returns identical output on repeat
     calls and populates the module-level cache (no SQL sleep-based TTL
     tricks — the second call must not recompute).
"""
import json
from types import SimpleNamespace


def _fake_rows(n=1200):
    return [
        SimpleNamespace(
            id=i + 1,
            run_id=1,
            task_id=f"t/{i}",
            correct=(i % 3 != 0),
            tps=10.0 + (i % 5),
            ttft=0.3,
            thinking_tokens=i % 7,
            response_tokens=50 + (i % 13),
            prompt_tokens=10,
            scoring_details="{}",
            error_message=None,
        )
        for i in range(n)
    ]


def test_token_chart_caps_at_500_points():
    from backend.ops import stats as _stats

    df = _stats._build_aggregated_token_chart(_fake_rows(1200))
    assert len(df) <= 500
    assert list(df.columns) == ["Sample", "Thinking", "Response"]

    # Small runs are returned untouched (no bucketing, ints preserved).
    small = _fake_rows(20)
    df_small = _stats._build_aggregated_token_chart(small)
    assert len(df_small) == 20
    assert df_small["Thinking"].tolist() == [r.thinking_tokens for r in small]
    assert df_small["Response"].tolist() == [r.response_tokens for r in small]


def _seed_retry_family(get_db):
    """Parent run + one child per retry_of representation (int / float / str)."""
    from backend.database import Run

    with get_db() as db:
        parent = Run(model_name="m", benchmark_name="MMLU-Pro", status="COMPLETED",
                     current_index=1, total_samples=1, parameters="{}")
        db.add(parent)
        db.commit()
        db.refresh(parent)
        pid = parent.id
        children = {}
        for label, value in (("int", pid), ("float", float(pid)), ("str", str(pid))):
            child = Run(model_name="m", benchmark_name="MMLU-Pro", status="COMPLETED",
                        current_index=1, total_samples=1,
                        parameters=json.dumps({"retry_of": value}))
            db.add(child)
            db.commit()
            db.refresh(child)
            children[label] = child.id
        return pid, children


def test_retry_of_normalization_across_the_three_probes():
    from backend.database import get_db
    from backend.ops import stats as _stats

    pid, children = _seed_retry_family(get_db)
    with get_db() as db:
        # Probe 1 — chain walk accepts all three representations.
        for cid in children.values():
            assert _stats.load_retry_chain(cid, db) == [pid, cid]
        # Probe 2 — params parser coerces all three to int.
        for value in (pid, float(pid), str(pid)):
            assert _stats._retry_of_from_params(json.dumps({"retry_of": value})) == pid
        # Garbage is not a retry link.
        assert _stats._retry_of_from_params('{"retry_of": "abc"}') is None
        assert _stats._retry_of_from_params("not json") is None
        assert _stats._retry_of_from_params(None) is None
        # Probe 3 — LIKE pre-filter + JSON confirm finds all three.
        assert set(_stats._find_retry_children(db, pid)) == set(children.values())


def test_batch_stats_memo_returns_identical_output():
    from backend.database import Run, Result, get_db
    from backend.ops import stats as _stats

    _stats._batch_stats_memo.clear()
    try:
        with get_db() as db:
            run = Run(model_name="m", benchmark_name="MMLU-Pro", status="COMPLETED",
                      current_index=4, total_samples=4, parameters="{}")
            db.add(run)
            db.commit()
            db.refresh(run)
            rid = run.id
            for i, tk in enumerate([2, 4, 6, 100]):
                db.add(Result(run_id=rid, task_id=f"t/{i}", prompt="p",
                              correct=True, tps=10.0, ttft=0.5,
                              thinking_tokens=tk, response_tokens=0, prompt_tokens=10))
            db.commit()

            first = _stats._compute_batch_stats_sql(db, [rid])
            assert _stats._batch_stats_memo, "memo must be populated after the first call"
            second = _stats._compute_batch_stats_sql(db, [rid])
            assert first == second
            assert first[rid]["median_tokens"] == 5.0
    finally:
        # The tmp test DB reuses ids across tests; drop memo entries so a
        # same-shape re-seed in a later test can't observe stale stats.
        _stats._batch_stats_memo.clear()


def test_legacy_terminal_median_is_backfilled_once(monkeypatch):
    """A terminal run without a persisted median pays for the window sort once:
    the value is written back to run_meta_json and read on later aggregates."""
    import statistics as _statistics

    from backend.database import Run, Result, get_db
    from backend.ops import stats as _stats
    from backend.ops import stats_common as _stats_common

    _stats._batch_stats_memo.clear()
    fmean_calls = []
    real_fmean = _statistics.fmean
    monkeypatch.setattr(
        _stats_common.statistics, "fmean",
        lambda vals: (fmean_calls.append(1), real_fmean(vals))[1],
    )
    try:
        with get_db() as db:
            run = Run(model_name="m", benchmark_name="MMLU-Pro", status="COMPLETED",
                      current_index=4, total_samples=4, parameters="{}")
            db.add(run)
            db.commit()
            db.refresh(run)
            rid = run.id
            for i, tk in enumerate([2, 4, 6, 100]):
                db.add(Result(run_id=rid, task_id=f"t/{i}", prompt="p",
                              correct=True, tps=10.0, ttft=0.5,
                              thinking_tokens=tk, response_tokens=0, prompt_tokens=10))
            db.commit()

            assert _stats._compute_batch_stats_sql(db, [rid])[rid]["median_tokens"] == 5.0
            assert len(fmean_calls) == 1
            db.expire_all()
            assert db.query(Run).filter(Run.id == rid).first().get_meta()["median_tokens"] == 5.0
            # Expire the memo: the second aggregate must read the persisted
            # value instead of re-running the window sort.
            _stats._batch_stats_memo.clear()
            assert _stats._compute_batch_stats_sql(db, [rid])[rid]["median_tokens"] == 5.0
            assert len(fmean_calls) == 1
    finally:
        _stats._batch_stats_memo.clear()


def test_stats_paths_agree_on_the_same_rows():
    """SQL, in-memory row and live-counter paths apply one spec.

    Rows: two graded samples (one with prompt_tokens=0), one skipped sample and
    one composite rollup row. Every shared field must match; the only allowed
    divergence is the live ``skipped`` count (skipped rows never enter the live
    fold) and it is documented in backend/ops/stats_common.py.
    """
    from types import SimpleNamespace

    from backend.database import Run, Result, get_db
    from backend.ops import state as _state
    from backend.ops import stats as _stats

    row_defs = [
        # graded, with prompt tokens
        dict(task_id="t/1", correct=True, tps=10.0, ttft=0.5, prompt_tokens=100,
             thinking_tokens=3, response_tokens=7, scoring_details="{}"),
        # graded, no prompt tokens: must not pull avg_prompt_tps toward 0
        dict(task_id="t/2", correct=False, tps=20.0, ttft=0.25, prompt_tokens=0,
             thinking_tokens=0, response_tokens=5, scoring_details="{}"),
        # skipped: excluded everywhere, counted once
        dict(task_id="t/3", correct=False, tps=99.0, ttft=9.0, prompt_tokens=9,
             thinking_tokens=900, response_tokens=100,
             scoring_details='{"skipped": true, "skip_reason": "docker_unavailable"}'),
        # composite rollup: excluded, but NOT a skip
        dict(task_id="personal_bms_score", correct=True, tps=50.0, ttft=1.0,
             prompt_tokens=1, thinking_tokens=0, response_tokens=0,
             scoring_details="{}"),
    ]
    with get_db() as db:
        run = Run(model_name="m", benchmark_name="MMLU-Pro", status="COMPLETED",
                  current_index=4, total_samples=4, parameters="{}")
        db.add(run)
        db.commit()
        db.refresh(run)
        rid = run.id
        for d in row_defs:
            db.add(Result(run_id=rid, **d))
        db.commit()
        sql_stats = _stats._compute_batch_stats_sql(db, [rid])[rid]

    row_stats = _stats._compute_result_stats([SimpleNamespace(**d) for d in row_defs])
    shared = ("avg_tps", "avg_ttft", "avg_prompt_tps", "avg_tokens",
              "median_tokens", "accuracy", "correct", "total", "skipped",
              "total_tk", "think_tk", "resp_tk")
    assert {k: sql_stats[k] for k in shared} == {k: row_stats[k] for k in shared}
    assert sql_stats["skipped"] == 1          # the rollup row is not a skip
    assert sql_stats["total"] == 2
    assert sql_stats["avg_prompt_tps"] == 200.0  # prompt_tokens=0 row not diluted in

    _state.clear_live_stats(rid)
    try:
        for d in row_defs:
            _state.update_live_stats(rid, {
                **{k: d[k] for k in ("correct", "tps", "ttft", "prompt_tokens",
                                    "thinking_tokens", "response_tokens", "task_id")},
                "scoring_details": json.loads(d["scoring_details"]),
            })
        live = _state.live_stats_to_display(_state.get_live_stats(rid))
    finally:
        _state.clear_live_stats(rid)
    for key in ("avg_tps", "avg_ttft", "avg_prompt_tps", "avg_tokens",
                "median_tokens", "accuracy", "correct", "total", "total_tk"):
        assert live[key] == sql_stats[key], key
    # Documented divergence: skipped rows never enter the live fold.
    assert live["skipped"] == 0
