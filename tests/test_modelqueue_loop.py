"""Model-queue loop coverage: skip / per-model failure / unload failure / halt.

Calls ``_run_model_queue_in_thread`` directly (via the ``backend.operations``
facade) with a mocked client + FakeBench-style benchmark — no threads are
spawned and no LLM calls are made. ``time.sleep`` is stubbed for speed.
"""
import json
import uuid
from unittest.mock import MagicMock, patch

API_URL = "http://127.0.0.1:1234/v1"


class _FakeClient:
    """Stands in for LMStudioClient: records load/unload, never touches network."""

    def __init__(self, unload_fail=False):
        self.loaded = []
        self.unloaded = []
        self.unload_fail = unload_fail
        self._rep_disabled = False

    async def load_model(self, model_id):
        self.loaded.append(model_id)
        return {"status_code": 200, "body": "ok"}

    async def unload_model(self, model_id):
        self.unloaded.append(model_id)
        if self.unload_fail:
            raise RuntimeError("unload boom")
        return {"status_code": 200}

    async def aclose(self):
        return None


def _make_fake_bench(behaviors, calls):
    """Build a FakeBench class driven by per-model behaviors.

    behaviors: {model_name: "ok" | "fail" | "skip" | "halt"}.
    "fail" raises inside run_evaluation (loop must mark FAILED + continue).
    "skip" sets the queue skip flag (loop must advance to the next model).
    "halt" calls the facade halt_model_queue (loop must stop the queue).
    """

    class FakeBench:
        def __init__(self, db, client, quick_test=False):
            pass

        async def run_evaluation(self, run_id, params):
            from backend.database import Run, get_db

            with get_db() as db:
                rec = db.query(Run).filter(Run.id == run_id).first()
                model = rec.model_name if rec else "?"
            calls.append(model)
            beh = behaviors.get(model, "ok")
            if beh == "skip":
                from backend.operations import _model_queue_lock, _model_queue_state

                with _model_queue_lock:
                    _model_queue_state["skip_model"] = True
            elif beh == "halt":
                from backend.operations import halt_model_queue

                halt_model_queue()
            elif beh == "fail":
                raise RuntimeError("boom-fake-bench")
            if beh == "halt":
                return None
            with get_db() as db2:
                rec2 = db2.query(Run).filter(Run.id == run_id).first()
                if rec2 is not None:
                    rec2.status = "COMPLETED"
                    rec2.total_samples = 1
                    rec2.current_index = 1
                    db2.commit()
            return None

    return FakeBench


def _run_queue(models, behaviors, unload_fail=False):
    """Run the queue loop synchronously with all I/O mocked. Returns (qid, client, calls)."""
    from backend.operations import _run_model_queue_in_thread
    from backend.ops.run_options import RunOptions

    client = _FakeClient(unload_fail=unload_fail)
    calls = []
    fake_bench_cls = _make_fake_bench(behaviors, calls)
    qid = str(uuid.uuid4())

    def _fake_instantiate(bn, db, client_arg, quick_test=False, **kwargs):
        return fake_bench_cls(db, client_arg, quick_test)

    with patch("backend.ops.modelqueue._make_client", return_value=client), \
         patch("backend.ops.modelqueue._instantiate_benchmark", side_effect=_fake_instantiate), \
         patch("backend.ops.modelqueue.time.sleep", return_value=None):
        _run_model_queue_in_thread(
            qid, models, RunOptions(api_url=API_URL, quick_test=True))
    return qid, client, calls


def _run_queue_load_failure(model_id, body="boom"):
    """Run the queue loop with a client whose load_model returns HTTP 500."""
    from backend.operations import _run_model_queue_in_thread
    from backend.ops.run_options import RunOptions

    class _FailLoadClient:
        def __init__(self):
            self._rep_disabled = False

        async def load_model(self, model):
            return {"status_code": 500, "body": body}

        async def unload_model(self, model):
            return {"status_code": 200}

        async def aclose(self):
            return None

    qid = str(uuid.uuid4())
    with patch("backend.ops.modelqueue._make_client", return_value=_FailLoadClient()), \
         patch("backend.ops.modelqueue.time.sleep", return_value=None):
        _run_model_queue_in_thread(
            qid, [(model_id, ["MMLU-Pro"])],
            RunOptions(api_url=API_URL, quick_test=True))
    return qid


def _run_statuses(qid):
    from backend.database import Run, get_db

    with get_db() as db:
        rows = db.query(Run).filter(Run.batch_id == qid).all()
        return {r.model_name: r.status for r in rows}


class TestModelQueueLoop:
    def test_skip_flag_mid_queue_advances_to_next_model(self):
        from backend.operations import (
            _model_queue_lock,
            _model_queue_state,
            get_model_queue_state,
        )

        models = [("m-skip-1", ["MMLU-Pro"]), ("m-skip-2", ["MMLU-Pro"])]
        qid, client, calls = _run_queue(models, {"m-skip-1": "skip"})
        assert client.loaded == ["m-skip-1", "m-skip-2"]
        assert calls == ["m-skip-1", "m-skip-2"]
        assert _run_statuses(qid) == {"m-skip-1": "COMPLETED", "m-skip-2": "COMPLETED"}
        assert get_model_queue_state()["status"] == "completed"
        with _model_queue_lock:
            assert _model_queue_state["skip_model"] is False

    def test_per_model_benchmark_failure_continues_to_next_model(self):
        from backend.operations import get_model_queue_state

        models = [("m-fail-1", ["MMLU-Pro"]), ("m-fail-2", ["MMLU-Pro"])]
        qid, client, calls = _run_queue(models, {"m-fail-1": "fail"})
        # Failed model still unloaded, queue advanced instead of aborting.
        assert client.loaded == ["m-fail-1", "m-fail-2"]
        assert calls == ["m-fail-1", "m-fail-2"]
        assert _run_statuses(qid) == {"m-fail-1": "FAILED", "m-fail-2": "COMPLETED"}
        assert get_model_queue_state()["status"] == "completed"

    def test_unload_failure_handled_without_crash(self):
        from backend.operations import get_model_queue_state

        models = [("m-unload-1", ["MMLU-Pro"]), ("m-unload-2", ["MMLU-Pro"])]
        qid, client, calls = _run_queue(models, {}, unload_fail=True)
        assert client.loaded == ["m-unload-1", "m-unload-2"]
        # Unload attempted for both models despite the exceptions.
        assert client.unloaded == ["m-unload-1", "m-unload-2"]
        assert calls == ["m-unload-1", "m-unload-2"]
        assert _run_statuses(qid) == {"m-unload-1": "COMPLETED", "m-unload-2": "COMPLETED"}
        assert get_model_queue_state()["status"] == "completed"

    def test_halt_mid_run_halts_runs_and_stops_queue(self):
        from backend.operations import get_model_queue_state

        models = [("m-halt-1", ["MMLU-Pro"]), ("m-halt-2", ["MMLU-Pro"])]
        qid, client, calls = _run_queue(models, {"m-halt-1": "halt"})
        # Second model never loaded; halted run stays HALTED in the DB.
        assert client.loaded == ["m-halt-1"]
        assert calls == ["m-halt-1"]
        assert _run_statuses(qid) == {"m-halt-1": "HALTED"}
        # Halt cleanup unloads the current model then resets the queue to
        # idle so a new queue can start (terminal "halted" is transient).
        assert client.unloaded == ["m-halt-1"]
        assert get_model_queue_state()["status"] == "idle"

    def test_start_after_failure_gets_fully_fresh_state(self):
        from backend.operations import (
            _model_queue_lock,
            _model_queue_state,
            get_model_queue_state,
            start_model_queue,
        )

        # A failing load leaves the failure message in the shared state…
        failed_qid = _run_queue_load_failure("qwen3.5-0.8b")
        failed_state = get_model_queue_state()
        assert "Failed to load qwen3.5-0.8b" in failed_state["message"]
        assert failed_state["status"] == "idle"

        # …and a finished queue can leave run_id + computed stat keys in the
        # shared dict (get_model_queue_state() injects them into its response).
        # Seed exactly that leaked state from the old queue.
        with _model_queue_lock:
            _model_queue_state.update({
                "run_id": 4242,
                "accuracy": "72%",
                "sample_progress": 18,
                "total_samples": 25,
                "avg_tps": 63.0,
                "avg_ttft": 0.3,
                "token_stats": "in 900 / out 400",
                "benchmarks_per_model": {"old-model": ["MMLU-Pro"]},
                "current_model_index": 4,
                "total_models": 7,
                "skip_model": True,
            })

        # Start a new queue without letting the thread run (capture it), so the
        # state inspected right after start reflects start_model_queue() itself.
        captured = {}

        class _FakeThread:
            def __init__(self, target=None, args=None, daemon=None):
                captured["args"] = args

            def start(self):
                captured["started"] = True

        from backend.ops.run_options import RunOptions
        with patch("backend.ops.modelqueue.threading.Thread", _FakeThread):
            qid, _msg = start_model_queue(
                [("fresh-model", ["MMLU-Pro"])],
                RunOptions(api_url=API_URL, quick_test=True))
        assert captured.get("started") is True
        assert qid != failed_qid

        fresh = get_model_queue_state()
        assert "Failed to load" not in fresh["message"]
        assert "fresh-model" in fresh["message"]  # e.g. "Loading fresh-model..."
        assert fresh["status"] in ("running", "pending")
        assert fresh["queue_id"] == qid
        assert fresh["models"] == ["fresh-model"]
        assert fresh["total_models"] == 1 and fresh["current_model_index"] == 0
        assert fresh["benchmarks_per_model"] == {}
        assert fresh["skip_model"] is False
        assert "run_id" not in fresh
        for key in ("accuracy", "sample_progress", "total_samples", "avg_tps", "avg_ttft", "token_stats"):
            assert fresh.get(key) is None, key


class TestQueueRunControls:
    """Per-run controls on a live model queue must control the queue itself."""

    def _seed_queue_run(self, status="RUNNING"):
        from backend.database import Run, get_db
        from backend.ops import state as _state

        qid = str(uuid.uuid4())
        with get_db() as db:
            rec = Run(model_name="m-controls", benchmark_name="MMLU-Pro", status=status,
                      batch_id=qid, total_samples=5, parameters="{}")
            db.add(rec)
            db.commit()
            db.refresh(rec)
            rid = rec.id
        with _state._model_queue_lock:
            _state._model_queue_state.update({
                "queue_id": qid, "status": "running", "models": ["m-controls"],
                "current_model_index": 0, "total_models": 1, "run_id": rid,
                "message": "",
            })
        return qid, rid

    def test_pause_and_resume_hold_the_queue_in_place(self):
        from backend.database import Run, get_db
        from backend.ops import state as _state
        from backend.operations import get_model_queue_state, pause_run, resume_run

        _qid, rid = self._seed_queue_run()
        msg = pause_run(rid)
        assert "Model queue paused" in msg
        state = get_model_queue_state()
        assert state["status"] == "paused" and state["run_id"] == rid
        with _state._pause_events_lock:
            assert _state._pause_events[rid].is_set()
        with get_db() as db:
            assert db.query(Run).filter(Run.id == rid).first().status == "PAUSED"

        from backend.ops.run_options import RunOptions
        msg = resume_run(rid, RunOptions(api_url=API_URL))
        assert "resumed in model queue" in msg
        assert get_model_queue_state()["status"] == "running"
        with _state._pause_events_lock:
            assert not _state._pause_events[rid].is_set()
        assert _state._resume_queue == []  # in-place resume never spawns a new thread
        with get_db() as db:
            assert db.query(Run).filter(Run.id == rid).first().status == "RUNNING"

    def test_resumed_queue_run_loads_and_unloads_its_model(self):
        from backend.database import Run, get_db
        from backend.operations import _start_benchmark_thread
        from backend.ops.run_options import RunOptions

        with get_db() as db:
            rec = Run(model_name="m-resume-load", benchmark_name="MMLU-Pro", status="PENDING",
                      total_samples=1, current_index=0,
                      parameters=json.dumps({"model_queue": True, "quick_test": True}))
            db.add(rec)
            db.commit()
            db.refresh(rec)
            rid = rec.id

        client = _FakeClient()

        class _DoneBench:
            def __init__(self, *args, **kwargs):
                pass

            async def run_evaluation(self, run_id, params):
                with get_db() as db:
                    row = db.query(Run).filter(Run.id == run_id).first()
                    if row:
                        row.status = "COMPLETED"
                        db.commit()

        with patch("backend.ops.lifecycle._make_client", return_value=client), \
             patch("backend.ops.lifecycle._instantiate_benchmark", side_effect=_DoneBench):
            thread = _start_benchmark_thread(
                rid, RunOptions(api_url=API_URL, temperature=None,
                                max_tokens=2048, quick_test=True),
                benchmark_name="MMLU-Pro")
            if thread is not None:
                thread.join(timeout=10)
        assert client.loaded == ["m-resume-load"]
        assert client.unloaded == ["m-resume-load"]

    def test_halt_run_in_live_queue_halts_the_queue(self):
        from backend.database import Run, get_db
        from backend.operations import get_model_queue_state, halt_run

        _qid, rid = self._seed_queue_run()
        msg = halt_run(rid)
        assert msg.startswith(f"Run {rid} halted.")
        assert get_model_queue_state()["status"] == "halted"
        with get_db() as db:
            rec = db.query(Run).filter(Run.id == rid).first()
            assert rec.status == "HALTED"
            assert rec.termination_reason == "halted"


class TestOpenRunControlRace:
    def test_open_run_does_not_resurrect_paused_run(self):
        from backend.benchmarks.base import BaseBenchmark
        from backend.database import Run

        class _FakeBench(BaseBenchmark):
            def load_dataset(self):
                return [{"task_id": "t/0"}]

            async def evaluate_sample(self, sample, params, model_name):
                return {}

        paused = Run(id=991, status="PAUSED", model_name="m", benchmark_name="MMLU-Pro",
                     current_index=0, total_samples=1)
        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = paused
        bench = _FakeBench(db, MagicMock())
        assert bench._open_run(991, {}) is None
        assert paused.status == "PAUSED"
        db.commit.assert_not_called()


def test_wait_for_idle_blocks_while_a_finishing_thread_chains(monkeypatch):
    """The model queue must not see the gap between a run's self-pop and chain.

    A finishing benchmark thread holds ``_resume_drain_lock`` across
    pop → chain → drain; ``_queue_wait_for_idle`` checks idleness under the
    same lock, so it can never decide "idle" inside that window and start
    loading the next model under a chained benchmark.

    Coordination is event-based (no sleeps): a signaling lock wrapper reports
    the moment the waiter starts acquiring the lock, and the main thread holds
    the real lock until the assertion is done.
    """
    import threading

    from backend.ops import modelqueue, state

    class _SignalingLock:
        """Set ``attempted`` when entered, then block on the real lock."""

        def __init__(self, inner, attempted):
            self._inner = inner
            self._attempted = attempted

        def __enter__(self):
            self._attempted.set()
            return self._inner.__enter__()

        def __exit__(self, *exc):
            return self._inner.__exit__(*exc)

    monkeypatch.setattr(state, "_active_threads", {})  # no run is active
    with state._model_queue_lock:
        saved = dict(state._model_queue_state)
        state._model_queue_state.update(status="idle", message="")
    real_lock = state._resume_drain_lock
    attempted = threading.Event()
    monkeypatch.setattr(
        state, "_resume_drain_lock", _SignalingLock(real_lock, attempted))
    try:
        waiter = threading.Thread(target=modelqueue._queue_wait_for_idle, daemon=True)
        with real_lock:  # held = a finishing thread is chaining
            waiter.start()
            assert attempted.wait(timeout=5), "waiter never tried to acquire the lock"
            with state._model_queue_lock:
                assert state._model_queue_state["status"] == "pending"
        waiter.join(timeout=5)
        assert not waiter.is_alive()
        with state._model_queue_lock:
            assert state._model_queue_state["status"] == "running"
    finally:
        with state._model_queue_lock:
            state._model_queue_state.clear()
            state._model_queue_state.update(saved)


def test_staging_reuses_existing_run_rows():
    """Resume staging is idempotent: no duplicate rows for the same benchmark."""
    from backend.database import Run, get_db
    from backend.ops.modelqueue import _QueueConfig, _stage_model_runs
    from backend.ops.run_options import RunOptions

    qid = str(uuid.uuid4())
    with get_db() as db:
        rec = Run(model_name="m1", benchmark_name="MMLU-Pro", status="PAUSED",
                  batch_id=qid, parameters="{}")
        db.add(rec)
        db.commit()
        db.refresh(rec)
        rid = rec.id

    cfg = _QueueConfig(
        qid, [("m1", ["MMLU-Pro"])],
        RunOptions(api_url=API_URL, quick_test=True))
    assert _stage_model_runs(cfg, "m1", ["MMLU-Pro"]) == [rid]
    with get_db() as db:
        assert db.query(Run).filter(Run.batch_id == qid).count() == 1


def test_interrupted_queue_restores_and_resumes(monkeypatch):
    """A persisted checkpoint rehydrates at startup and resumes at the gap."""
    from backend.database import ModelQueue, Run, get_db
    from backend.ops import modelqueue as mq

    qid = str(uuid.uuid4())
    definition = {
        "model_benchmarks": [["m-resume", ["MMLU-Pro", "HumanEval"]]],
        "config": {"api_url": API_URL, "quick_test": True, "max_tokens": 2048},
    }
    with get_db() as db:
        db.add(ModelQueue(queue_id=qid, definition_json=json.dumps(definition),
                          current_model_index=0, current_benchmark_index=1,
                          status="running"))
        done = Run(model_name="m-resume", benchmark_name="MMLU-Pro", status="COMPLETED",
                   batch_id=qid, total_samples=1, current_index=1, parameters="{}")
        interrupted = Run(model_name="m-resume", benchmark_name="HumanEval",
                          status="RUNNING", batch_id=qid, parameters="{}")
        db.add_all([done, interrupted])
        db.commit()
        db.refresh(interrupted)
        interrupted_id = interrupted.id

    # Startup restore: the interrupted RUNNING row stays resumable (PAUSED),
    # and the queue state is rehydrated without being live.
    assert mq.restore_interrupted_model_queues() is True
    with get_db() as db:
        assert db.query(Run).filter(Run.id == interrupted_id).first().status == "PAUSED"
    assert mq.get_model_queue_state()["status"] == "interrupted"

    # Resume: capture the worker config instead of starting a real thread.
    captured = {}

    class _Thread:
        def __init__(self, target=None, args=None, daemon=None, name=None):
            captured["target"], captured["args"] = target, args

        def start(self):
            captured["started"] = True

    monkeypatch.setattr(mq.threading, "Thread", _Thread)
    assert mq.resume_model_queue()[0] == qid
    assert captured["started"] is True
    cfg = captured["args"][0]
    assert cfg.resume and cfg.start_model_index == 0 and cfg.start_benchmark_index == 1

    # Run the captured worker synchronously with mocked I/O.
    client = _FakeClient()
    calls = []
    fake_bench_cls = _make_fake_bench({}, calls)

    def _fake_instantiate(bn, db, client_arg, quick_test=False, **kwargs):
        return fake_bench_cls(db, client_arg, quick_test)

    with patch("backend.ops.modelqueue._make_client", return_value=client), \
         patch("backend.ops.modelqueue._instantiate_benchmark", side_effect=_fake_instantiate), \
         patch("backend.ops.modelqueue.time.sleep", return_value=None):
        captured["target"](*captured["args"])

    # The completed benchmark was skipped; only the interrupted one ran.
    assert calls == ["m-resume"]
    with get_db() as db:
        assert db.query(Run).filter(Run.id == interrupted_id).first().status == "COMPLETED"
        assert db.query(ModelQueue).filter(ModelQueue.queue_id == qid).first().status == "completed"
