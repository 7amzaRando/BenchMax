"""Tests for the persistent, database-backed run queue (schema v4).

The in-memory mirror is deliberately left to lifecycle tests; these tests pin
the DB store contract and the seam between the store and lifecycle.
"""
import json
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def _clean_persistent_queue():
    """The shared autouse DB wipe does not touch run_queue — do it here."""
    from backend.ops import queue_store
    from backend.ops import state as _state

    queue_store.clear_all()
    with _state._resume_queue_lock:
        del _state._resume_queue[:]
    yield
    queue_store.clear_all()
    with _state._resume_queue_lock:
        del _state._resume_queue[:]


def _seed_run(status="PENDING", benchmark="MMLU-Pro", model="m"):
    from backend.database import Run, get_db

    with get_db() as db:
        run = Run(model_name=model, benchmark_name=benchmark, status=status,
                  parameters="{}", current_index=0, total_samples=5)
        db.add(run)
        db.commit()
        db.refresh(run)
        return run.id


def _entry(run_id, **extra):
    """A full production-shaped entry with nested keys and None values."""
    from backend.ops.lifecycle import _RunRequest

    from backend.ops.run_options import RunOptions

    request = _RunRequest(
        options=RunOptions(
            api_url="http://127.0.0.1:1234/v1", api_key="secret",
            temperature=0.0, max_tokens=2048, quick_test=True),
        benchmark_name="MMLU-Pro", remaining_ids=[2, 3],
        marker_batch_id="batch-1", previous_status="PAUSED",
    )
    entry = request.to_entry(run_id)
    entry.update(extra)
    return entry


class TestQueueStore:
    def test_enqueue_dequeue_fifo(self):
        from backend.ops import queue_store

        ids = [_seed_run() for _ in range(3)]
        for i, run_id in enumerate(ids):
            assert queue_store.enqueue(_entry(run_id), kind="fresh") == i
        assert [e["run_id"] for e in queue_store.peek_all()] == ids
        assert queue_store.dequeue()["run_id"] == ids[0]
        assert [e["run_id"] for e in queue_store.peek_all()] == ids[1:]
        assert queue_store.dequeue()["run_id"] == ids[1]
        assert queue_store.dequeue()["run_id"] == ids[2]
        assert queue_store.dequeue() is None

    def test_duplicate_run_id_is_deduped(self):
        from backend.ops import queue_store

        run_id = _seed_run()
        assert queue_store.enqueue(_entry(run_id)) == 0
        assert queue_store.enqueue(_entry(run_id)) == -1
        assert [e["run_id"] for e in queue_store.peek_all()] == [run_id]

    def test_remove_renumbers(self):
        from backend.database import RunQueue, get_db
        from backend.ops import queue_store

        ids = [_seed_run() for _ in range(3)]
        for run_id in ids:
            queue_store.enqueue(_entry(run_id))

        removed = queue_store.remove(ids[1])
        assert removed["run_id"] == ids[1]
        assert [e["run_id"] for e in queue_store.peek_all()] == [ids[0], ids[2]]
        with get_db() as db:
            rows = db.query(RunQueue).order_by(RunQueue.position).all()
        assert [row.position for row in rows] == [0, 1]
        assert queue_store.remove(999999999) is None

    def test_move_up_down_and_errors(self):
        from backend.ops import queue_store
        from backend.ops.errors import RunStateError

        first, second = _seed_run(), _seed_run()
        queue_store.enqueue(_entry(first))
        queue_store.enqueue(_entry(second))
        assert "moved down" in queue_store.move(first, "down")
        assert [e["run_id"] for e in queue_store.peek_all()] == [second, first]
        assert "moved up" in queue_store.move(first, "up")
        assert [e["run_id"] for e in queue_store.peek_all()] == [first, second]

        with pytest.raises(RunStateError):
            queue_store.move(first, "up")          # already at front
        with pytest.raises(RunStateError):
            queue_store.move(second, "down")       # already at end
        with pytest.raises(RunStateError):
            queue_store.move(first, "sideways")
        with pytest.raises(RunStateError):
            queue_store.move(999999999, "up")

    def test_json_round_trip_is_lossless(self):
        from backend.ops import queue_store

        run_id = _seed_run()
        entry = _entry(
            run_id,
            params_snapshot='{"temperature": null, "quick_test": true}',
            previous_current_index=None,
            previous_total_samples=0,
            nested={"list": [1, None, {"flag": True, "text": "caf\u00e9"}]},
        )
        assert queue_store.enqueue(entry, kind="retry") == 0
        # Nested keys round-trip losslessly; the provider key is the one
        # intentional exception (never persisted).
        assert queue_store.peek_all()[0] == {**entry, "api_key": ""}
        assert queue_store.dequeue() == {**entry, "api_key": ""}

    def test_insert_front_prepends(self):
        from backend.ops import queue_store

        first, second = _seed_run(), _seed_run()
        queue_store.enqueue(_entry(first))
        queue_store.enqueue(_entry(second))
        assert queue_store.insert_front(_entry(first)) == -1  # already queued
        third = _seed_run()
        assert queue_store.insert_front(_entry(third), kind="resume") == 0
        assert [e["run_id"] for e in queue_store.peek_all()] == [third, first, second]


class TestRestoreFromDb:
    def test_restore_rebuilds_mirror_and_drops_stale_rows(self):
        from backend.database import RunQueue, get_db
        from backend.ops import queue_store, state as _state

        live = _seed_run()
        finished = _seed_run(status="COMPLETED")
        orphan_id = 999999999
        with get_db() as db:
            db.add_all([
                RunQueue(run_id=live, position=0, entry_json=json.dumps(_entry(live)), kind="fresh"),
                RunQueue(run_id=finished, position=1, entry_json=json.dumps(_entry(finished)), kind="resume"),
                RunQueue(run_id=orphan_id, position=2, entry_json=json.dumps(_entry(orphan_id)), kind="batch"),
            ])
            db.commit()
        with _state._resume_queue_lock:
            _state._resume_queue.append({"run_id": -1})  # stale mirror content

        assert queue_store.restore_from_db() == 1
        with _state._resume_queue_lock:
            assert [e["run_id"] for e in _state._resume_queue] == [live]
        with get_db() as db:
            rows = db.query(RunQueue).order_by(RunQueue.position).all()
        assert [(r.run_id, r.position) for r in rows] == [(live, 0)]


class TestLifecycleIntegration:
    def test_enqueue_persists_and_cancel_removes_both_views(self):
        from backend.database import Run, RunQueue, get_db
        from backend.ops import state as _state
        from backend.ops.lifecycle import _enqueue_resume, cancel_queued_resume

        run_id = _seed_run()
        entry = _entry(run_id)
        with patch("backend.ops.lifecycle._fire_progress") as fire:
            assert _enqueue_resume(entry, kind="resume") == 0
        assert fire.call_args.args[1] == "queued"
        assert fire.call_args.kwargs["detail"] == {"position": 0}
        with _state._resume_queue_lock:
            assert [e["run_id"] for e in _state._resume_queue] == [run_id]
        with get_db() as db:
            row = db.query(RunQueue).filter(RunQueue.run_id == run_id).one()
            assert (row.position, row.kind) == (0, "resume")
            assert json.loads(row.entry_json) == {**entry, "api_key": ""}

        assert "will not start" in cancel_queued_resume(run_id)
        with get_db() as db:
            assert db.query(RunQueue).filter(RunQueue.run_id == run_id).count() == 0
            assert db.query(Run).filter(Run.id == run_id).first().status == "PAUSED"
        with _state._resume_queue_lock:
            assert _state._resume_queue == []

    def test_duplicate_resume_is_refused_by_db(self):
        from backend.ops import queue_store
        from backend.ops.lifecycle import _enqueue_resume

        run_id = _seed_run()
        assert _enqueue_resume(_entry(run_id), kind="resume") == 0
        assert _enqueue_resume(_entry(run_id), kind="resume") == -1
        assert len(queue_store.peek_all()) == 1

    def test_drain_removes_db_row_when_starting(self):
        from backend.database import Run, RunQueue, get_db
        from backend.ops.lifecycle import _drain_resume_queue, _enqueue_resume

        run_id = _seed_run()
        _enqueue_resume(_entry(run_id), kind="fresh")
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=MagicMock()), \
             patch("backend.ops.lifecycle._fire_progress"):
            assert _drain_resume_queue() == [run_id]
        with get_db() as db:
            assert db.query(RunQueue).filter(RunQueue.run_id == run_id).count() == 0
            assert db.query(Run).filter(Run.id == run_id).first().status == "RUNNING"

    def test_webhook_failure_never_breaks_a_transition(self):
        from backend.ops.lifecycle import _fire_progress

        run_id = _seed_run()
        with patch("backend.ops.webhooks.fire_run_progress",
                   side_effect=RuntimeError("webhook down"), create=True) as fire:
            _fire_progress(run_id, "queued", detail={"position": 0})
        # The webhook was attempted, and its failure did not escape.
        assert fire.called

    def test_provider_key_is_never_persisted(self):
        """API keys stay in memory; only the durable copy is redacted."""
        from backend.database import RunQueue, get_db
        from backend.ops import queue_store

        run_id = _seed_run()
        entry = _entry(run_id)  # carries api_key="secret"
        assert entry["api_key"] == "secret"  # caller's dict is untouched
        queue_store.enqueue(entry, kind="fresh")

        with get_db() as db:
            row = db.query(RunQueue).filter(RunQueue.run_id == run_id).one()
            assert "secret" not in row.entry_json
            assert json.loads(row.entry_json)["api_key"] == ""
        assert entry["api_key"] == "secret"
