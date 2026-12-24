"""Retry-failed-samples feature: in-place re-score (no child runs).

Covers:
- backend/ops/lifecycle.py::retry_failed_samples (in-place reset, guards, busy server, cancel-restore)
- backend/benchmarks/base.py::_open_run retry filter + stale-row purge, finalization restore
- backend/ops/stats.py chain helpers (legacy chains still merge) + params-based retry_count
- backend/api.py POST /run/{id}/retry-failed (201/404/409)
- cli.py retry-failed parser wiring, mcp EXPECTED_TOOLS pin
"""
import asyncio
import json
import logging
from unittest.mock import MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from backend.database import Run, Result, get_db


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
                      correct=correct, elapsed_time=0.1, tps=1.0, ttft=0.1,
                      thinking_tokens=0, response_tokens=1, prompt_tokens=1, **kwargs))
        db.commit()


def _seed_parent(failed_ids, ok_ids=(), params=None):
    """COMPLETED parent with the given failed/ok task ids. Returns run id."""
    rid = _make_run(status="COMPLETED", params=params,
                    current_index=len(failed_ids) + len(list(ok_ids)),
                    total_samples=len(failed_ids) + len(list(ok_ids)))
    for t in failed_ids:
        _add_result(rid, t, False)
    for t in ok_ids:
        _add_result(rid, t, True)
    return rid


class TestRetryLifecycle:
    def test_retries_in_place_no_child_run(self):
        from backend.ops.lifecycle import retry_failed_samples
        parent = _seed_parent(["t/a", "t/b", "t/c"], ok_ids=["t/ok"], params={
            "temperature": 0.3, "max_completion_tokens": 1024,
            "system_prompt": "sys", "quick_test": True, "api_url": "http://x/v1",
        })
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=MagicMock()) as starter:
            out = retry_failed_samples(parent)
        assert out["run_id"] == parent          # same run, not a child
        assert out["parent_run_id"] is None     # kept for API back-compat
        assert out["retried"] == 3
        assert "in run" in out["message"]
        with get_db() as db:
            run = db.query(Run).filter(Run.id == parent).first()
            assert run.status == "RUNNING"      # drain started it (mocked thread)
            assert run.batch_id is None
            assert run.current_index == 0
            assert run.total_samples == 4       # restored only at finalization
            p = run.get_parameters()
            assert p["retry_in_place"] is True
            assert p["retry_task_ids"] == ["t/a", "t/b", "t/c"]
            assert p["original_total_samples"] == 4
            assert p["original_current_index"] == 4
            assert p["retry_count"] == 1
            assert "retry_of" not in p
            assert p["temperature"] == 0.3
            assert p["max_completion_tokens"] == 1024
            assert p["system_prompt"] == "sys"
            assert p["quick_test"] is True
            # No second Run row was created for the retry.
            assert db.query(Run).filter(Run.id != parent).count() == 0
        starter.assert_called_once()

    def test_second_retry_increments_retry_count(self):
        from backend.ops.lifecycle import retry_failed_samples
        parent = _seed_parent(["t/x"], ok_ids=["t/ok"], params={"retry_count": 1, "last_retry_at": "2026-01-01T00:00:00+00:00"})
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=MagicMock()):
            out = retry_failed_samples(parent)
        with get_db() as db:
            p = db.query(Run).filter(Run.id == parent).first().get_parameters()
            assert p["retry_count"] == 2
            assert out["run_id"] == parent

    def test_aggregate_pseudo_ids_excluded(self):
        from backend.ops.lifecycle import retry_failed_samples
        parent = _seed_parent(["lite_bms_score", "personal_bms_score", "t/real"])
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=MagicMock()):
            retry_failed_samples(parent)
        with get_db() as db:
            p = db.query(Run).filter(Run.id == parent).first().get_parameters()
            assert p["retry_task_ids"] == ["t/real"]

    def test_failed_rows_are_collected_once(self):
        from backend.ops.lifecycle import retry_failed_samples
        rid = _make_run(status="COMPLETED")
        _add_result(rid, "t/x", False)
        _add_result(rid, "t/y", False)
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=MagicMock()):
            retry_failed_samples(rid)
        with get_db() as db:
            p = db.query(Run).filter(Run.id == rid).first().get_parameters()
            assert p["retry_task_ids"] == ["t/x", "t/y"]

    def test_no_failures_raises(self):
        from backend.ops.errors import RunStateError
        from backend.ops.lifecycle import retry_failed_samples
        rid = _seed_parent([], ok_ids=["t/ok"])
        with pytest.raises(RunStateError):
            retry_failed_samples(rid)

    def test_missing_run_raises(self):
        from backend.ops.errors import RunNotFoundError
        from backend.ops.lifecycle import retry_failed_samples
        with pytest.raises(RunNotFoundError):
            retry_failed_samples(999999)

    @pytest.mark.parametrize("status", ["PENDING", "RUNNING", "PAUSED"])
    def test_active_parent_raises(self, status):
        from backend.ops.errors import RunStateError
        from backend.ops.lifecycle import retry_failed_samples
        rid = _make_run(status=status)
        _add_result(rid, "t/f", False)
        with pytest.raises(RunStateError, match="still"):
            retry_failed_samples(rid)

    def test_runtime_generated_raises(self):
        from backend.ops.errors import RunStateError
        from backend.ops.lifecycle import retry_failed_samples
        rid = _make_run(benchmark="NIAHS", status="COMPLETED")
        _add_result(rid, "niahs/run0", False)
        with pytest.raises(RunStateError, match="NIAHS"):
            retry_failed_samples(rid)

    def test_busy_server_queues_retry(self):
        from backend.ops.lifecycle import retry_failed_samples
        from backend.ops.state import _resume_queue, _resume_queue_lock
        parent = _seed_parent(["t/f"])
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=None):
            out = retry_failed_samples(parent)
        with get_db() as db:
            assert db.query(Run).filter(Run.id == out["run_id"]).first().status == "PENDING"
        assert out["run_id"] == parent
        assert "queued" in out["message"].lower()
        with _resume_queue_lock:
            entry = next(e for e in _resume_queue if e["run_id"] == parent)
            assert entry["previous_status"] == "COMPLETED"
            assert entry["params_snapshot"] is not None
            assert entry["previous_current_index"] == 1
            assert entry["previous_total_samples"] == 1

    def test_cancel_retry_restores_run_exactly(self):
        from backend.ops.lifecycle import retry_failed_samples, cancel_queued_resume
        params = {"temperature": 0.7, "quick_test": False, "api_url": "http://x/v1"}
        parent = _seed_parent(["t/f"], ok_ids=["t/ok"], params=params)
        snapshot = None
        with get_db() as db:
            snapshot = db.query(Run).filter(Run.id == parent).first().parameters
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=None):
            retry_failed_samples(parent)
        msg = cancel_queued_resume(parent)
        assert "not start" in msg
        with get_db() as db:
            run = db.query(Run).filter(Run.id == parent).first()
            assert run.status == "COMPLETED"           # visible again, not PAUSED
            assert run.current_index == 2
            assert run.total_samples == 2
            assert run.parameters == snapshot           # retry keys gone
            # Old rows untouched (purge only happens at pass start)
            rows = db.query(Result).filter(Result.run_id == parent).all()
            assert {r.task_id for r in rows} == {"t/f", "t/ok"}
            assert not any(json.loads(r.scoring_details or "{}").get("retry_in_place") for r in rows)


    def test_cancel_per_type_retry_restores_params_snapshot(self):
        from backend.ops.lifecycle import retry_failed_samples, cancel_queued_resume
        params = {"temperature": 0.2, "quick_test": False, "api_url": "http://x/v1"}
        rid = _make_run(status="COMPLETED", params=params, current_index=0, total_samples=0)
        _add_result(rid, "t/rep", False, error_message="Repetition detected — model output is looping (sample skipped)",
                    scoring_details=json.dumps({"repetition": {"phase": "reasoning"}}))
        _add_result(rid, "t/ok", True)
        _add_result(rid, "t/wrong", False)
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            run.total_samples = 3
            run.current_index = 3
            db.commit()
            snapshot = run.parameters
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=None):
            retry_failed_samples(rid, failure_types=["repetition"])
        with get_db() as db:
            p = db.query(Run).filter(Run.id == rid).first().get_parameters()
            assert p["retry_failure_types"] == ["repetition"]
        cancel_queued_resume(rid)
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            assert run.status == "COMPLETED"
            assert run.parameters == snapshot           # retry_failure_types gone
            assert run.current_index == 3
            assert run.total_samples == 3
            assert "retry_failure_types" not in run.get_parameters()


class TestFailureClassifier:
    """backend/ops/failures.py::classify_failure — one bucket per failed row."""

    def test_each_bucket(self):
        from backend.ops.failures import classify_failure
        rep = "Repetition detected — model output is looping (sample skipped)"
        assert classify_failure(None, rep) == "repetition"
        assert classify_failure(json.dumps({"repetition": {"triggered_by": "A"}}), "") == "repetition"
        assert classify_failure(json.dumps({"skipped": True}), "") == "skipped"
        assert classify_failure(None, "Execution error: Docker daemon is not running.") == "skipped"
        assert classify_failure(None, "Execution error: Docker image not available — build with ...") == "skipped"
        assert classify_failure(None, "No answer — model output was cut off mid-thinking") == "no_answer"
        assert classify_failure(None, "Empty response") == "no_answer"
        assert classify_failure(None, "No valid code extracted") == "extraction"
        assert classify_failure(None, "No valid Python code extracted") == "extraction"
        assert classify_failure(None, "Code preparation failed: empty or invalid response") == "extraction"
        assert classify_failure(None, "Could not parse the JSON grid") == "extraction"
        assert classify_failure(None, "Execution timed out") == "execution"
        assert classify_failure(None, "Timeout (120s)") == "execution"
        assert classify_failure(None, "AssertionError: False is not true") == "execution"
        assert classify_failure(None, None) == "wrong_answer"
        assert classify_failure(None, "") == "wrong_answer"
        assert classify_failure(None, "   ") == "wrong_answer"
        assert classify_failure("{}", "") == "wrong_answer"
        # Unknown legacy string / malformed JSON -> other.
        assert classify_failure(None, "Expected B, got A") == "other"
        assert classify_failure("not json", "some legacy failure") == "other"

    def test_accepts_parsed_dict(self):
        from backend.ops.failures import classify_failure
        assert classify_failure({"skipped": True, "skip_reason": "docker_unavailable"}, None) == "skipped"
        assert classify_failure({"repetition": {"phase": "answer"}}, None) == "repetition"

    def test_precedence(self):
        from backend.ops.failures import classify_failure
        # repetition beats everything, even a skipped marker + Docker error.
        assert classify_failure(
            json.dumps({"skipped": True}),
            "Repetition detected — Docker daemon is not running",
        ) == "repetition"
        # skipped beats no_answer/extraction/execution markers.
        assert classify_failure(
            json.dumps({"skipped": True}),
            "No answer — No valid code extracted",
        ) == "skipped"
        assert classify_failure(None, "Docker execution failed: timed out") == "skipped"
        # no_answer beats extraction.
        assert classify_failure(None, "No answer — No valid code extracted") == "no_answer"
        # extraction beats execution.
        assert classify_failure(None, "Could not parse: timed out") == "extraction"
        # an empty error is wrong_answer, never execution/other.
        assert classify_failure(None, None) == "wrong_answer"


class TestRetryByFailureType:
    """retry_failed_samples(failure_types=...) selection + validation."""

    _SEED = [
        ("t/rep1", "Repetition detected — model output is looping (sample skipped)", {"repetition": {"phase": "reasoning"}}),
        ("t/rep2", "Repetition detected — model output is looping (sample skipped)", {"repetition": {"phase": "answer"}}),
        ("t/skip", "Execution error: Docker daemon is not running.", {"skipped": True}),
        ("t/noans", "No answer — model output was cut off mid-thinking", None),
        ("t/extract", "No valid code extracted", None),
        ("t/exec", "Execution timed out", None),
        ("t/other", "Expected B, got A", None),
    ]

    def _seed_mixed(self):
        rid = _make_run(status="COMPLETED", current_index=8, total_samples=8)
        for task_id, err, details in self._SEED:
            _add_result(rid, task_id, False, error_message=err,
                        scoring_details=json.dumps(details) if details else None)
        _add_result(rid, "t/wrong", False)          # graded wrong: no error message
        _add_result(rid, "t/ok", True)              # passed — never selected
        return rid

    @staticmethod
    def _retry(rid, **kwargs):
        from backend.ops.lifecycle import retry_failed_samples
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=MagicMock()):
            return retry_failed_samples(rid, **kwargs)

    @staticmethod
    def _task_ids(rid):
        with get_db() as db:
            return db.query(Run).filter(Run.id == rid).first().get_parameters().get("retry_task_ids")

    def _reset(self, rid):
        with get_db() as db:
            db.query(Run).filter(Run.id == rid).update({"status": "COMPLETED"})
            db.commit()

    def test_repetition_only_selects_repetition_rows(self):
        rid = self._seed_mixed()
        out = self._retry(rid, failure_types=["repetition"])
        assert out["retried"] == 2
        assert self._task_ids(rid) == ["t/rep1", "t/rep2"]
        with get_db() as db:
            params = db.query(Run).filter(Run.id == rid).first().get_parameters()
            assert params["retry_failure_types"] == ["repetition"]
        # Cross-check against a direct SQLite query over the same run's rows.
        with get_db() as db:
            rep_ids = {
                r.task_id for r in db.query(Result).filter(Result.run_id == rid).all()
                if (r.error_message or "").startswith("Repetition detected")
            }
        assert set(self._task_ids(rid)) == rep_ids
        assert out["retried"] == len(rep_ids)

    def test_skipped_equals_only_skipped(self):
        rid = self._seed_mixed()
        self._retry(rid, only_skipped=True)
        by_flag = self._task_ids(rid)
        self._reset(rid)
        self._retry(rid, failure_types=["skipped"])
        by_type = self._task_ids(rid)
        assert by_flag == by_type == ["t/skip"]

    def test_multiple_types_union_selects_both_types(self):
        rid = self._seed_mixed()
        out = self._retry(rid, failure_types=["no_answer", "extraction"])
        assert out["retried"] == 2
        # Row order is not contractual: the selection query has no ORDER BY, so
        # it follows whatever index SQLite picks. After the schema-v7 migration
        # dropped the redundant run_id index, that is the (run_id, task_id)
        # unique index. Assert the union, not an incidental scan order.
        assert set(self._task_ids(rid)) == {"t/noans", "t/extract"}

    def test_no_filter_retries_all_failed(self):
        rid = self._seed_mixed()
        out = self._retry(rid)
        assert out["retried"] == 8
        p = self._task_ids(rid)
        assert "t/ok" not in p
        assert "t/wrong" in p
        with get_db() as db:
            params = db.query(Run).filter(Run.id == rid).first().get_parameters()
            assert "retry_failure_types" not in params

    def test_empty_list_retries_all_failed(self):
        rid = self._seed_mixed()
        out = self._retry(rid, failure_types=[])
        assert out["retried"] == 8

    def test_unknown_type_raises_without_mutation(self):
        from backend.ops.errors import RunStateError
        rid = self._seed_mixed()
        with get_db() as db:
            before = db.query(Run).filter(Run.id == rid).first()
            snapshot = before.parameters
            status, index, total = before.status, before.current_index, before.total_samples
        with pytest.raises(RunStateError) as exc:
            self._retry(rid, failure_types=["repitition"])
        msg = str(exc.value)
        assert "repitition" in msg
        for valid in ("repetition", "skipped", "wrong_answer", "other"):
            assert valid in msg
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            assert run.status == status
            assert run.parameters == snapshot
            assert run.current_index == index
            assert run.total_samples == total
            assert "retry_task_ids" not in run.get_parameters()

    def test_empty_selection_raises_without_mutation(self):
        from backend.ops.errors import RunStateError
        rid = _make_run(status="COMPLETED")
        _add_result(rid, "t/wrong", False)          # wrong_answer only
        with get_db() as db:
            snapshot = db.query(Run).filter(Run.id == rid).first().parameters
        with pytest.raises(RunStateError, match="repetition"):
            self._retry(rid, failure_types=["repetition"])
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            assert run.status == "COMPLETED"
            assert run.parameters == snapshot


class TestOpenRunFilter:
    def _bench(self, dataset):
        from backend.benchmarks.base import BaseBenchmark

        class FakeBench(BaseBenchmark):
            def load_dataset(self):
                return list(dataset)

            async def evaluate_sample(self, sample, params, model_name):
                raise AssertionError("not expected in filter tests")
        return FakeBench

    def _run_open(self, dataset, params, seed_rows=()):
        import backend.database as dbmod
        # Mirror the real flow: retry_failed_samples stores the one-shot keys
        # on the run row, and the benchmark thread re-reads them from there.
        rid = _make_run(status="PENDING", params=params)
        for t in seed_rows:
            _add_result(rid, t, False)
        sess = dbmod.SessionLocal()
        try:
            bench = self._bench(dataset)(sess, MagicMock())
            return rid, bench._open_run(rid, dict(params))
        finally:
            sess.close()

    def test_filters_to_retry_ids(self):
        dataset = [{"task_id": f"t/{i}"} for i in range(5)]
        rid, out = self._run_open(dataset, {"retry_task_ids": ["t/1", "t/3"]})
        assert out is not None
        run, ds, start_index, model_name, run_logger = out
        assert run.total_samples == 2
        assert [s["task_id"] for s in ds] == ["t/1", "t/3"]  # order preserved
        assert start_index == 0

    def test_retry_in_place_keeps_rows_open_replaces_at_flush(self):
        """Merge-safe retry: _open_run no longer purges the stale failed
        rows up front; the stale rows are replaced atomically at flush time.
        A crash/halt mid-pass therefore keeps the not-yet-re-scored old rows."""
        dataset = [{"task_id": f"t/{i}"} for i in range(4)]
        rid, out = self._run_open(
            dataset,
            {"retry_task_ids": ["t/1", "t/3"], "retry_in_place": True,
             "original_total_samples": 4, "original_current_index": 4},
            seed_rows=["t/0", "t/1", "t/2", "t/3"],
        )
        assert out is not None
        with get_db() as db:
            rows = {r.task_id for r in db.query(Result).filter(Result.run_id == rid).all()}
            assert rows == {"t/0", "t/1", "t/2", "t/3"}   # nothing purged at open

    def test_retry_in_place_flush_replaces_stale_rows(self):
        """End-to-end merge-safe pass: stale failed rows are replaced by the
        re-scored rows, success rows are left untouched, and the replacement
        is atomic with the flush that writes the new row."""
        from backend.ops.lifecycle import retry_failed_samples
        from backend.benchmarks.base import BaseBenchmark

        rid = _seed_parent(["t/1", "t/3"], ok_ids=["t/0", "t/2"])

        class FakeBench(BaseBenchmark):
            def load_dataset(self):
                return list(TestRetryInPlaceFinalize._dataset(4))

            async def evaluate_sample(self, sample, params, model_name):
                return {"prompt": "q", "raw_response": "new-r", "extracted_code": "",
                        "correct": True, "error_message": "",
                        "elapsed_time": 0.1, "tps": 1.0, "ttft": 0.1,
                        "thinking_tokens": 0, "response_tokens": 1}

        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=None):
            out = retry_failed_samples(rid)
        assert out["run_id"] == rid

        with get_db() as db:
            params = db.query(Run).filter(Run.id == rid).first().get_parameters()

        import backend.database as dbmod
        sess = dbmod.SessionLocal()
        try:
            bench = FakeBench(sess, MagicMock())
            asyncio.run(bench.run_evaluation(rid, params))
        finally:
            sess.close()

        with get_db() as db:
            rows = db.query(Result).filter(Result.run_id == rid).all()
            by_key = {}
            for r in rows:
                by_key.setdefault(r.task_id, []).append(r)
            assert set(by_key) == {"t/0", "t/1", "t/2", "t/3"}
            assert all(len(v) == 1 for v in by_key.values())   # no duplicates
            assert by_key["t/0"][0].raw_response == "r"        # success row untouched
            assert by_key["t/2"][0].raw_response == "r"
            assert by_key["t/1"][0].raw_response == "new-r"    # failure replaced
            assert by_key["t/3"][0].raw_response == "new-r"
            assert all(r.correct for r in rows)

    def test_retry_in_place_crash_keeps_unrescored_old_rows(self):
        """Crash mid-pass: the task whose sample raises SystemExit before any
        flush must keep its OLD (pre-retry) row — the merge-safe guarantee
        that a hard stop never destroys data that wasn't replaced."""
        from backend.ops.lifecycle import retry_failed_samples
        from backend.benchmarks.base import BaseBenchmark

        rid = _seed_parent(["t/1", "t/3"], ok_ids=["t/0", "t/2"])

        class FakeBench(BaseBenchmark):
            def load_dataset(self):
                return list(TestRetryInPlaceFinalize._dataset(4))

            async def evaluate_sample(self, sample, params, model_name):
                if sample.get("task_id") == "t/1":
                    raise SystemExit("simulated hard crash")
                return {"prompt": "q", "raw_response": "new-r", "extracted_code": "",
                        "correct": True, "error_message": "",
                        "elapsed_time": 0.1, "tps": 1.0, "ttft": 0.1,
                        "thinking_tokens": 0, "response_tokens": 1}

        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=None):
            out = retry_failed_samples(rid)
        assert out["run_id"] == rid

        with get_db() as db:
            params = db.query(Run).filter(Run.id == rid).first().get_parameters()

        import backend.database as dbmod
        sess = dbmod.SessionLocal()
        bench = FakeBench(sess, MagicMock())
        try:
            with pytest.raises(SystemExit):
                asyncio.run(bench.run_evaluation(rid, params))
        finally:
            sess.close()

        with get_db() as db:
            rows = db.query(Result).filter(Result.run_id == rid).all()
            by_task = {}
            for r in rows:
                by_task.setdefault(r.task_id, []).append(r)
            assert set(by_task) == {"t/0", "t/2", "t/1", "t/3"}
            assert all(len(v) <= 1 for v in by_task.values())
            assert by_task["t/1"][0].raw_response == "r"      # old row survived
            assert by_task["t/1"][0].correct is False         # still the failed original
            assert by_task["t/3"][0].raw_response in ("r", "new-r")

    def test_retry_in_place_purge_keeps_old_rows_on_open_failure(self):
        dataset = [{"task_id": "t/0"}, {"task_id": "t/1"}]
        rid, out = self._run_open(
            dataset,
            {"retry_task_ids": ["gone/1"], "retry_in_place": True,
             "original_total_samples": 7, "original_current_index": 7},
            seed_rows=["t/0", "t/1"],
        )
        assert out is None
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            assert run.status == "FAILED"
            assert run.total_samples == 7        # restored, not left at 0
            assert run.current_index == 7        # pre-retry position restored
            p = run.get_parameters()
            assert "retry_task_ids" not in p and "retry_in_place" not in p
            rows = {r.task_id for r in db.query(Result).filter(Result.run_id == rid).all()}
            assert rows == {"t/0", "t/1"}        # old rows NOT purged on open failure

    def test_no_match_fails_loudly(self, caplog):
        dataset = [{"task_id": "t/0"}, {"task_id": "t/1"}]
        rid = _make_run(status="PENDING")
        FakeBench = self._bench(dataset)
        import backend.database as dbmod
        sess = dbmod.SessionLocal()
        try:
            with caplog.at_level(logging.ERROR, logger="backend.benchmarks.base"):
                out = FakeBench(sess, MagicMock())._open_run(rid, {"retry_task_ids": ["gone/1", "gone/2"]})
        finally:
            sess.close()
        assert out is None
        with get_db() as db:
            assert db.query(Run).filter(Run.id == rid).first().status == "FAILED"
        assert "none of the 2" in caplog.text

    def test_no_retry_ids_unfiltered(self):
        dataset = [{"task_id": f"t/{i}"} for i in range(3)]
        rid, out = self._run_open(dataset, {})
        assert out is not None
        run, ds, *_ = out
        assert run.total_samples == 3
        assert len(ds) == 3


class TestRetryInPlaceFinalize:
    """End-to-end: a retry pass re-opens the same run, purges stale rows,
    re-scores, and finalizes with the original totals restored."""

    def _dataset(self, n=4):
        return [{"task_id": f"t/{i}"} for i in range(n)]

    def test_full_pass_finalizes_in_place(self):
        from backend.ops.lifecycle import retry_failed_samples
        from backend.benchmarks.base import BaseBenchmark

        rid = _seed_parent(["t/1", "t/3"], ok_ids=["t/0", "t/2"])

        class FakeBench(BaseBenchmark):
            def load_dataset(self):
                return list(TestRetryInPlaceFinalize._dataset(4))

            async def evaluate_sample(self, sample, params, model_name):
                return {"prompt": "q", "raw_response": "r", "extracted_code": "",
                        "correct": True, "error_message": "",
                        "elapsed_time": 0.1, "tps": 1.0, "ttft": 0.1,
                        "thinking_tokens": 0, "response_tokens": 1}

        # Enqueue only — don't auto-start with the mocked thread.
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=None):
            out = retry_failed_samples(rid)
        assert out["run_id"] == rid

        with get_db() as db:
            params = db.query(Run).filter(Run.id == rid).first().get_parameters()
            assert params["retry_in_place"] is True

        import backend.database as dbmod
        sess = dbmod.SessionLocal()
        try:
            bench = FakeBench(sess, MagicMock())
            asyncio.run(bench.run_evaluation(rid, params))
        finally:
            sess.close()

        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            assert run.status == "COMPLETED"
            assert run.total_samples == 4           # original restored
            assert run.current_index == 4           # fresh-run invariant
            p = run.get_parameters()
            assert "retry_task_ids" not in p
            assert "retry_in_place" not in p
            assert "original_total_samples" not in p
            assert "original_current_index" not in p
            assert p["retry_count"] == 1            # cumulative marker kept
            assert "last_retry_at" in p
            rows = db.query(Result).filter(Result.run_id == rid).all()
            assert [r.task_id for r in sorted(rows, key=lambda r: r.id)] == ["t/0", "t/2", "t/1", "t/3"]
            assert all(r.correct for r in rows)     # old failures replaced


    def test_halted_pass_restores_original_index_before_resume(self):
        """A halted retry must not leave a subset-relative current_index.

        The next plain resume interprets current_index against the full
        dataset and purges the tail (base._purge_resume_tail) — silently
        deleting previously completed answers.
        """
        import threading
        from backend.ops.lifecycle import retry_failed_samples
        from backend.benchmarks.base import BaseBenchmark
        import backend.database as dbmod

        rid = _seed_parent(["t/1", "t/3"], ok_ids=["t/0", "t/2"])
        halt_ev = threading.Event()
        calls = {"n": 0}

        class FakeBench(BaseBenchmark):
            def load_dataset(self):
                return list(TestRetryInPlaceFinalize._dataset(4))

            async def evaluate_sample(self, sample, params, model_name):
                calls["n"] += 1
                if calls["n"] >= 2:
                    halt_ev.set()   # user halts during the second re-score
                return {"prompt": "q", "raw_response": "new-r", "extracted_code": "",
                        "correct": True, "error_message": "",
                        "elapsed_time": 0.1, "tps": 1.0, "ttft": 0.1,
                        "thinking_tokens": 0, "response_tokens": 1}

        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=None):
            retry_failed_samples(rid)

        with get_db() as db:
            params = db.query(Run).filter(Run.id == rid).first().get_parameters()
            assert params["original_current_index"] == 4

        params["_halt_event"] = halt_ev
        sess = dbmod.SessionLocal()
        try:
            asyncio.run(FakeBench(sess, MagicMock()).run_evaluation(rid, params))
        finally:
            sess.close()

        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            assert run.status == "HALTED"
            assert run.current_index == 4       # pre-retry position, not the pass position
            assert "retry_in_place" not in run.get_parameters()

        # A plain resume must not purge stored answers.
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            run.status = "PENDING"
            db.commit()
            before = {r.task_id for r in db.query(Result).filter(Result.run_id == rid).all()}

        sess = dbmod.SessionLocal()
        try:
            assert FakeBench(sess, MagicMock())._open_run(rid, {}) is not None
        finally:
            sess.close()

        with get_db() as db:
            after = {r.task_id for r in db.query(Result).filter(Result.run_id == rid).all()}
        assert before <= after            # nothing purged
        assert {"t/0", "t/2"} <= after     # untouched successes survive

    def test_max_token_override_is_one_shot(self):
        from backend.ops.lifecycle import retry_failed_samples
        from backend.benchmarks.base import BaseBenchmark

        rid = _seed_parent(["t/1"], ok_ids=["t/0"],
                           params={"max_completion_tokens": 2048})

        class FakeBench(BaseBenchmark):
            def load_dataset(self):
                return list(TestRetryInPlaceFinalize._dataset(2))

            async def evaluate_sample(self, sample, params, model_name):
                return {"prompt": "q", "raw_response": "r", "extracted_code": "",
                        "correct": True, "error_message": "",
                        "elapsed_time": 0.1, "tps": 1.0, "ttft": 0.1,
                        "thinking_tokens": 0, "response_tokens": 1}

        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=None):
            retry_failed_samples(rid, max_completion_tokens=16384)

        with get_db() as db:
            params = db.query(Run).filter(Run.id == rid).first().get_parameters()
            assert params["max_completion_tokens"] == 16384
            assert params["retry_original_max_completion_tokens"] == 2048

        import backend.database as dbmod
        sess = dbmod.SessionLocal()
        try:
            bench = FakeBench(sess, MagicMock())
            asyncio.run(bench.run_evaluation(rid, params))
        finally:
            sess.close()

        with get_db() as db:
            params = db.query(Run).filter(Run.id == rid).first().get_parameters()
            assert params["max_completion_tokens"] == 2048   # restored
            assert "retry_original_max_completion_tokens" not in params


class TestEffectiveStats:
    def test_parent_plus_child_merges(self):
        # Legacy child runs (created before the in-place redesign) still merge.
        from backend.ops.stats import compute_effective_stats
        parent = _seed_parent(["t/1", "t/2"], ok_ids=[f"t/{i}" for i in range(3, 11)])
        child_params = {"retry_of": parent, "retry_task_ids": ["t/1", "t/2"]}
        child = _make_run(status="COMPLETED", params=child_params, total_samples=2)
        _add_result(child, "t/1", True)
        _add_result(child, "t/2", True)
        with get_db() as db:
            s = compute_effective_stats(parent, db)
        assert s["effective_correct"] == 10
        assert s["effective_total"] == 10
        assert s["effective_accuracy"] == 100.0
        assert s["retry_chain"] == [parent, child]
        assert s["retry_of"] == parent
        assert s["retry_count"] == 1

    def test_latest_result_wins(self):
        from backend.ops.stats import compute_effective_stats
        parent = _seed_parent(["t/1"], ok_ids=["t/2"])
        child = _make_run(status="COMPLETED", params={"retry_of": parent})
        _add_result(child, "t/1", True)
        with get_db() as db:
            s = compute_effective_stats(parent, db)
        assert s["effective_correct"] == 2
        assert s["effective_total"] == 2

    def test_three_link_chain(self):
        from backend.ops.stats import compute_effective_stats, load_retry_chain, resolve_retry_root
        root = _seed_parent(["t/a", "t/b", "t/c"], ok_ids=["t/d"])
        mid = _make_run(status="COMPLETED", params={"retry_of": root})
        _add_result(mid, "t/a", True)
        _add_result(mid, "t/b", False)
        leaf = _make_run(status="COMPLETED", params={"retry_of": mid})
        _add_result(leaf, "t/b", True)
        _add_result(leaf, "t/c", True)
        with get_db() as db:
            chain = load_retry_chain(leaf, db)
            assert chain == [root, mid, leaf]
            assert resolve_retry_root(leaf, db) == root
            s = compute_effective_stats(leaf, db)
        assert s["retry_count"] == 2
        assert s["retry_of"] == mid
        assert s["effective_correct"] == 4
        assert s["effective_total"] == 4

    def test_self_referencing_cycle_stops(self):
        from backend.ops.stats import compute_effective_stats, load_retry_chain
        rid = _make_run(status="COMPLETED", params={"retry_of": None})
        _add_result(rid, "t/1", True)
        with get_db() as db:
            db.query(Run).filter(Run.id == rid).update(
                {"parameters": json.dumps({"retry_of": rid})}
            )
            db.commit()
            chain = load_retry_chain(rid, db)
            assert chain == [rid]  # cycle guard: no growth, no crash
            s = compute_effective_stats(rid, db)
        assert s["retry_count"] == 0
        assert s["effective_total"] == 1

    def test_no_retries_single_chain(self):
        from backend.ops.stats import compute_effective_stats
        rid = _seed_parent([], ok_ids=["t/1", "t/2"])
        with get_db() as db:
            s = compute_effective_stats(rid, db)
        assert s["retry_chain"] == [rid]
        assert s["retry_of"] is None
        assert s["retry_count"] == 0
        assert s["effective_correct"] == 2

    def test_in_place_retry_count_from_params(self):
        from backend.ops.stats import compute_effective_stats
        rid = _seed_parent([], ok_ids=["t/1", "t/2"],
                           params={"retry_count": 3, "last_retry_at": "2026-11-19T00:00:00+00:00"})
        with get_db() as db:
            s = compute_effective_stats(rid, db)
        assert s["retry_chain"] == [rid]
        assert s["retry_of"] is None
        assert s["retry_count"] == 3          # cumulative count from parameters
        assert s["effective_total"] == 2
        assert s["effective_correct"] == 2


class TestRetryAPI:
    # asyncio_mode=auto handles the async test methods
    @pytest.fixture
    async def client(self):
        transport = ASGITransport(app=__import__("backend.main", fromlist=["app"]).app)
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
            yield c

    async def test_201_created(self, client, monkeypatch):
        parent = _seed_parent(["t/f", "t/g"])
        monkeypatch.setattr("backend.ops.lifecycle._start_benchmark_thread", MagicMock())
        resp = await client.post(f"/api/run/{parent}/retry-failed")
        assert resp.status_code == 201
        data = resp.json()
        assert set(data) == {"run_id", "parent_run_id", "retried", "message"}
        assert data["retried"] == 2
        assert data["run_id"] == parent
        assert data["parent_run_id"] is None

    async def test_404_missing(self, client):
        resp = await client.post("/api/run/999999/retry-failed")
        assert resp.status_code == 404

    async def test_409_no_failures(self, client):
        rid = _seed_parent([], ok_ids=["t/ok"])
        resp = await client.post(f"/api/run/{rid}/retry-failed")
        assert resp.status_code == 409

    async def test_409_running(self, client):
        rid = _make_run(status="RUNNING")
        _add_result(rid, "t/f", False)
        resp = await client.post(f"/api/run/{rid}/retry-failed")
        assert resp.status_code == 409

    async def test_409_niahs(self, client):
        rid = _make_run(benchmark="NIAHS", status="COMPLETED")
        _add_result(rid, "niahs/run0", False)
        resp = await client.post(f"/api/run/{rid}/retry-failed")
        assert resp.status_code == 409
        assert "NIAHS" in resp.json()["detail"]

    async def test_runtime_generated_flag_in_benchmarks(self, client):
        resp = await client.get("/api/benchmarks")
        niahs = [b for b in resp.json()["benchmarks"] if b["name"] == "NIAHS"]
        assert niahs and niahs[0]["runtime_generated"] is True
        human = [b for b in resp.json()["benchmarks"] if b["name"] == "HumanEval"]
        assert human and human[0]["runtime_generated"] is False

    async def test_201_max_completion_tokens_override(self, client, monkeypatch):
        parent = _seed_parent(["t/f"])
        monkeypatch.setattr("backend.ops.lifecycle._start_benchmark_thread", MagicMock())
        resp = await client.post(f"/api/run/{parent}/retry-failed",
                                 json={"max_completion_tokens": 16384})
        assert resp.status_code == 201
        with get_db() as db:
            params = db.query(Run).filter(Run.id == parent).first().get_parameters()
        assert params["max_completion_tokens"] == 16384

    async def test_400_bad_max_completion_tokens(self, client):
        parent = _seed_parent(["t/f"])
        resp = await client.post(f"/api/run/{parent}/retry-failed",
                                 json={"max_completion_tokens": 0})
        assert resp.status_code == 400

    async def test_201_failure_types_repetition(self, client, monkeypatch):
        rid = _make_run(status="COMPLETED", current_index=4, total_samples=4)
        rep_err = "Repetition detected — model output is looping (sample skipped)"
        _add_result(rid, "t/rep1", False, error_message=rep_err,
                    scoring_details=json.dumps({"repetition": {"phase": "reasoning"}}))
        _add_result(rid, "t/rep2", False, error_message=rep_err,
                    scoring_details=json.dumps({"repetition": {"phase": "answer"}}))
        _add_result(rid, "t/wrong", False)
        _add_result(rid, "t/ok", True)
        monkeypatch.setattr("backend.ops.lifecycle._start_benchmark_thread", MagicMock())
        resp = await client.post(f"/api/run/{rid}/retry-failed", json={"failure_types": ["repetition"]})
        assert resp.status_code == 201
        data = resp.json()
        assert data["retried"] == 2
        # Verify against the same run's rows directly.
        with get_db() as db:
            rows = db.query(Result).filter(Result.run_id == rid, Result.correct.is_(False)).all()
            expected = {r.task_id for r in rows
                        if (r.error_message or "").startswith("Repetition detected")}
            run = db.query(Run).filter(Run.id == rid).first()
            params = run.get_parameters()
            assert set(params["retry_task_ids"]) == expected == {"t/rep1", "t/rep2"}
            assert params["retry_failure_types"] == ["repetition"]
        assert data["retried"] == len(expected)

    async def test_409_unknown_failure_type_no_mutation(self, client):
        rid = _seed_parent(["t/f"])
        with get_db() as db:
            snapshot = db.query(Run).filter(Run.id == rid).first().parameters
        resp = await client.post(f"/api/run/{rid}/retry-failed", json={"failure_types": ["nope"]})
        assert resp.status_code == 409
        detail = resp.json()["detail"]
        assert "nope" in detail and "repetition" in detail
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            assert run.status == "COMPLETED"
            assert run.parameters == snapshot

    async def test_409_empty_selection_names_type(self, client):
        rid = _make_run(status="COMPLETED")
        _add_result(rid, "t/wrong", False)
        resp = await client.post(f"/api/run/{rid}/retry-failed", json={"failure_types": ["repetition"]})
        assert resp.status_code == 409
        assert "repetition" in resp.json()["detail"]

    async def test_failure_breakdown_sums_to_unfiltered_retry_count(self, client, monkeypatch):
        rid = _make_run(status="COMPLETED", current_index=8, total_samples=8)
        rep_err = "Repetition detected — model output is looping (sample skipped)"
        for task_id, err, details in [
            ("t/rep1", rep_err, {"repetition": {"phase": "reasoning"}}),
            ("t/rep2", rep_err, {"repetition": {"phase": "answer"}}),
            ("t/skip", "Execution error: Docker daemon is not running.", {"skipped": True}),
            ("t/noans", "No answer — model output was cut off mid-thinking", None),
            ("t/extract", "No valid code extracted", None),
            ("t/exec", "Execution timed out", None),
            ("t/other", "Expected B, got A", None),
        ]:
            _add_result(rid, task_id, False, error_message=err,
                        scoring_details=json.dumps(details) if details else None)
        _add_result(rid, "t/wrong", False)
        _add_result(rid, "t/ok", True)

        details = (await client.get(f"/api/runs/{rid}")).json()
        breakdown = details["failure_breakdown"]
        assert set(breakdown) == {
            "repetition", "skipped", "no_answer", "extraction",
            "execution", "wrong_answer", "other",
        }
        assert breakdown == {
            "repetition": 2, "skipped": 1, "no_answer": 1, "extraction": 1,
            "execution": 1, "wrong_answer": 1, "other": 1,
        }
        assert details["failure_total"] == sum(breakdown.values()) == 8

        monkeypatch.setattr("backend.ops.lifecycle._start_benchmark_thread", MagicMock())
        resp = await client.post(f"/api/run/{rid}/retry-failed")
        assert resp.status_code == 201
        assert resp.json()["retried"] == details["failure_total"]

    async def test_status_and_details_expose_retry_keys(self, client, monkeypatch):
        parent = _seed_parent(["t/f"], ok_ids=["t/ok"])
        monkeypatch.setattr("backend.ops.lifecycle._start_benchmark_thread", MagicMock())
        resp = await client.post(f"/api/run/{parent}/retry-failed")
        assert resp.status_code == 201
        assert resp.json()["run_id"] == parent
        # Simulate the finished pass that would follow: purge the stale failed
        # row, write the fresh re-scored one, and drop the one-shot params
        # keys (as _restore_retry_pass does at finalization).
        with get_db() as db:
            db.query(Result).filter(Result.run_id == parent, Result.task_id == "t/f").delete()
            run = db.query(Run).filter(Run.id == parent).first()
            p = run.get_parameters()
            for k in ("retry_task_ids", "retry_in_place", "original_total_samples", "original_current_index"):
                p.pop(k, None)
            run.set_parameters(p)
            run.status = "COMPLETED"
            run.current_index = 2
            db.commit()
        _add_result(parent, "t/f", True)
        status = (await client.get(f"/api/run/{parent}/status")).json()
        assert status["effective_correct"] == 2
        assert status["effective_total"] == 2
        assert status["retry_count"] == 1
        details = (await client.get(f"/api/runs/{parent}")).json()
        assert details["retry_count"] == 1
        assert details["retry_of"] is None
        assert details["effective_total"] == 2
        history = (await client.get("/api/runs")).json()["runs"]
        parent_row = [r for r in history if r["Run ID"] == parent][0]
        assert parent_row["Retry Count"] == 1
        assert not parent_row.get("Retry Of")


class TestClientWiring:
    def test_cli_parser_accepts_retry_failed(self):
        from cli import COMMANDS, build_parser
        assert "retry-failed" in COMMANDS
        args = build_parser().parse_args(["retry-failed", "--run-id", "7"])
        assert args.run_id == 7
        assert args.wait is False
        args2 = build_parser().parse_args(["retry-failed", "--run-id", "7", "--wait"])
        assert args2.wait is True

    def test_cli_parser_accepts_failure_types(self):
        from cli import build_parser
        args = build_parser().parse_args([
            "retry-failed", "--run-id", "7",
            "--failure-type", "repetition", "--failure-type", "skipped",
        ])
        assert args.failure_type == ["repetition", "skipped"]
        args2 = build_parser().parse_args([
            "retry-failed", "--run-id", "7", "--failure-types", "repetition,skipped",
        ])
        assert args2.failure_types == "repetition,skipped"
        # legacy flag still parses
        args3 = build_parser().parse_args(["retry-failed", "--run-id", "7", "--only-skipped"])
        assert args3.only_skipped is True

    def test_mcp_retry_accepts_failure_types(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        import mcp_server
        with patch("mcp_server._api", new=AsyncMock(return_value={"run_id": 1})) as api_call:
            asyncio.run(mcp_server.retry_failed_samples(run_id=1, failure_types=["repetition"]))
        body = api_call.call_args.kwargs["body"]
        assert body["failure_types"] == ["repetition"]
        with patch("mcp_server._api", new=AsyncMock(return_value={"run_id": 1})) as api_call:
            asyncio.run(mcp_server.retry_failed_samples(run_id=1))
        assert "failure_types" not in api_call.call_args.kwargs["body"]

    def test_mcp_expected_tools_includes_retry(self):
        from tests.test_mcp import EXPECTED_TOOLS
        assert "retry_failed_samples" in EXPECTED_TOOLS
        import mcp_server
        assert "retry_failed_samples" in mcp_server.mcp._tool_manager._tools

class TestStartupSweep:
    """main.py startup sweep: stale rows orphaned by a hard stop."""

    def _sweep(self):
        import backend.main as bmain
        from backend.database import get_db
        with get_db() as db:
            out = bmain._sweep_stale_runs(db)
            db.commit()
        return out

    def test_mid_retry_running_marked_paused_with_marker(self):
        rid = _make_run(status="RUNNING", total_samples=10, current_index=7,
                        params={"retry_in_place": True,
                                "retry_task_ids": ["t/1"],
                                "original_total_samples": 4})
        _add_result(rid, "t/1", False)
        n_stale, n_retry, n_pending = self._sweep()
        assert (n_stale, n_retry, n_pending) == (0, 1, 0)
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            assert run.status == "PAUSED"
            assert "interrupted mid-retry" in (run.notes or "")

    def test_terminal_retry_with_leftover_markers_restores_original_index(self):
        """Crash between the terminal-status commit and the retry restore:
        the sweep must put current_index back on the full-dataset scale."""
        rid = _make_run(status="HALTED", total_samples=4, current_index=1,
                        params={"retry_in_place": True,
                                "retry_task_ids": ["t/1", "t/3"],
                                "original_total_samples": 4,
                                "original_current_index": 4})
        self._sweep()
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            assert run.current_index == 4
            assert run.total_samples == 4
            assert "retry_in_place" not in run.get_parameters()

    def test_plain_running_marked_failed(self):
        rid = _make_run(status="RUNNING", total_samples=10, current_index=7,
                        params={})
        n_stale, n_retry, n_pending = self._sweep()
        assert (n_stale, n_retry, n_pending) == (1, 0, 0)
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            assert run.status == "FAILED"
            assert "interrupted" not in (run.notes or "")

    def test_pending_marked_paused(self):
        rid = _make_run(status="PENDING", params={})
        n_stale, n_retry, n_pending = self._sweep()
        assert (n_stale, n_retry, n_pending) == (0, 0, 1)
        with get_db() as db:
            assert db.query(Run).filter(Run.id == rid).first().status == "PAUSED"

    def test_mid_retry_halted_stays_interrupted_marker_append(self):
        rid = _make_run(status="RUNNING", total_samples=10, current_index=3,
                        params={"retry_in_place": True,
                                "retry_task_ids": ["t/2", "t/4"]})
        # pre-existing notes must survive
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            run.notes = "note from before"
            db.commit()
        n_stale, n_retry, n_pending = self._sweep()
        assert n_retry == 1
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            assert run.status == "PAUSED"
            assert "note from before" in (run.notes or "")
            assert "interrupted mid-retry" in (run.notes or "")
