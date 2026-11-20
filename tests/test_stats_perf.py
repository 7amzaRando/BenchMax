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
