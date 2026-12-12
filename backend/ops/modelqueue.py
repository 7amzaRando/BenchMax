"""Multi-model queue: load → run → unload → next (sequential)."""

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.orm import joinedload

from backend.database import Run, get_db

import backend.ops.state as _state  # noqa: E402
from backend.ops.state import (  # noqa: E402
    _halt_events,
    _halt_events_lock,
    _pause_events,
    _pause_events_lock,
    _model_queue_state,
    _model_queue_lock,
    clear_active_batch,
)

from backend.ops.bench import (
    _build_run_params,
    _instantiate_benchmark,
    _make_client,
    _run_async,
    benchmark_exists,
    expand_paired_benchmarks,
    paired_role_map,
    HUMANEVAL_PAIR,
)
from backend.ops.stats import (
    _build_token_stats_str,
    _compute_result_stats,
)

logger = logging.getLogger(__name__)


def _fresh_model_queue_state(queue_id: str, model_benchmarks: list[tuple[str, list[str]]]) -> dict:
    """Completely fresh ``_model_queue_state`` payload for a new model queue.

    A previous queue can leave stale keys behind: a lingering failure message,
    a ``run_id`` pointing at the old queue's last run (which made
    ``get_model_queue_state()`` inject that run's stats into the new queue's
    ``/api/model-queue/active`` response), ``benchmarks_per_model`` entries for
    old models, or a pending ``skip_model``. Building a brand-new dict avoids
    carrying any of that over.

    The stat keys (accuracy, sample_progress, total_samples, avg_tps, avg_ttft,
    token_stats) are intentionally absent: ``get_model_queue_state()`` computes
    them per-response from ``run_id``, so with ``run_id`` reset there is no
    stale stats source. Emitting them as nulls instead would make the frontend
    render its stats block with literal "null" values.

    Provider credentials (``api_url``/``api_key``) are deliberately NOT part of
    this payload: the state dict is returned verbatim by
    ``GET /api/model-queue/active``, so anything stored here is broadcast to
    the UI, CLI and any LAN client. The queue thread closes over the raw
    credentials argument instead (see ``_run_model_queue_in_thread``).
    """
    first_model = model_benchmarks[0][0] if model_benchmarks else ""
    return {
        "queue_id": queue_id,
        "models": [m for m, _ in model_benchmarks],
        "current_model_index": 0,
        "total_models": len(model_benchmarks),
        "benchmarks_per_model": {},
        "current_benchmark": f"Loading {first_model}...",
        "status": "running",
        "message": f"Loading {first_model}...",
        "skip_model": False,
    }


def _queue_skip_model_requested() -> bool:
    with _model_queue_lock:
        return _model_queue_state.get("skip_model", False)


def _clear_skip_model_flag():
    with _model_queue_lock:
        _model_queue_state["skip_model"] = False


def _queue_halted() -> bool:
    """Check if the model queue has been halted (thread-safe)."""
    with _model_queue_lock:
        return _model_queue_state["status"] == "halted"


@dataclass(frozen=True)
class _QueueConfig:
    """Immutable config snapshot for one model-queue worker (avoids 12 positional args)."""

    queue_id: str
    model_benchmarks: list[tuple[str, list[str]]]
    api_url: str
    api_key: str
    temp: float
    max_tokens: int
    sys_prompt: str
    quick_test: bool
    disable_rep_detection: bool = False
    context_length: Optional[int] = None
    stream_timeout: Optional[float] = None
    stream_retries: Optional[int] = None
    # Restart resume: skip earlier models/benchmarks and reuse staged run rows.
    resume: bool = False
    start_model_index: int = 0
    start_benchmark_index: int = 0


# Statuses that mean "unfinished": a persisted row left in one of these at
# startup is an interrupted queue that can be resumed.
_QUEUE_TERMINAL_STATUSES = frozenset({"completed", "halted", "failed"})
_QUEUE_MAX_ROWS = 20  # bounded history; older terminal rows are pruned


def _queue_definition(cfg: _QueueConfig) -> dict:
    """Persistable definition of a queue. Never contains the api_key."""
    return {
        "model_benchmarks": [[m, list(b)] for m, b in cfg.model_benchmarks],
        "config": {
            "api_url": cfg.api_url,
            "temp": cfg.temp,
            "max_tokens": cfg.max_tokens,
            "sys_prompt": cfg.sys_prompt,
            "quick_test": cfg.quick_test,
            "disable_rep_detection": cfg.disable_rep_detection,
            "context_length": cfg.context_length,
            "stream_timeout": cfg.stream_timeout,
            "stream_retries": cfg.stream_retries,
        },
    }


def _persist_queue(cfg: _QueueConfig, *, model_index: Optional[int] = None,
                   benchmark_index: Optional[int] = None,
                   status: Optional[str] = None) -> None:
    """Create/update the durable checkpoint row for ``cfg.queue_id``.

    Best effort: a checkpoint failure is logged but never kills a running
    queue (the in-memory state remains authoritative for this process).
    """
    from backend.database import ModelQueue

    try:
        with get_db() as db:
            row = db.query(ModelQueue).filter(ModelQueue.queue_id == cfg.queue_id).first()
            if row is None:
                row = ModelQueue(queue_id=cfg.queue_id,
                                 definition_json=json.dumps(_queue_definition(cfg)))
                db.add(row)
            if model_index is not None:
                row.current_model_index = int(model_index)
            if benchmark_index is not None:
                row.current_benchmark_index = int(benchmark_index)
            if status is not None:
                row.status = status
            db.commit()
    except Exception:
        logger.warning("Model queue checkpoint failed (queue %s)", cfg.queue_id, exc_info=True)


def _persist_queue_terminal(queue_id: str, status: str) -> None:
    """Record the terminal status and keep the checkpoint table bounded."""
    from backend.database import ModelQueue

    try:
        with get_db() as db:
            row = db.query(ModelQueue).filter(ModelQueue.queue_id == queue_id).first()
            if row is not None:
                row.status = status
            stale = (db.query(ModelQueue)
                     .order_by(ModelQueue.updated_at.desc())
                     .offset(_QUEUE_MAX_ROWS).all())
            for old in stale:
                db.delete(old)
            db.commit()
    except Exception:
        logger.warning("Model queue terminal checkpoint failed (queue %s)", queue_id, exc_info=True)


def restore_interrupted_model_queues() -> bool:
    """Rehydrate the newest unfinished queue after a restart.

    Called from the app lifespan BEFORE the stale-run sweep so the queue's
    interrupted RUNNING rows are marked PAUSED (resumable) instead of FAILED.
    Returns True when a queue was restored and can be resumed.
    """
    from backend.database import ModelQueue, Run

    try:
        with get_db() as db:
            row = (db.query(ModelQueue)
                   .filter(ModelQueue.status.notin_(list(_QUEUE_TERMINAL_STATUSES)))
                   .order_by(ModelQueue.updated_at.desc()).first())
            if row is None:
                return False
            try:
                definition = json.loads(row.definition_json)
                model_benchmarks = [(str(m), list(b))
                                    for m, b in definition["model_benchmarks"]]
            except (TypeError, ValueError, KeyError) as exc:
                logger.warning(
                    "Model queue %s: unreadable definition (%s) — discarding.",
                    row.queue_id, exc)
                row.status = "failed"
                db.commit()
                return False
            # Keep the queue's rows resumable: the sweep below marks RUNNING
            # rows FAILED (server_restart), which would lose the queue's pass.
            for rec in db.query(Run).filter(Run.batch_id == row.queue_id).all():
                if rec.status == "RUNNING":
                    rec.status = "PAUSED"
                    rec.termination_reason = "server_restart"
            row.status = "interrupted"
            db.commit()
            queue_id = row.queue_id
            start_mi = int(row.current_model_index or 0)
            start_bi = int(row.current_benchmark_index or 0)
    except Exception:
        logger.warning("Model queue restore failed (non-fatal)", exc_info=True)
        return False

    with _model_queue_lock:
        _model_queue_state.clear()
        _model_queue_state.update(_fresh_model_queue_state(queue_id, model_benchmarks))
        _model_queue_state.update({
            "current_model_index": start_mi,
            # "interrupted" is deliberately NOT a live status: the queue is
            # not running, so resume_model_queue() (and halt) can act on it.
            "status": "interrupted",
            "message": "Interrupted queue restored — waiting to resume…",
        })
    logger.warning("Restored interrupted model queue %s at model %d/%d (resume to continue).",
                   queue_id, start_mi + 1, len(model_benchmarks))
    return True


def resume_model_queue(api_key: str = "") -> tuple[str, str]:
    """Resume the interrupted queue from its persisted checkpoint.

    Provider API keys are never persisted, so a resumed queue relies on the
    locally connected provider unless ``api_key`` is supplied here (it stays
    in memory only).
    """
    from backend.database import ModelQueue

    if _state.model_queue_is_live():
        return "", "A model queue is already running. Halt it first."
    try:
        with get_db() as db:
            row = (db.query(ModelQueue)
                   .filter(ModelQueue.status == "interrupted")
                   .order_by(ModelQueue.updated_at.desc()).first())
            if row is None:
                return "", "No interrupted model queue to resume."
            definition = json.loads(row.definition_json)
            queue_id = row.queue_id
            start_mi = int(row.current_model_index or 0)
            start_bi = int(row.current_benchmark_index or 0)
    except (TypeError, ValueError) as exc:
        return "", f"Interrupted queue definition is unreadable: {exc}"

    cfg = _QueueConfig(
        queue_id=queue_id,
        model_benchmarks=[(str(m), list(b)) for m, b in definition["model_benchmarks"]],
        api_url=str((definition.get("config") or {}).get("api_url") or ""),
        api_key=api_key or "",
        temp=(definition.get("config") or {}).get("temp", 0.0),
        max_tokens=(definition.get("config") or {}).get("max_tokens", 2048),
        sys_prompt=(definition.get("config") or {}).get("sys_prompt", ""),
        quick_test=bool((definition.get("config") or {}).get("quick_test", False)),
        disable_rep_detection=bool(
            (definition.get("config") or {}).get("disable_rep_detection", False)),
        context_length=(definition.get("config") or {}).get("context_length"),
        stream_timeout=(definition.get("config") or {}).get("stream_timeout"),
        stream_retries=(definition.get("config") or {}).get("stream_retries"),
        resume=True,
        start_model_index=start_mi,
        start_benchmark_index=start_bi,
    )
    with _model_queue_lock:
        _model_queue_state.clear()
        fresh = _fresh_model_queue_state(queue_id, cfg.model_benchmarks)
        fresh["current_model_index"] = start_mi
        fresh["status"] = "pending"
        fresh["message"] = "Resuming interrupted queue…"
        _model_queue_state.update(fresh)

    thread = threading.Thread(
        target=_run_model_queue_worker, args=(cfg,), daemon=True)
    thread.start()
    note = "" if api_key else " (provider key not persisted; using local connection)"
    return queue_id, (
        f"Model queue resumed from model {start_mi + 1}/{len(cfg.model_benchmarks)}"
        f", benchmark {start_bi + 1}.{note}")


def _queue_wait_for_idle() -> None:
    """Wait until no benchmark thread is active; halting works while waiting.

    The idle check runs under ``_resume_drain_lock``, the same lock a finishing
    benchmark thread holds across its self-pop + batch chain + resume drain.
    Without it, this loop could see the empty window between a finishing
    thread's pop and the chained thread's registration and start loading the
    next model while a chained benchmark is about to run.
    """
    with _model_queue_lock:
        _model_queue_state["status"] = "pending"
        _model_queue_state["message"] = "Waiting for the active run to finish…"
    while True:
        with _state._resume_drain_lock:
            with _state._active_threads_lock:
                idle = not _state._active_threads
        if idle or _queue_halted():
            break
        time.sleep(1)
    if not _queue_halted():
        with _model_queue_lock:
            _model_queue_state["status"] = "running"
            _model_queue_state["message"] = ""


def _queue_load_model(client, model_id: str) -> bool:
    """Load a model; on failure record the terminal failed state and return False."""
    try:
        load_result = _run_async(client.load_model(model_id))
        if load_result.get("error") or load_result.get("status_code", 200) >= 400:
            err = load_result.get("error") or f"HTTP {load_result.get('status_code')}: {load_result.get('body', '')}"
            logger.error(f"Model load failed for {model_id}: {err}")
            with _model_queue_lock:
                _model_queue_state["status"] = "failed"
                _model_queue_state["message"] = f"Failed to load {model_id}: {err}"
            return False
        time.sleep(2)
    except Exception as e:
        logger.error(f"Model load exception for {model_id}: {e}")
        with _model_queue_lock:
            _model_queue_state["status"] = "failed"
            _model_queue_state["message"] = f"Failed to load {model_id}: {e}"
        return False
    return True


def _stage_model_runs(cfg: _QueueConfig, model_id: str, benches: list[str]) -> list[int]:
    """Create (or reuse) one Run row per benchmark on this model.

    Idempotent per (queue_id, model, benchmark): a resumed queue finds the
    rows the interrupted pass already staged and reuses their ids instead of
    duplicating the work.
    """
    roles = paired_role_map(benches)
    pair_token = f"{cfg.queue_id}:{model_id}" if roles else None
    primary_ids: dict[str, int] = {}
    with get_db() as db:
        run_ids_for_model = []
        for bn in benches:
            existing = (db.query(Run)
                        .filter(Run.batch_id == cfg.queue_id,
                                Run.model_name == model_id,
                                Run.benchmark_name == bn)
                        .order_by(Run.id).first())
            if existing is not None:
                primary_ids.setdefault(bn, existing.id)
                run_ids_for_model.append(existing.id)
                continue
            mparams = _build_run_params(
                cfg.api_url, cfg.max_tokens, cfg.sys_prompt, cfg.temp, cfg.quick_test,
                cfg.disable_rep_detection, cfg.context_length, cfg.stream_timeout, cfg.stream_retries,
            )
            # Marks the row as model-queue-owned so a later standalone
            # resume loads/unloads the right model (the queue itself
            # is gone by then and cannot do it).
            mparams["model_queue"] = True
            if roles and bn in roles:
                mparams["_he_pair_token"] = pair_token
                mparams["_he_pair_role"] = roles[bn]
                if roles[bn] == "secondary":
                    mparams["_he_pair_primary_id"] = primary_ids.get(HUMANEVAL_PAIR[bn])
            run = Run(
                model_name=model_id,
                benchmark_name=bn,
                status="PENDING",
                batch_id=cfg.queue_id,
                parameters=json.dumps(mparams),
            )
            db.add(run)
            db.commit()
            db.refresh(run)
            primary_ids.setdefault(bn, run.id)
            run_ids_for_model.append(run.id)
    return run_ids_for_model


def _queue_wait_unpaused() -> None:
    """Hold in the gap between benchmarks while the queue is paused."""
    while not _queue_halted():
        with _model_queue_lock:
            paused = _model_queue_state.get("status") == "paused"
        if not paused:
            break
        time.sleep(0.5)


def _execute_queued_benchmark(
    cfg: _QueueConfig, client, model_id: str, bn: str, run_id: int
) -> None:
    """Stage one queued Run row and execute its benchmark evaluation in-place."""
    with get_db() as db2:
        try:
            run_rec = db2.query(Run).filter(Run.id == run_id).first()
            if not run_rec:
                logger.error(f"Run {run_id} not found")
                return
            params = run_rec.get_parameters()
            from backend.ops.observability import net_snapshot, utcnow
            staged_meta = params.pop("_run_meta", None) or {}
            if staged_meta:
                run_rec.set_meta(staged_meta)
            run_rec.detection_off = bool(
                params.get("disable_repetition_detection", False))
            run_rec.queued_at = (run_rec.queued_at or run_rec.created_at or utcnow())
            run_rec.started_at = utcnow()
            net_before = net_snapshot()
            if cfg.temp is not None:
                params["temperature"] = cfg.temp
            elif "temperature" in params:
                del params["temperature"]
            params["max_completion_tokens"] = cfg.max_tokens
            params["system_prompt"] = cfg.sys_prompt
            params.pop("api_key", None)  # never persist provider keys (see _start_benchmark_thread)
            with _halt_events_lock:
                halt_ev = _halt_events.get(run_rec.id)
                if halt_ev is None:
                    halt_ev = threading.Event()
                    _halt_events[run_rec.id] = halt_ev
                # A previous halt/skip must not kill this pass.
                halt_ev.clear()
            with _pause_events_lock:
                pause_ev = _pause_events.get(run_rec.id)
                if pause_ev is None:
                    pause_ev = threading.Event()
                    _pause_events[run_rec.id] = pause_ev
                pause_ev.clear()
            params["_halt_event"] = halt_ev
            params["_pause_event"] = pause_ev
            client._halt_event = halt_ev
            params_for_db = {k: v for k, v in params.items()
                             if k not in ("_halt_event", "_pause_event")}
            run_rec.set_parameters(params_for_db)
            db2.commit()

            client._rep_disabled = params.get("disable_repetition_detection", False)
            try:
                from backend.ops.observability import model_meta
                run_rec.set_meta(model_meta(
                    client, run_rec.model_name,
                    metadata=_run_async(client.get_models_metadata())))
            except Exception:
                logger.debug("Model queue model metadata capture failed", exc_info=True)
            bench = _instantiate_benchmark(bn, db2, client, cfg.quick_test)
            from backend.telemetry.run_sampler import start_run_sampler, stop_run_sampler
            start_run_sampler(run_rec.id)

            async def _run_and_close():
                # Close the pool in the scope that used it; a
                # fresh-loop aclose() only sees dead loops.
                try:
                    await bench.run_evaluation(run_rec.id, params)
                finally:
                    try:
                        await client.aclose()
                    except Exception:
                        logger.warning("Model queue: error closing HTTP client", exc_info=True)

            try:
                _run_async(_run_and_close())
            finally:
                stop_run_sampler(run_rec.id)
                try:
                    from backend.ops.lifecycle import _finalize_run_observability
                    _finalize_run_observability(run_rec.id, net_before)
                except Exception:
                    logger.debug("Model queue run observability failed", exc_info=True)
        except Exception as e:
            logger.error(f"Model queue benchmark error ({model_id} / {bn}): {e}", exc_info=True)
            try:
                run_rec_err = db2.query(Run).filter(Run.id == run_id).first()
                if run_rec_err and run_rec_err.status not in ("COMPLETED", "HALTED", "FAILED"):
                    run_rec_err.status = "FAILED"
                    db2.commit()
            except Exception as e3:
                logger.warning(f"Error marking run {run_id} as FAILED: {e3}")


def _cleanup_queue(cfg: _QueueConfig, client) -> None:
    """Terminal cleanup: unload on halt, fail leftovers, drop events, drain resumes."""
    queue_id = cfg.queue_id
    # One consistent snapshot of the queue state for all cleanup branches
    # (the worker may mutate it concurrently while we decide what to do).
    with _model_queue_lock:
        _final_state = dict(_model_queue_state)
    # Record the terminal outcome durably before any state reset below.
    _persist_queue_terminal(
        queue_id,
        "halted" if _queue_halted()
        else _final_state.get("status")
        if _final_state.get("status") in _QUEUE_TERMINAL_STATUSES
        else "failed",
    )
    # Halt cleanup: unload current model, reset global state
    if _queue_halted():
        model_to_unload = None
        with _model_queue_lock:
            idx = _model_queue_state.get("current_model_index", 0)
            models = _model_queue_state["models"]
            if idx < len(models):
                model_to_unload = models[idx]
        if model_to_unload:
            try:
                halt_client = _make_client(cfg.api_url, cfg.api_key)
                _run_async(halt_client.unload_model(model_to_unload))
                logger.info(f"Halt cleanup: unloaded model {model_to_unload}")
            except Exception as e:
                logger.warning(f"Halt cleanup: unload of {model_to_unload} failed: {e}")
        with _model_queue_lock:
            _model_queue_state["status"] = "idle"
            _model_queue_state["queue_id"] = None
            _model_queue_state.pop("run_id", None)
        # Only clear the batch marker if it points at THIS queue (a
        # queue run resumed via resume_run stores the queue's id as
        # the batch marker) — never wipe an unrelated regular batch.
        if _state.batch_is_active(queue_id):
            clear_active_batch()
    elif _final_state.get("status") == "failed":
        # A load error killed the queue — mark leftover PENDING runs as
        # FAILED so they're not stuck in limbo, then reset to idle so a
        # new queue can start (previously the state stayed "failed" forever).
        qid = _final_state.get("queue_id")
        if qid:
            with get_db() as db_f:
                try:
                    leftover = db_f.query(Run).filter(
                        Run.batch_id == qid,
                        Run.status == "PENDING",
                    ).all()
                    for lr in leftover:
                        lr.status = "FAILED"
                    if leftover:
                        db_f.commit()
                        logger.info(f"Model queue failed: marked {len(leftover)} leftover run(s) as FAILED.")
                except Exception as e_f:
                    logger.error(f"Model queue failed-cleanup DB error: {e_f}")
        with _model_queue_lock:
            _model_queue_state["status"] = "idle"
            _model_queue_state["queue_id"] = None
            _model_queue_state.pop("run_id", None)
        if qid and _state.batch_is_active(qid):
            clear_active_batch()
    # Per-run control events are one-shot: drop them so a future run with
    # a reused row id can't inherit a stale halt/pause signal.
    try:
        with get_db() as db_ev:
            ids = [r[0] for r in db_ev.query(Run.id).filter(Run.batch_id == queue_id).all()]
        with _halt_events_lock:
            for rid in ids:
                _halt_events.pop(rid, None)
        with _pause_events_lock:
            for rid in ids:
                _pause_events.pop(rid, None)
    except Exception as e_ev:
        logger.debug("Model queue control-event cleanup failed: %s", e_ev, exc_info=True)
    try:
        _run_async(client.aclose())
    except Exception as e_close:
        logger.warning(f"Error closing HTTP client: {e_close}")
    # Queue finished (completed/halted/failed) — start the next queued
    # run if one is waiting. The resume drain only fires from benchmark
    # threads, so the model queue triggers it explicitly.
    try:
        from backend.ops.lifecycle import _drain_resume_queue
        _drain_resume_queue()
    except Exception:
        logger.warning("Model queue: resume-queue drain failed", exc_info=True)


def _run_model_queue_in_thread(
    queue_id: str,
    model_benchmarks: list[tuple[str, list[str]]],
    api_url: str,
    api_key: str,
    temp: float,
    max_tokens: int,
    sys_prompt: str,
    quick_test: bool,
    disable_rep_detection: bool = False,
    context_length: Optional[int] = None,
    stream_timeout: Optional[float] = None,
    stream_retries: Optional[int] = None,
):
    """Back-compat positional entry point (callers include tests + start_model_queue)."""
    _run_model_queue_worker(_QueueConfig(
        queue_id, model_benchmarks, api_url, api_key, temp, max_tokens, sys_prompt,
        quick_test, disable_rep_detection, context_length, stream_timeout, stream_retries,
    ))


def _prepare_queued_run(run_id: int) -> bool:
    """Make a leftover queue run runnable again; False when nothing to run.

    After a restart the queue's runs can be PAUSED (interrupted), FAILED
    (older sweep) or PENDING. ``_open_run()`` refuses anything but PENDING, so
    a resumed queue resets them. COMPLETED and HALTED rows are left alone: a
    halt means the user stopped the queue.
    """
    with get_db() as db:
        rec = db.query(Run).filter(Run.id == run_id).first()
        if rec is None or rec.status in ("COMPLETED", "HALTED"):
            return False
        if rec.status != "PENDING":
            rec.status = "PENDING"
            rec.termination_reason = None
            db.commit()
        return True


def _run_model_queue_worker(cfg: _QueueConfig) -> None:
    """Load → run benchmarks → unload for every model, sequentially."""
    client = _make_client(cfg.api_url, cfg.api_key)

    with _model_queue_lock:
        _model_queue_state.clear()
        fresh = _fresh_model_queue_state(cfg.queue_id, cfg.model_benchmarks)
        if cfg.resume:
            fresh.update({
                "current_model_index": cfg.start_model_index,
                "status": "pending",
                "message": "Resuming interrupted queue…",
            })
        _model_queue_state.update(fresh)
    _persist_queue(cfg, model_index=cfg.start_model_index,
                   benchmark_index=cfg.start_benchmark_index, status="running")

    # Never overlap with a running benchmark: wait for idle before touching
    # the GPU. The model queue loads/unloads models on demand, and a fresh
    # run starting concurrently would race the load (or hit LM Studio while
    # the wrong model is loaded).
    _queue_wait_for_idle()
    try:
        for mi, (model_id, benches) in enumerate(cfg.model_benchmarks):
            if mi < cfg.start_model_index:
                continue  # already finished before the restart
            if _queue_halted():
                break
            # A skip requested while the previous model was unloading should
            # move on to the NEXT model — not end the whole queue.
            if _queue_skip_model_requested():
                _clear_skip_model_flag()
                with _model_queue_lock:
                    _model_queue_state["current_benchmark"] = f"Skipping {model_id}..."
                continue

            with _model_queue_lock:
                _model_queue_state["current_model_index"] = mi
                _model_queue_state["current_benchmark"] = f"Loading {model_id}..."
            _persist_queue(cfg, model_index=mi, benchmark_index=0)

            if not _queue_load_model(client, model_id):
                return

            if _queue_halted():
                try:
                    _run_async(client.unload_model(model_id))
                except Exception as e2:
                    logger.warning(f"Error unloading model {model_id}: {e2}")
                break

            run_ids_for_model = _stage_model_runs(cfg, model_id, benches)

            with _model_queue_lock:
                _model_queue_state["current_benchmark"] = f"Running on {model_id}"
                _model_queue_state["benchmarks_per_model"][model_id] = benches

            for bi, bn in enumerate(benches):
                if mi == cfg.start_model_index and bi < cfg.start_benchmark_index:
                    continue  # already finished before the restart
                if _queue_halted():
                    break
                # Pause can arrive in the gap between benchmarks (no thread
                # waiting inside run_evaluation) — hold here until resumed.
                _queue_wait_unpaused()
                if _queue_halted():
                    break
                # NOTE: do NOT clear the skip flag here — clearing at iteration
                # start races with a user click during the previous benchmark's
                # completion window and silently drops the skip. The flag is
                # only consumed below (and after the model unloads).

                if not _prepare_queued_run(run_ids_for_model[bi]):
                    logger.info(
                        "Model queue: run %s already completed — skipping %s.",
                        run_ids_for_model[bi], bn)
                    continue

                with _model_queue_lock:
                    _model_queue_state["current_benchmark"] = f"{model_id} — {bn} ({bi+1}/{len(benches)})"
                    _model_queue_state["run_id"] = run_ids_for_model[bi]
                _persist_queue(cfg, model_index=mi, benchmark_index=bi)

                _execute_queued_benchmark(cfg, client, model_id, bn, run_ids_for_model[bi])

                # After each benchmark, skip remaining benchmarks on this model if requested
                if _queue_skip_model_requested():
                    _clear_skip_model_flag()
                    break

            # Unload model (only if not halted — halt has its own cleanup)
            if not _queue_halted():
                with _model_queue_lock:
                    _model_queue_state["current_benchmark"] = f"Unloading {model_id}..."
                    _model_queue_state.pop("run_id", None)
                try:
                    _run_async(client.unload_model(model_id))
                    time.sleep(1)
                except Exception as unload_err:
                    logger.warning(f"Model unload warning for {model_id}: {unload_err}")
                _clear_skip_model_flag()

        # All models done or skipped/halted — set terminal state
        with _model_queue_lock:
            if _model_queue_state["status"] == "halted":
                _model_queue_state["message"] = "Queue halted."
            elif _model_queue_state["status"] != "failed":
                _model_queue_state["status"] = "completed"
                _model_queue_state["message"] = f"All {len(cfg.model_benchmarks)} model(s) completed."
    except Exception as e:
        # Crash path: an unexpected exception must not leave the queue stuck on
        # status="running" with a stale "Loading X..." message. Mark it failed
        # (keeping the real reason) unless the user asked to halt — the finally
        # block then runs the usual failed/halted cleanup (leftover PENDING
        # runs → FAILED, state reset to idle so a new queue can start).
        logger.exception(f"Model queue crashed: {e}")
        with _model_queue_lock:
            if _model_queue_state.get("status") != "halted":
                _model_queue_state["status"] = "failed"
                _model_queue_state["message"] = f"Queue failed: {e}"
    finally:
        _cleanup_queue(cfg, client)


def _supersede_interrupted_queues(queue_id: str) -> None:
    """A brand-new queue wins: old restored checkpoints are no longer resumable."""
    from backend.database import ModelQueue

    try:
        with get_db() as db:
            rows = (db.query(ModelQueue)
                    .filter(ModelQueue.queue_id != queue_id,
                            ModelQueue.status.notin_(list(_QUEUE_TERMINAL_STATUSES)))
                    .all())
            for row in rows:
                row.status = "halted"
            if rows:
                db.commit()
                logger.info("Superseded %d interrupted model queue(s).", len(rows))
    except Exception:
        logger.warning("Model queue supersede failed (non-fatal)", exc_info=True)


def start_model_queue(
    model_benchmarks: list[tuple[str, list[str]]],
    api_url: str,
    api_key: str = "",
    temp: float = 0.0,
    max_tokens: int = 2048,
    sys_prompt: str = "",
    quick_test: bool = False,
    disable_rep_detection: bool = False,
    context_length: Optional[int] = None,
    stream_timeout: Optional[float] = None,
    stream_retries: Optional[int] = None,
) -> tuple[str, str]:
    """Start a model queue — multiple models, each running all benchmarks sequentially.

    For each model: load via LM Studio API → run all benchmarks → unload.
    State tracked in ``_model_queue_state`` dict. Halt sets all PENDING/RUNNING
    runs to HALTED and unloads the current model.

    Args:
        model_benchmarks: List of (model_id, [benchmark_names]) tuples.
        api_url: LM Studio / API base URL.
        api_key: API key for cloud providers.
        temp: Sampling temperature.
        max_tokens: Maximum completion tokens.
        sys_prompt: Optional system prompt.
        quick_test: Use 5-sample mini datasets.
        disable_rep_detection: Disable anti-loop detection.
        context_length: Optional context window length override.

    Returns:
        Tuple of (queue_id, message).
    """
    if not model_benchmarks:
        return "", "No models selected."
    # One generation pass per model when HumanEval / HumanEval+ are selected.
    model_benchmarks = [(m, expand_paired_benchmarks(b)) for m, b in model_benchmarks]
    unknown = sorted({bn for _m, benches in model_benchmarks for bn in benches if not benchmark_exists(bn)})
    if unknown:
        return "", f"Unknown benchmark(s): {', '.join(unknown)}"

    # Refuse to start a second queue while one is live — otherwise two
    # queue threads would race to load different models onto the same GPU.
    if _state.model_queue_is_live():
        with _model_queue_lock:
            current = _model_queue_state.get("models", ["?"])
        return "", f"A model queue is already running ({current[0] if current else '?'}…). Halt it first."

    queue_id = str(uuid.uuid4())
    total_models = len(model_benchmarks)
    total_benches = sum(len(b) for _, b in model_benchmarks)

    # Reset the shared state to a fully fresh payload BEFORE the thread starts,
    # so /api/model-queue/active never reports the previous queue's leftovers
    # (failure message, stale run stats, old benchmark map) even for one poll.
    with _model_queue_lock:
        _model_queue_state.clear()
        _model_queue_state.update(_fresh_model_queue_state(queue_id, model_benchmarks))

    cfg = _QueueConfig(
        queue_id, model_benchmarks, api_url, api_key, temp, max_tokens, sys_prompt,
        quick_test, disable_rep_detection, context_length, stream_timeout, stream_retries,
    )
    # Durable definition + checkpoint before the thread starts: a crash right
    # after this call can still rehydrate the queue at the next startup.
    _supersede_interrupted_queues(queue_id)
    _persist_queue(cfg, model_index=0, benchmark_index=0, status="running")

    thread = threading.Thread(
        target=_run_model_queue_worker,
        args=(cfg,),
        daemon=True,
    )
    thread.start()

    paired = any("HumanEval" in b or "HumanEval+" in b for _m, b in model_benchmarks)
    note = " HumanEval/+ share one generation pass per model." if paired else ""
    return queue_id, (f"Model queue started — {total_models} model(s), "
                      f"{total_benches} benchmark(s).{note}")


def get_model_queue_state() -> dict:
    """Get the current state of the model queue.

    Returns:
        dict with keys: queue_id, models, current_model_index, total_models,
        current_benchmark, status, message, live stats (accuracy, tps, tokens, etc.).
    """
    with _model_queue_lock:
        state = dict(_model_queue_state)
    # Belt-and-braces: never broadcast credentials, even if a future edit
    # re-adds them to the shared dict.
    state.pop("api_key", None)
    state.pop("api_url", None)
    run_id = state.get("run_id")
    if run_id and state.get("status") in ("running", "completed", "failed"):
        with get_db() as db:
            run = db.query(Run).options(joinedload(Run.results)).filter(Run.id == run_id).first()
            if run:
                progress = run.current_index or 0
                try:
                    from backend.benchmarks.base import get_live_progress
                    live = get_live_progress(run.id)
                    if live is not None and live > progress:
                        progress = live
                except Exception:
                    pass
                state["sample_progress"] = progress
                state["total_samples"] = run.total_samples or 0
                results = run.results
                if results:
                    stats = _compute_result_stats(results)
                    state["accuracy"] = f"{stats['accuracy']}%"
                    state["avg_tps"] = stats["avg_tps"]
                    state["avg_ttft"] = stats["avg_ttft"]
                    state["token_stats"] = _build_token_stats_str(stats)
    return state


def halt_model_queue() -> str:
    """Halt the currently running model queue and unload the active model.

    Returns:
        str: Status message ("Halted model queue." or "No active model queue.").
    """
    qid = None
    with _model_queue_lock:
        status = _model_queue_state["status"]
        if status in ("halted", "failed"):
            return "Model queue is already halting — finishing current sample..."
        if status not in ("running", "pending", "paused", "loading"):
            return "No active model queue."
        _model_queue_state["status"] = "halted"
        _model_queue_state["message"] = "Model queue halting — finishing current sample..."
        qid = _model_queue_state["queue_id"]
    if qid:
        with get_db() as db:
            try:
                runs = db.query(Run).filter(
                    Run.batch_id == qid,
                    Run.status.in_(["RUNNING", "PENDING", "PAUSED"]),
                ).all()
                with _halt_events_lock:
                    for r in runs:
                        halt_ev = _halt_events.get(r.id)
                        if halt_ev:
                            halt_ev.set()
                        r.status = "HALTED"
                        r.termination_reason = "halted"
                db.commit()
            except Exception as e:
                logger.error(f"halt_model_queue DB error: {e}")
    return "Model queue halted — cleaning up..."


def skip_current_model() -> str:
    """Skip the currently running model and advance to the next in the queue.

    Returns:
        str: Status message ("Skipped." or "No active model queue.").
    """
    with _model_queue_lock:
        if _model_queue_state["status"] not in ("running", "paused"):
            return "No active model queue."
        _model_queue_state["skip_model"] = True
        _model_queue_state["message"] = "Skipping current model..."
        qid = _model_queue_state.get("queue_id")
    if qid:
        with get_db() as db:
            try:
                run = db.query(Run).filter(
                    Run.batch_id == qid,
                    Run.status.in_(["RUNNING", "PAUSED"]),
                ).first()
                if run:
                    with _halt_events_lock:
                        halt_ev = _halt_events.get(run.id)
                        if halt_ev:
                            halt_ev.set()
                    run.status = "HALTED"
                    run.termination_reason = "halted"
                    db.commit()
            except Exception as e:
                logger.error(f"skip_current_model DB error: {e}")
    return "Skipping current model..."
