"""Tests for the anti-loop aggregate (tickets/anti-loop-counter.md).

All rules come straight from the ticket's acceptance criteria:
- `compute_anti_loop_aggregate()` matches a direct SQLite count of
  `results.error_message LIKE '%Repetition%'` for the same run,
- `GET /api/poll` exposes `anti_loop` for the active run,
- `GET /api/runs/{id}` returns it and `load_history` shows the columns.
"""
import json

import pytest

from backend.database import get_db
from backend.database import Run, Result


def _make_run(model="m", benchmark="Fake", status="COMPLETED", params=None,
              current_index=0, total_samples=0):
    with get_db() as db:
        run = Run(model_name=model, benchmark_name=benchmark, status=status,
                  parameters=json.dumps(params or {}), current_index=current_index,
                  total_samples=total_samples)
        db.add(run)
        db.commit()
        db.refresh(run)
        return run.id


def _add_result(rid, task_id, correct, **kwargs):
    with get_db() as db:
        db.add(Result(run_id=rid, task_id=task_id, prompt="q", raw_response="r",
                      correct=correct, elapsed_time=0.1, tps=kwargs.pop("tps", 1.0),
                      ttft=0.1, thinking_tokens=kwargs.pop("thinking_tokens", 0),
                      response_tokens=kwargs.pop("response_tokens", 1), prompt_tokens=1, **kwargs))
        db.commit()


REPS = [
    ("t/rep1", "Repetition detected — model output is looping (sample skipped)",
     100, 10, 2.0),
    ("t/rep2", "Repetition detected — model output is looping (sample skipped)",
     100, 20, 2.0),
]


def _agg(rid):
    from backend.ops.stats import compute_anti_loop_aggregate
    with get_db() as db:
        return compute_anti_loop_aggregate(rid, db)


class TestAntiLoopAggregate:
    def _seed(self, max_tokens_param=100):
        rid = _make_run(status="COMPLETED", params={"max_completion_tokens": max_tokens_param})
        for task_id, err, think, resp, tps in REPS:
            _add_result(rid, task_id, False, error_message=err,
                        thinking_tokens=think, response_tokens=resp, tps=tps)
        _add_result(rid, "t/wrong", False)          # graded, no error -> not counted
        return rid

    def _direct_count(self, rid):
        """Direct SQLite count of repetition rejections for this run."""
        with get_db() as db:
            rows = db.query(Result).filter(
                Result.run_id == rid,
                Result.error_message.isnot(None),
                Result.error_message.like("%Repetition%"),
            ).all()
            return len({r.task_id for r in rows if r.task_id})

    def test_rejected_matches_sql_count(self):
        rid = self._seed()
        out = _agg(rid)
        assert out["rejected"] == self._direct_count(rid) == 2

    def test_tokens_saved_uses_max_minus_generated(self):
        rid = self._seed(max_tokens_param=100)
        out = _agg(rid)
        # rep1: max(0, 100 - 110) = 0, rep2: max(0, 100 - 120) = 0
        assert out["tokens_saved"] == 0
        rid2 = _make_run(status="COMPLETED", params={"max_completion_tokens": 1000})
        for task_id, err, think, resp, tps in REPS:
            _add_result(rid2, task_id, False, error_message=err,
                        thinking_tokens=think, response_tokens=resp, tps=tps)
        out2 = _agg(rid2)
        assert out2["rejected"] == 2
        assert out2["tokens_saved"] == (1000 - 110) + (1000 - 120)

    def test_time_saved_s_nonzero_when_tokens_positive_and_tps_present(self):
        rid = _make_run(status="COMPLETED", params={"max_completion_tokens": 1000})
        for task_id, err, think, resp, tps in REPS:
            _add_result(rid, task_id, False, error_message=err,
                        thinking_tokens=think, response_tokens=resp, tps=tps)
        out = _agg(rid)
        assert out["tokens_saved"] > 0
        assert out["time_saved_s"] > 0

    def test_time_saved_prices_tokens_at_normal_throughput(self):
        """Aborted streams are short; their TPS must not price the saving."""
        rid = _make_run(status="COMPLETED", params={"max_completion_tokens": 1000})
        _add_result(rid, "t/normal", True, tps=4.0, response_tokens=50)
        for task_id, err, think, resp, _tps in REPS:
            _add_result(rid, task_id, False, error_message=err,
                        thinking_tokens=think, response_tokens=resp, tps=100.0)
        out = _agg(rid)
        assert out["time_saved_s"] == round(out["tokens_saved"] / 4.0, 1)

    def test_latest_repetition_row_wins_for_same_task(self):
        """An in-place retry that loops again replaces the earlier attempt."""
        rid = _make_run(status="COMPLETED", params={"max_completion_tokens": 1000})
        err = "Repetition detected — model output is looping (sample skipped)"
        _add_result(rid, "t/rep", False, error_message=err,
                    thinking_tokens=0, response_tokens=900, tps=2.0)
        # In-place retry purges the old row before inserting the new attempt —
        # (run_id, task_id) is unique now, so mirror that delete-then-insert.
        with get_db() as db:
            db.query(Result).filter(Result.run_id == rid, Result.task_id == "t/rep").delete()
            db.commit()
        _add_result(rid, "t/rep", False, error_message=err,
                    thinking_tokens=0, response_tokens=400, tps=2.0)
        out = _agg(rid)
        assert out["rejected"] == 1
        assert out["tokens_saved"] == 600   # priced from the later row (1000-400)

    def test_run_without_rejections_is_zero(self):
        rid = _make_run(status="COMPLETED")
        _add_result(rid, "t/wrong", False)
        assert _agg(rid) == {"rejected": 0, "tokens_saved": 0, "time_saved_s": 0.0}


class TestAntiLoopService:
    def test_get_anti_loop_prefers_persisted_value(self):
        from backend.ops.stats import get_anti_loop
        rid = _make_run(status="COMPLETED", params={"anti_loop": {
            "rejected": 7, "tokens_saved": 111, "time_saved_s": 2.5}})
        _add_result(rid, "t/wrong", False)
        assert get_anti_loop(rid) == {
            "rejected": 7, "tokens_saved": 111, "time_saved_s": 2.5}

    def test_get_anti_loop_falls_back_to_rows(self):
        from backend.ops.stats import get_anti_loop
        rid = _make_run(status="COMPLETED", params={"max_completion_tokens": 100})
        for task_id, err, think, resp, tps in REPS:
            _add_result(rid, task_id, False, error_message=err,
                        thinking_tokens=think, response_tokens=resp, tps=tps)
        assert get_anti_loop(rid)["rejected"] == 2


class TestPollAntiLoop:
    def test_poll_payload_has_anti_loop_key(self):
        from backend import operations
        result = operations.poll()
        assert set(result["anti_loop"].keys()) == {
            "rejected", "tokens_saved", "time_saved_s"}

    def test_poll_computes_anti_loop_for_active_run(self):
        from backend import operations
        from backend.ops.state import set_active_batch
        rid = _make_run(status="RUNNING", params={"max_completion_tokens": 1000})
        for task_id, err, think, resp, tps in REPS:
            _add_result(rid, task_id, False, error_message=err,
                        thinking_tokens=think, response_tokens=resp, tps=tps)
        set_active_batch(f"alc-{rid}")
        try:
            result = operations.poll(rid)
        finally:
            set_active_batch(None)
        assert result["anti_loop"]["rejected"] == 2

    def test_poll_uses_live_tally_without_rescanning_rows(self, monkeypatch):
        """The 3s poll must read the in-memory tally, not re-scan Result rows."""
        from backend.database import Run, get_db
        from backend.ops import state
        from backend.ops.stats import _anti_loop_for_poll

        rid = _make_run(status="RUNNING", params={"max_completion_tokens": 100})
        # Two aborted samples (30 and 70 generated tokens) + one normal sample.
        for think, resp in ((20, 10), (50, 20)):
            state.update_live_stats(rid, {
                "scoring_details": {},
                "thinking_tokens": think, "response_tokens": resp,
                "_sample_meta": {"anti_loop": {"triggered": True}},
            })
        state.update_live_stats(rid, {"scoring_details": {},
                                      "thinking_tokens": 5, "response_tokens": 5})

        def _boom(*args, **kwargs):
            raise AssertionError("live tally must not scan Result rows")

        monkeypatch.setattr("backend.ops.stats.compute_anti_loop_aggregate", _boom)
        try:
            with get_db() as db:
                run = db.query(Run).filter(Run.id == rid).first()
                out = _anti_loop_for_poll(run, db)
        finally:
            state.clear_live_stats(rid)
        assert out["rejected"] == 2
        # Two aborts at a 100-token budget, 100 tokens actually generated.
        assert out["tokens_saved"] == 2 * 100 - 100


class TestRunDetailsAntiLoop:
    @pytest.fixture
    async def client(self):
        from httpx import ASGITransport, AsyncClient
        transport = ASGITransport(app=__import__("backend.main", fromlist=["app"]).app)
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
            yield c

    async def test_api_runs_details_includes_anti_loop(self, client):
        rid = _make_run(status="COMPLETED", params={"max_completion_tokens": 1000})
        for task_id, err, think, resp, tps in REPS:
            _add_result(rid, task_id, False, error_message=err,
                        thinking_tokens=think, response_tokens=resp, tps=tps)
        resp = await client.get(f"/api/runs/{rid}")
        assert resp.status_code == 200
        al = resp.json()["anti_loop"]
        assert al["rejected"] == 2
        assert al["tokens_saved"] == (1000 - 110) + (1000 - 120)

    def test_load_history_columns(self):
        from backend.ops.reads import load_history
        rid = _make_run(status="COMPLETED", params={"anti_loop": {
            "rejected": 4, "tokens_saved": 55, "time_saved_s": 1.1}})
        df, _total = load_history()
        row = df[df["Run ID"] == rid].iloc[0]
        assert int(row["Anti-loop Rejected"]) == 4
        assert int(row["Anti-loop Tokens Saved"]) == 55
        assert float(row["Anti-loop Time Saved S"]) == 1.1
