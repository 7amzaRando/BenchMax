"""Resume queue (FIFO, one-at-a-time) + median-tokens stats.

Pins the guarantees of the resume queue: a resumed run starts only when no
benchmark thread is active; otherwise it is queued and started one at a time
by the drain hook (e.g. when the previous run finishes). Also pins
``median_tokens`` wherever average tokens are reported, mirroring the
skipped-row accounting of the average.
"""
import json
from unittest.mock import MagicMock, patch

import pytest

from backend.ops.run_options import RunOptions


def _seed_run(status="PAUSED", benchmark="MMLU-Pro", model="m", total=5, index=0):
    from backend.database import Run, get_db
    with get_db() as db:
        run = Run(model_name=model, benchmark_name=benchmark, status=status,
                  current_index=index, total_samples=total,
                  parameters='{"quick_test": true}')
        db.add(run)
        db.commit()
        db.refresh(run)
        return run.id


def _seed_results(run_id, thinking_tokens, correct=True, skipped=False, prefix="t"):
    from backend.database import Result, get_db
    with get_db() as db:
        for i, tk in enumerate(thinking_tokens):
            sd = json.dumps({"skipped": True, "skip_reason": "docker_unavailable"}) if skipped else "{}"
            db.add(Result(run_id=run_id, task_id=f"{prefix}/{i}", prompt="p",
                          correct=correct, thinking_tokens=tk, response_tokens=0,
                          tps=10.0, ttft=0.5, scoring_details=sd))
        db.commit()


def _fake_active_thread():
    t = MagicMock()
    t.is_alive.return_value = True
    return t


def _put_fake_thread(run_id=999999001):
    from backend.ops import state as _state
    with _state._active_threads_lock:
        _state._active_threads[run_id] = _fake_active_thread()


def _clear_fake_thread(run_id=999999001):
    from backend.ops import state as _state
    with _state._active_threads_lock:
        _state._active_threads.pop(run_id, None)


class TestResumeQueue:
    def test_resume_while_busy_queues_instead_of_starting(self):
        from backend.operations import resume_run
        from backend.ops import state as _state
        from backend.database import Run, get_db
        rid = _seed_run(status="PAUSED")
        _put_fake_thread()
        try:
            msg = resume_run(rid)
            assert "queued" in msg.lower()
            with get_db() as db:
                assert db.query(Run).filter(Run.id == rid).first().status == "PENDING"
            with _state._resume_queue_lock:
                assert [e["run_id"] for e in _state._resume_queue] == [rid]
        finally:
            _clear_fake_thread()

    def test_two_resumes_queue_one_after_another(self):
        from backend.operations import resume_run
        from backend.ops import state as _state
        from backend.ops.lifecycle import _drain_resume_queue
        from backend.database import Run, get_db
        run_a = _seed_run(status="PAUSED", model="mA")
        run_b = _seed_run(status="PAUSED", model="mB")
        _put_fake_thread()
        try:
            msg_a = resume_run(run_a)
            msg_b = resume_run(run_b)
            assert "queued" in msg_a.lower()
            assert "queued" in msg_b.lower()
            with _state._resume_queue_lock:
                assert [e["run_id"] for e in _state._resume_queue] == [run_a, run_b]
        finally:
            _clear_fake_thread()
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=MagicMock()) as starter:
            started_a = _drain_resume_queue()
            assert started_a == [run_a]
            assert starter.call_count == 1
            # One started → the second must wait, not run concurrently.
            with get_db() as db:
                assert db.query(Run).filter(Run.id == run_a).first().status == "RUNNING"
                assert db.query(Run).filter(Run.id == run_b).first().status == "PENDING"
            with _state._resume_queue_lock:
                assert [e["run_id"] for e in _state._resume_queue] == [run_b]
            # First run finished → its finally block drains the queue → B starts.
            started_b = _drain_resume_queue()
            assert started_b == [run_b]
            assert starter.call_count == 2
            with get_db() as db:
                assert db.query(Run).filter(Run.id == run_b).first().status == "RUNNING"
            with _state._resume_queue_lock:
                assert _state._resume_queue == []

    def test_duplicate_resume_is_not_double_queued(self):
        from backend.operations import resume_run
        from backend.ops import state as _state
        rid = _seed_run(status="PAUSED")
        _put_fake_thread()
        try:
            resume_run(rid)
            msg = resume_run(rid)
            assert "already queued" in msg.lower()
            with _state._resume_queue_lock:
                assert [e["run_id"] for e in _state._resume_queue].count(rid) == 1
        finally:
            _clear_fake_thread()

    def test_halting_a_queued_resume_prevents_autostart(self):
        from backend.operations import resume_run, halt_run
        from backend.ops.lifecycle import _drain_resume_queue
        from backend.database import Run, get_db
        rid = _seed_run(status="PAUSED")
        _put_fake_thread()
        try:
            resume_run(rid)
        finally:
            _clear_fake_thread()
        halt_run(rid)
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=MagicMock()) as starter:
            started = _drain_resume_queue()
            assert started == []
            assert starter.call_count == 0
        with get_db() as db:
            assert db.query(Run).filter(Run.id == rid).first().status == "HALTED"

    def test_idle_resume_starts_immediately(self):
        from backend.operations import resume_run
        rid = _seed_run(status="PAUSED")
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=MagicMock()):
            msg = resume_run(rid)
        assert "resumed" in msg.lower()


class TestResumeQueueCancel:
    def _queue_two_busy_runs(self):
        from backend.operations import resume_run
        run_a = _seed_run(status="PAUSED", model="mA")
        run_b = _seed_run(status="HALTED", model="mB")
        _put_fake_thread()
        try:
            resume_run(run_a)   # queued (busy)
            resume_run(run_b)   # queued behind A
        finally:
            _clear_fake_thread()
        return run_a, run_b

    def test_cancel_restores_previous_status_and_dequeues(self):
        from backend.ops.lifecycle import cancel_queued_resume, list_queued_resumes
        from backend.database import Run, get_db
        run_a, run_b = self._queue_two_busy_runs()
        msg = cancel_queued_resume(run_a)
        assert "will not start" in msg.lower()
        q = list_queued_resumes()
        assert [e["run_id"] for e in q] == [run_b]
        assert q[0]["position"] == 1
        with get_db() as db:
            assert db.query(Run).filter(Run.id == run_a).first().status == "PAUSED"
            assert db.query(Run).filter(Run.id == run_b).first().status == "PENDING"

    def test_cancel_positions_and_batch_download_order(self):
        from backend.ops.lifecycle import list_queued_resumes, cancel_queued_resume
        from backend.database import Run, get_db
        run_a, run_b = self._queue_two_busy_runs()
        q = list_queued_resumes()
        assert [e["run_id"] for e in q] == [run_a, run_b]
        assert [e["position"] for e in q] == [1, 2]
        assert all(e["model_name"] for e in q)
        cancel_queued_resume(run_b)
        with get_db() as db:
            # HALTED run cancelled → back to HALTED, not PAUSED
            assert db.query(Run).filter(Run.id == run_b).first().status == "HALTED"

    def test_cancel_not_queued_raises_409(self):
        from backend.ops.lifecycle import cancel_queued_resume
        from backend.ops.errors import RunStateError
        rid = _seed_run(status="PAUSED")
        with pytest.raises(RunStateError):
            cancel_queued_resume(rid)

    def test_cancel_missing_run_raises_404(self):
        from backend.ops.lifecycle import cancel_queued_resume
        from backend.ops.errors import RunNotFoundError
        with pytest.raises(RunNotFoundError):
            cancel_queued_resume(999999999)

    def test_poll_payload_exposes_resume_queue(self):
        from backend.ops.stats import poll
        run_a, run_b = self._queue_two_busy_runs()
        payload = poll(active_run_id=None)
        assert "resume_queue" in payload
        assert [e["run_id"] for e in payload["resume_queue"]] == [run_a, run_b]
        assert all("position" in e and "benchmark_name" in e for e in payload["resume_queue"])


def _queue_two_runs():
    """Seed two runs and queue both behind a busy fake thread."""
    from backend.operations import resume_run
    run_a = _seed_run(status="PAUSED", model="mA")
    run_b = _seed_run(status="HALTED", model="mB")
    _put_fake_thread()
    try:
        resume_run(run_a)
        resume_run(run_b)
    finally:
        _clear_fake_thread()
    return run_a, run_b


class TestUnifiedQueue:
    def test_fresh_run_queues_behind_active_thread(self):
        from backend.operations import trigger_run
        from backend.database import Run, get_db
        _put_fake_thread()
        try:
            run_id, msg = trigger_run(
                "m", "MMLU-Pro",
                RunOptions(api_url="http://127.0.0.1:1234/v1", quick_test=True))
            assert run_id is not None
            assert "queued" in msg.lower()
            with get_db() as db:
                assert db.query(Run).filter(Run.id == run_id).first().status == "PENDING"
        finally:
            _clear_fake_thread()
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=MagicMock()):
            from backend.ops.lifecycle import _drain_resume_queue
            assert _drain_resume_queue() == [run_id]

    def test_resume_then_fresh_run_start_in_order(self):
        from backend.operations import trigger_run, resume_run
        from backend.ops.lifecycle import list_queued_resumes, _drain_resume_queue
        run_a = _seed_run(status="PAUSED", model="mA")
        _put_fake_thread()
        try:
            resume_run(run_a)
            run_b, msg = trigger_run(
                "mB", "MMLU-Pro",
                RunOptions(api_url="http://127.0.0.1:1234/v1", quick_test=True))
            assert [e["run_id"] for e in list_queued_resumes()] == [run_a, run_b]
        finally:
            _clear_fake_thread()
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=MagicMock()):
            assert _drain_resume_queue() == [run_a]
            assert _drain_resume_queue() == [run_b]

    def test_idle_fresh_run_starts_immediately(self):
        from backend.operations import trigger_run
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=MagicMock()):
            run_id, msg = trigger_run(
                "m", "MMLU-Pro",
                RunOptions(api_url="http://127.0.0.1:1234/v1", quick_test=True))
            assert "started" in msg.lower()

    def test_move_queued_up_and_down(self):
        from backend.ops.lifecycle import move_queued_resume, list_queued_resumes
        from backend.ops.errors import RunStateError
        run_a, run_b = _queue_two_runs()
        move_queued_resume(run_b, "up")
        q = list_queued_resumes()
        assert [e["run_id"] for e in q] == [run_b, run_a]
        assert [e["position"] for e in q] == [1, 2]
        # run_b already at the front — "up" refuses.
        with pytest.raises(RunStateError):
            move_queued_resume(run_b, "up")
        # move it back down.
        move_queued_resume(run_b, "down")
        assert [e["run_id"] for e in list_queued_resumes()] == [run_a, run_b]

    def test_move_queued_edge_and_invalid(self):
        from backend.ops.lifecycle import move_queued_resume
        from backend.ops.errors import RunStateError
        run_a, run_b = _queue_two_runs()
        # run_a is at the front — "up" refuses; run_b at the back — "down" refuses.
        with pytest.raises(RunStateError):
            move_queued_resume(run_a, "up")
        with pytest.raises(RunStateError):
            move_queued_resume(run_b, "down")
        with pytest.raises(RunStateError):
            move_queued_resume(run_a, "sideways")
        with pytest.raises(RunStateError):
            move_queued_resume(999999999, "up")

    def test_cancel_fresh_queued_run_becomes_paused_not_pending(self):
        from backend.operations import trigger_run, cancel_queued_resume
        from backend.database import Run, get_db
        _put_fake_thread()
        try:
            run_id, msg = trigger_run(
                "m", "MMLU-Pro",
                RunOptions(api_url="http://127.0.0.1:1234/v1", quick_test=True))
        finally:
            _clear_fake_thread()
        cancel_queued_resume(run_id)
        with get_db() as db:
            assert db.query(Run).filter(Run.id == run_id).first().status == "PAUSED"

    def test_cancel_fresh_batch_run_pauses_never_started_siblings(self):
        from backend.operations import start_batch, cancel_queued_resume
        from backend.database import Run, get_db
        _put_fake_thread()
        try:
            first_id, batch_id, msg, _df, _disp = start_batch(
                "m", ["MMLU-Pro", "AIME"],
                RunOptions(api_url="http://127.0.0.1:1234/v1", quick_test=True),
            )
        finally:
            _clear_fake_thread()
        with get_db() as db:
            rows = db.query(Run).filter(Run.batch_id == batch_id).order_by(Run.id).all()
            assert len(rows) == 2
            assert all(r.status == "PENDING" for r in rows)
        cancel_queued_resume(first_id)
        with get_db() as db:
            for r in db.query(Run).filter(Run.batch_id == batch_id).all():
                assert r.status == "PAUSED"


class TestMedianTokens:
    def test_python_stats_median_and_average_diverge(self):
        from backend.ops.stats import _compute_result_stats
        rows = [MagicMock(tps=1.0, ttft=0.1, prompt_tokens=1, thinking_tokens=0,
                          response_tokens=t, correct=True, scoring_details="{}")
                for t in (2, 4, 6, 100)]
        stats = _compute_result_stats(rows)
        assert stats["avg_tokens"] == 28.0
        assert stats["median_tokens"] == 5.0  # even count → mean of 4 and 6

    def test_sql_stats_median_and_skipped_accounting(self):
        from backend.database import get_db
        from backend.ops.stats import _compute_batch_stats_sql
        rid = _seed_run(status="COMPLETED")
        _seed_results(rid, [2, 4, 6, 100])
        # A skipped row with enormous tokens must not move the median — the
        # same rule the average follows.
        _seed_results(rid, [10_000], skipped=True, prefix="skip")
        with get_db() as db:
            stats = _compute_batch_stats_sql(db, [rid])[rid]
        assert stats["avg_tokens"] == 28.0
        assert stats["median_tokens"] == 5.0
        assert stats["skipped"] == 1

    def test_odd_count_median(self):
        from backend.database import get_db
        from backend.ops.stats import _compute_batch_stats_sql
        rid = _seed_run(status="COMPLETED")
        _seed_results(rid, [10, 20, 30])
        with get_db() as db:
            stats = _compute_batch_stats_sql(db, [rid])[rid]
        assert stats["median_tokens"] == 20.0

    def test_history_and_comparison_expose_median(self):
        from backend.ops.reads import load_history, load_cross_comparison
        rid = _seed_run(status="COMPLETED")
        _seed_results(rid, [2, 4, 6, 100])
        df, _ = load_history()
        assert "Median Tokens" in df.columns
        row = df[df["Run ID"] == rid].iloc[0]
        assert row["Median Tokens"] == 5.0
        _, _, tok = load_cross_comparison(str(rid))
        assert "Median Tokens/Sample" in tok.columns
        assert tok.iloc[0]["Median Tokens/Sample"] == 5.0
        assert tok.iloc[0]["Total Tokens"] == 112
