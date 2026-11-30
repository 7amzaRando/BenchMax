"""Run/batch/model-queue lifecycle: start, pause, resume, halt, threads."""

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import pandas as pd

from backend.config import AGGREGATE_TASK_IDS
from backend.database import Run, get_db

import backend.ops.state as _state  # noqa: E402
from backend.ops.state import (  # noqa: E402
    _halt_events,
    _batch_lock,
    _halt_events_lock,
    _active_threads,
    _active_threads_lock,
    MAX_CONCURRENT_RUNS,
    _run_slots,
    _resume_queue,
    _resume_queue_lock,
    _resume_drain_lock,
    active_model_queue_id,
    clear_active_batch, set_active_batch,
)

from backend.ops.bench import (
    _build_run_params,
    _clamp_stream_opts,
    _instantiate_benchmark,
    _make_client,
    _run_async,
    benchmark_exists,
)
from backend.ops.stats import (
    _build_batch_summary,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _RunRequest:
    """Internal queue-request payload shared by fresh runs, batches and resumes.

    Carries exactly the fields the resume queue needs; the public functions keep
    their existing positional signatures and turn their args into one object.
    """

    api_url: str
    api_key: str
    temperature: Optional[float]
    max_tokens: Optional[int]
    sys_prompt: str
    quick_test: Optional[bool]
    context_length: Optional[int]
    benchmark_name: Optional[str] = None
    remaining_ids: Optional[list[int]] = None
    marker_batch_id: Optional[str] = None
    previous_status: str = "PENDING"

    def to_entry(self, run_id: int) -> dict:
        """Shape consumed by ``_enqueue_resume``/``_drain_resume_queue``."""
        return {
            "run_id": run_id,
            "api_url": self.api_url,
            "api_key": self.api_key,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "sys_prompt": self.sys_prompt,
            "quick_test": self.quick_test,
            "context_length": self.context_length,
            "remaining_ids": self.remaining_ids,
            "marker_batch_id": self.marker_batch_id,
            "benchmark_name": self.benchmark_name,
            "previous_status": self.previous_status,
        }


def _enqueue_request(request: _RunRequest, run_id: int) -> int:
    """Enqueue one request; returns the count of runs queued ahead of it."""
    return _enqueue_resume(request.to_entry(run_id))


def _create_run_row(db, model_name: str, benchmark_name: str, params: dict,
                    batch_id: Optional[str] = None) -> Run:
    """Create, commit and refresh one PENDING Run row."""
    run = Run(
        model_name=model_name,
        benchmark_name=benchmark_name,
        status="PENDING",
        batch_id=batch_id,
        parameters=json.dumps(params),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def _finalize_run_observability(run_id: int, net_before=None, fatal_exc=None) -> None:
    """Write terminal run metadata (timestamps, reason, peaks, network totals)."""
    try:
        from backend.ops.observability import net_delta, net_snapshot, resource_peaks, utcnow
        with get_db() as db:
            run = db.query(Run).filter(Run.id == run_id).first()
            if not run:
                return
            params = run.get_parameters()
            status = run.status
            if fatal_exc is not None or status == "FAILED":
                reason = "fatal_error" if fatal_exc is not None else "sample_failures"
                run.error_class = (type(fatal_exc).__name__ if fatal_exc is not None
                                   else params.get("_failure_class"))
                run.failed_at_index = params.get("_failed_at_index")
            else:
                reason = {"HALTED": "halted", "PAUSED": "paused",
                          "COMPLETED": "completed"}.get(status, (status or "unknown").lower())
            run.termination_reason = reason
            run.ended_at = utcnow()
            meta = run.get_meta()
            meta.update(resource_peaks(run_id))
            if net_before:
                meta["network"] = net_delta(net_before, net_snapshot())
            run.set_meta(meta)
            db.commit()
    except Exception as exc:  # telemetry must never break a run
        logger.debug("run observability finalization failed: %s", exc, exc_info=True)


def _start_benchmark_thread(
    run_id: int,
    api_url: str,
    api_key: str,
    temp: float,
    max_tokens: int,
    sys_prompt: str,
    benchmark_name: str = "HumanEval",
    quick_test: Optional[bool] = None,
    _remaining_ids: Optional[list[int]] = None,
    context_length: Optional[int] = None,
):
    def _run():
        nonlocal quick_test
        net_before = None
        fatal_holder = [None]
        try:
            with get_db() as db:
                try:
                    run = db.query(Run).filter(Run.id == run_id).first()
                    if not run:
                        logger.error(f"Run {run_id} not found for thread start.")
                        return
                    params = run.get_parameters()
                    model_name = run.model_name
                    # A resumed model-queue run must be scored on its own model;
                    # the queue that originally loaded it no longer exists.
                    model_queue_run = bool(params.get("model_queue"))
                    from backend.ops.observability import net_snapshot, utcnow
                    staged_meta = params.pop("_run_meta", None) or {}
                    if staged_meta:
                        run.set_meta(staged_meta)
                    run.detection_off = bool(params.get("disable_repetition_detection", False))
                    run.queued_at = run.queued_at or run.created_at or utcnow()
                    run.started_at = utcnow()
                    net_before = net_snapshot()
                    # Provider keys are never persisted: they travel in memory
                    # (thread args) so a copied database can't leak cloud keys.
                    # The .pop also strips keys stored by older versions on rewrite.
                    params.pop("api_key", None)
                    if quick_test is None:
                        quick_test = params.get("quick_test", False)
                    if temp is not None:
                        params.setdefault("temperature", temp)
                    elif "temperature" in params:
                        del params["temperature"]
                    params.setdefault("max_completion_tokens", max_tokens)
                    params.setdefault("system_prompt", sys_prompt)
                    if context_length is not None:
                        params.setdefault("context_length", context_length)
                    with _halt_events_lock:
                        halt_ev = _halt_events.get(run_id)
                        if halt_ev is None:
                            halt_ev = threading.Event()
                            _halt_events[run_id] = halt_ev
                        # Clear any stale set-state left by a previous halt/skip so a
                        # resumed run doesn't instantly halt itself on the first check.
                        halt_ev.clear()
                    params["_halt_event"] = halt_ev
                    params_for_db = {k: v for k, v in params.items() if k != "_halt_event"}
                    run.set_parameters(params_for_db)
                    db.commit()

                    client = _make_client(api_url, api_key)
                    client._rep_disabled = params.get("disable_repetition_detection", False)
                    # Let the streaming layer abort an in-flight generation as
                    # soon as halt is requested instead of waiting for the
                    # sample to finish (up to max_tokens at ~20-60 tps).
                    client._halt_event = halt_ev
                    try:
                        from backend.ops.observability import model_meta
                        run.set_meta(model_meta(client, run.model_name,
                                                metadata=_run_async(client.get_models_metadata())))
                    except Exception:
                        logger.debug("model metadata capture failed", exc_info=True)
                    if model_queue_run:
                        loaded = _run_async(client.load_model(model_name))
                        if not isinstance(loaded, dict) or loaded.get("status_code") not in (200, 201):
                            raise RuntimeError(f"Failed to load model {model_name} for resumed queue run")
                        logger.info("Loaded model %s for resumed model-queue run %s", model_name, run_id)
                    bench = _instantiate_benchmark(benchmark_name, db, client, quick_test)
                    from backend.telemetry.run_sampler import start_run_sampler, stop_run_sampler
                    start_run_sampler(run_id)

                    async def _run_and_close():
                        # Close the HTTP pool in the same async scope that used it —
                        # a fresh-loop aclose() can never close a pool bound to a
                        # different loop (Event loop is closed), leaking sockets and
                        # pending generators.
                        try:
                            await bench.run_evaluation(run_id, params)
                        finally:
                            if model_queue_run:
                                try:
                                    await client.unload_model(model_name)
                                except Exception:
                                    logger.warning("Error unloading model %s after resumed queue run", model_name, exc_info=True)
                            try:
                                await client.aclose()
                            except Exception:
                                logger.warning("Error closing HTTP client after run %s", run_id, exc_info=True)

                    try:
                        _run_async(_run_and_close())
                    finally:
                        stop_run_sampler(run_id)
                except BaseException as e:
                    fatal_holder[0] = e
                    logger.error(f"Benchmark thread fatal error: {e}", exc_info=True)
                    # Belt and braces: if instantiation or anything above failed,
                    # make sure no sampler outlives its run.
                    try:
                        from backend.telemetry.run_sampler import stop_run_sampler
                        stop_run_sampler(run_id)
                    except Exception:
                        logger.debug("stop_run_sampler failed on fatal path for run %s", run_id, exc_info=True)
                    try:
                        db.rollback()  # session may be in pending-rollback state after a failed commit
                        run = db.query(Run).filter(Run.id == run_id).first()
                        if run and run.status not in ("COMPLETED", "HALTED", "FAILED"):
                            run.status = "FAILED"
                            db.commit()
                    except Exception as e_inner:
                        logger.warning(f"Failed to mark run as FAILED: {e_inner}")
                    if isinstance(e, (KeyboardInterrupt, SystemExit)):
                        raise  # outer finally still finalizes, then propagates
        finally:
            _finalize_run_observability(run_id, net_before, fatal_holder[0])
            with _active_threads_lock:
                _active_threads.pop(run_id, None)
            with _halt_events_lock:
                _halt_events.pop(run_id, None)
            # Chain + drain must both run no matter what — a failure here can
            # never leave a queued resume stalled.
            try:
                if _remaining_ids:
                    _chain_batch(_remaining_ids, api_url, api_key, temp, max_tokens, sys_prompt, quick_test, context_length)
            except Exception:
                logger.error(f"Batch chaining after run {run_id} failed", exc_info=True)
            try:
                # A benchmark thread just finished — try to start the next queued
                # resume (if any) so resumed runs run one after another.
                _drain_resume_queue()
            except Exception:
                logger.error(f"Resume-queue drain after run {run_id} failed", exc_info=True)

    with _active_threads_lock:
        existing = _active_threads.get(run_id)
        if existing and existing.is_alive():
            logger.warning(f"Run {run_id} already has an active thread — skipping duplicate start.")
            return None
    if not _run_slots.acquire(blocking=False):
        logger.warning(
            "Run %d rejected — %d concurrent runs already active (MAX_CONCURRENT_RUNS).",
            run_id, MAX_CONCURRENT_RUNS,
        )
        return None

    def _run_wrapped():
        try:
            _run()
        finally:
            _run_slots.release()

    try:
        thread = threading.Thread(target=_run_wrapped, daemon=True)
    except Exception:
        _run_slots.release()
        raise
    # Register + start under the resume-drain lock so a concurrent drain can
    # never observe a registered-but-not-yet-started thread (which would let
    # a queued resume slip in alongside it).
    with _resume_drain_lock:
        with _active_threads_lock:
            existing = _active_threads.get(run_id)
            if existing and existing.is_alive():
                _run_slots.release()
                logger.warning(f"Run {run_id} already has an active thread — skipping duplicate start.")
                return None
            _active_threads[run_id] = thread
        try:
            thread.start()
        except Exception:
            with _active_threads_lock:
                _active_threads.pop(run_id, None)
            _run_slots.release()
            raise
    return thread


def _chain_batch(remaining_ids, api_url, api_key, temp, max_tokens, sys_prompt, quick_test, context_length=None):
    """When a batch run completes, finds the next PENDING run via _remaining_ids, resets halt_ev, and triggers it. Guarded by _batch_lock for _state._active_batch_id."""
    if not remaining_ids:
        # Batch fully chained — clear the active-batch marker so the UI
        # doesn't keep showing a stale "Batch N/N" card forever.
        with _batch_lock:
            clear_active_batch()
        return
    with _active_threads_lock:
        live = {rid for rid, t in _active_threads.items() if t.is_alive()}
    remaining_ids = [rid for rid in remaining_ids if rid not in live]
    if not remaining_ids:
        with _batch_lock:
            clear_active_batch()
        logger.warning("Batch chaining skipped — remaining runs already have active threads.")
        return
    next_run_id = remaining_ids[0]
    rest = remaining_ids[1:] if len(remaining_ids) > 1 else None
    with get_db() as db:
        run = db.query(Run).filter(Run.id == next_run_id).first()
        if not run:
            # The run row was deleted (e.g. history bulk-delete) after the batch
            # was queued. Skipping to the next sibling keeps the batch moving;
            # with nothing left, clear the marker so poll() doesn't report a
            # phantom batch forever.
            logger.warning(f"Batch chaining: run {next_run_id} no longer exists — skipping it.")
            if rest:
                _chain_batch(rest, api_url, api_key, temp, max_tokens, sys_prompt, quick_test, context_length)
            else:
                with _batch_lock:
                    clear_active_batch()
            return
        if run.status == "COMPLETED":
            # A sibling can complete while a queued resume waits (e.g. the user
            # started it manually); re-running it would be meaningless.
            logger.info(f"Batch chaining: run {next_run_id} completed while queued — skipping it.")
            if rest:
                _chain_batch(rest, api_url, api_key, temp, max_tokens, sys_prompt, quick_test, context_length)
            else:
                with _batch_lock:
                    clear_active_batch()
            return
        # Prefer each chained run's own stored settings so resumed batches
        # continue with the connection config the run was originally created with.
        stored = run.get_parameters()
        api_url = stored.get("api_url") or api_url
        api_key = stored.get("api_key") or api_key
        temp = stored.get("temperature", temp)
        max_tokens = stored.get("max_completion_tokens", max_tokens)
        sys_prompt = stored.get("system_prompt", sys_prompt)
        bn = run.benchmark_name
        _start_benchmark_thread(
            next_run_id, api_url, api_key, temp, max_tokens, sys_prompt,
            benchmark_name=bn, quick_test=None, _remaining_ids=rest,
            context_length=context_length,
        )


def _enqueue_resume(entry: dict) -> int:
    """Append a resume request to the FIFO queue. Returns the number of
    runs queued ahead of it (0 = it will start as soon as possible).
    De-dupes by run_id — re-resuming an already-queued run is a no-op."""
    with _resume_queue_lock:
        if any(e["run_id"] == entry["run_id"] for e in _resume_queue):
            return -1  # already queued
        ahead = len(_resume_queue)
        _resume_queue.append(entry)
        return ahead


def _any_benchmark_thread_active() -> bool:
    # Any registered thread blocks: it is either running, or registered but
    # not yet started (the register+start pair happens under
    # ``_resume_drain_lock``), or finished but late in its own finally block.
    # Dead entries are popped by the thread itself before its drain call.
    with _active_threads_lock:
        if _active_threads:
            return True
    # A live model queue also blocks: its benchmarks run inline with no
    # registered thread — a fresh run must not race a model load/unload.
    # A halting/paused queue still owns the GPU until its worker resets to idle.
    return _state.model_queue_is_live()


def _drain_resume_queue() -> list[int]:
    """Start queued resumed runs, one at a time, while nothing is running.

    Called from every benchmark thread's finally block (so resumes unblock as
    soon as the previous run finishes) and from ``resume_run`` itself (so a
    resume on an idle server starts immediately). Returns the run_ids it
    actually started (0 or 1 — starting one makes something active).
    """
    started: list[int] = []
    with _resume_drain_lock:
        while True:
            if _any_benchmark_thread_active():
                break
            # Pop the first queued entry whose run is still PENDING (the only
            # status a queued resume is allowed to be in). Anything else
            # (halted/deleted/already-started run) is dropped from the queue.
            entry = None
            with _resume_queue_lock:
                while _resume_queue:
                    candidate = _resume_queue.pop(0)
                    with get_db() as db:
                        run = db.query(Run).filter(Run.id == candidate["run_id"]).first()
                        if run and run.status == "PENDING":
                            entry = candidate
                            break
                        logger.info(
                            "Queued resume for run %s dropped — status is %s.",
                            candidate.get("run_id"), run.status if run else "missing",
                        )
            if entry is None:
                break
            run_id = entry["run_id"]
            with get_db() as db:
                run = db.query(Run).filter(Run.id == run_id).first()
                if run is None:
                    continue
                benchmark_name = run.benchmark_name
                marker_batch_id = entry.get("marker_batch_id")
                run.status = "RUNNING"
                db.commit()
            if marker_batch_id is not None:
                with _batch_lock:
                    set_active_batch(marker_batch_id, time.time())
            try:
                result = _start_benchmark_thread(
                    run_id, entry["api_url"], entry["api_key"], entry["temperature"],
                    entry["max_tokens"], entry["sys_prompt"],
                    benchmark_name=benchmark_name, quick_test=entry["quick_test"],
                    _remaining_ids=entry.get("remaining_ids"),
                    context_length=entry.get("context_length"),
                )
            except Exception as e:
                result = None
                logger.error(f"resume queue: thread start raised for run {run_id}: {e}", exc_info=True)
            if result is None:
                # Couldn't start (slot contention or duplicate thread) — put it
                # back at the front so a later drain can retry, and leave the
                # run PENDING (the queue is the source of truth for intent).
                with get_db() as db:
                    run = db.query(Run).filter(Run.id == run_id).first()
                    if run and run.status == "RUNNING":
                        run.status = "PENDING"
                        run.ended_at = None
                        run.termination_reason = None
                        db.commit()
                if marker_batch_id is not None:
                    with _batch_lock:
                        if _state.batch_is_active(marker_batch_id):
                            clear_active_batch()
                with _resume_queue_lock:
                    _resume_queue.insert(0, entry)
                logger.warning(f"Queued resume for run {run_id} could not start — kept in queue.")
                break
            started.append(run_id)
            break  # one started → something is active now → stop
    return started


def list_queued_resumes() -> list[dict]:
    """Snapshot of the resume queue (FIFO order) with run metadata.

    Read-only: no DB writes, no side effects. Entries whose run row was
    deleted are filtered out (they will be dropped on the next drain).
    """
    with _resume_queue_lock:
        entries = [dict(e) for e in _resume_queue]
    if not entries:
        return []
    with get_db() as db:
        rows = db.query(Run.id, Run.model_name, Run.benchmark_name, Run.batch_id).filter(
            Run.id.in_([e["run_id"] for e in entries])
        ).all()
    meta = {r.id: r for r in rows}
    out = []
    position = 0
    for e in entries:
        r = meta.get(e["run_id"])
        if r is None:
            continue  # run deleted — dropped from the queue, hide it too
        position += 1
        out.append({
            "run_id": e["run_id"],
            "model_name": r.model_name,
            "benchmark_name": r.benchmark_name,
            "batch_id": r.batch_id or "",
            "position": position,
        })
    return out


def cancel_queued_resume(run_id: int) -> str:
    """Cancel a queued run (fresh resume or fresh run) so it never auto-starts.

    The run row goes back to a visible, resumable status — its pre-queue
    status (COMPLETED for an in-place retry, PAUSED/HALTED/FAILED otherwise),
    or PAUSED when the pre-queue status was the hidden PENDING — and
    any never-started PENDING batch siblings are moved to PAUSED as well, so
    the cancelled run is listed in history with a Resume button (nothing runs
    until the user resumes it again). Raises :class:`RunNotFoundError` (404)
    when the run does not exist, :class:`RunStateError` (409) when it is not
    in the queue.
    """
    from backend.ops.errors import RunNotFoundError, RunStateError

    # Take the drain lock so a cancel can't race a start: whatever the drain
    # decides below, this call either removes the entry or the run starts —
    # never both.
    with _resume_drain_lock:
        with _resume_queue_lock:
            entry = next((e for e in _resume_queue if e["run_id"] == run_id), None)
            if entry is not None:
                _resume_queue.remove(entry)
        with get_db() as db:
            run = db.query(Run).filter(Run.id == run_id).first()
            if run is None:
                raise RunNotFoundError(run_id)
            if entry is None:
                if run.status == "RUNNING":
                    raise RunStateError(f"Run {run_id} is not queued — it is currently RUNNING.")
                raise RunStateError(f"Run {run_id} is not queued to resume.")
            # Restore the run row so it is visibly resumable again. The queue's
            # PENDING is "saved but hidden" (excluded from history), so a cancel
            # returns the run to PAUSED unless its pre-queue status was one of
            # the visible states. Batch siblings of a cancelled entry that are
            # still never-started PENDING rows are moved to PAUSED as well —
            # otherwise they would be invisible zombies with no way to
            # resume/delete them from the UI.
            prev = entry.get("previous_status", "PAUSED")
            restore = prev if prev in ("PAUSED", "HALTED", "FAILED", "COMPLETED") else "PAUSED"
            if run.status == "PENDING":
                run.status = restore
                # In-place retry entries carry a full snapshot of the run's
                # pre-queue state (params, counters) — restore it so the run
                # is byte-for-byte the finished run it was before the retry.
                snapshot = entry.get("params_snapshot")
                if snapshot is not None:
                    run.parameters = snapshot
                if entry.get("previous_current_index") is not None:
                    run.current_index = entry["previous_current_index"]
                if entry.get("previous_total_samples") is not None:
                    run.total_samples = entry["previous_total_samples"]
            else:
                logger.info(
                    "cancel_queued_resume: run %s has status %s — leaving it alone.",
                    run_id, run.status,
                )
            remaining = entry.get("remaining_ids") or []
            if remaining:
                for sid in remaining:
                    sib = db.query(Run).filter(Run.id == sid).first()
                    if sib and sib.status == "PENDING":
                        sib.status = "PAUSED"
            db.commit()
    logger.info("Queued resume for run %s cancelled by user.", run_id)
    return f"Run {run_id} removed from the queue — it will not start until you resume it again."


def move_queued_resume(run_id: int, direction: str) -> str:
    """Move a queued run up or down in the FIFO queue.

    ``direction`` is ``"up"`` (towards sooner start) or ``"down"`` (later).
    Raises :class:`RunStateError` (409) when the run is not queued or the
    move would leave the queue — mirrors cancel's error contract.
    """
    from backend.ops.errors import RunStateError

    direction = (direction or "").lower()
    if direction not in ("up", "down"):
        raise RunStateError("direction must be 'up' or 'down'")
    with _resume_drain_lock:
        with _resume_queue_lock:
            idx = next((i for i, e in enumerate(_resume_queue) if e["run_id"] == run_id), -1)
            if idx == -1:
                raise RunStateError(f"Run {run_id} is not queued to start.")
            j = idx - 1 if direction == "up" else idx + 1
            if j < 0 or j >= len(_resume_queue):
                edge = "front" if direction == "up" else "end"
                raise RunStateError(f"Run {run_id} is already at the {edge} of the queue.")
            _resume_queue[idx], _resume_queue[j] = _resume_queue[j], _resume_queue[idx]
    return f"Run {run_id} moved {'up' if direction == 'up' else 'down'} in the queue."


def trigger_run(
    selected_model: str,
    benchmark_name: str,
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
) -> tuple[int | None, str]:
    """Start a single benchmark run.

    Creates a Run row in the database and spawns a daemon thread to execute the
    benchmark evaluation loop. The thread calls ``BaseBenchmark.run_evaluation()``
    which iterates over samples, generates completions, scores them, and writes
    Result rows incrementally.

    Args:
        selected_model: Model name or ID as recognized by the API provider.
        benchmark_name: One of the 29 registered benchmark names (e.g. "HumanEval").
        api_url: Full API base URL including /v1 (e.g. "http://127.0.0.1:1234/v1").
        api_key: API key for providers that require authentication (empty for local).
        temp: Sampling temperature. None omits the parameter (provider default).
        max_tokens: Maximum completion tokens per sample.
        sys_prompt: Optional system prompt prepended to each sample.
        quick_test: If True, use the 5-sample mini dataset instead of the full set.
        disable_rep_detection: If True, disable the anti-loop repetition detection.
        context_length: Optional context window length override.

    Returns:
        Tuple of (run_id, message). run_id is None on failure.
    """
    if not benchmark_exists(benchmark_name):
        return None, f"Unknown benchmark: {benchmark_name}"
    with get_db() as db:
        try:
            params_dict = _build_run_params(api_url, max_tokens, sys_prompt, temp, quick_test, disable_rep_detection, context_length, stream_timeout, stream_retries)
            run = _create_run_row(db, selected_model, benchmark_name, params_dict)
            run_id = run.id

            logger.info(
                "Triggering run %d: model=%s benchmark=%s temp=%s max_tokens=%d quick_test=%s batch=%s",
                run_id, selected_model, benchmark_name,
                f"{temp:.2f}" if temp is not None else "default",
                max_tokens, quick_test,
                "yes" if _state.get_active_batch()[0] else "no",
            )

            # Like resumes, a fresh run never starts while anything is running:
            # it is queued FIFO and auto-starts when the active run finishes.
            request = _RunRequest(
                api_url=api_url, api_key=api_key, temperature=temp,
                max_tokens=max_tokens, sys_prompt=sys_prompt,
                quick_test=quick_test, context_length=context_length,
                benchmark_name=benchmark_name,
            )
            ahead = _enqueue_request(request, run_id)
            started = _drain_resume_queue()
            if run_id in started:
                return run_id, f"Run {run_id} started."
            if ahead and ahead > 0:
                return run_id, f"Run {run_id} queued — {ahead} run(s) ahead of it; runs will start one after another."
            return run_id, f"Run {run_id} queued — it will start automatically when the active run finishes."
        except Exception as e:
            db.rollback()
            logger.error(f"trigger_run failed: {e}", exc_info=True)
            return None, str(e)


def start_batch(
    selected_model: str,
    selected_benchmarks: list[str],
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
) -> tuple[int | None, str, str, pd.DataFrame, str]:
    """Start a batch run — one model across multiple benchmarks sequentially.

    Creates one Run row per benchmark, all sharing a batch_id UUID. The first
    benchmark starts immediately; subsequent benchmarks are chained via
    ``_chain_next_batch_run()`` when each completes. Each Run stores its own
    api_url/api_key so resumes are independent.

    Args:
        selected_model: Model name or ID.
        selected_benchmarks: List of benchmark names to run in sequence.
        api_url: Full API base URL including /v1.
        api_key: API key for cloud providers.
        temp: Sampling temperature.
        max_tokens: Maximum completion tokens per sample.
        sys_prompt: Optional system prompt.
        quick_test: Use 5-sample mini datasets.
        disable_rep_detection: Disable anti-loop detection.
        context_length: Optional context window length override.

    Returns:
        Tuple of (first_run_id, batch_id, message, summary_df, batch_id_display).
    """
    if not selected_benchmarks:
        return None, "", "No benchmarks selected.", pd.DataFrame(), ""
    unknown = [bn for bn in selected_benchmarks if not benchmark_exists(bn)]
    if unknown:
        return None, "", f"Unknown benchmark(s): {', '.join(unknown)}", pd.DataFrame(), ""

    batch_id = str(uuid.uuid4())
    run_ids = []
    with get_db() as db:
        try:
            for bn in selected_benchmarks:
                params_dict = _build_run_params(api_url, max_tokens, sys_prompt, temp, quick_test, disable_rep_detection, context_length, stream_timeout, stream_retries)
                run = _create_run_row(db, selected_model, bn, params_dict, batch_id)
                run_ids.append(run.id)

            summary_df = _build_batch_summary(batch_id)
            first_id = run_ids[0] if run_ids else None

            # A fresh batch never starts while anything is running — the first
            # run is queued FIFO and auto-starts when the active run finishes
            # (the remaining benchmarks chain behind it). The batch marker is
            # only set when the run actually starts (drain), not while it
            # waits in the queue.
            request = _RunRequest(
                api_url=api_url, api_key=api_key, temperature=temp,
                max_tokens=max_tokens, sys_prompt=sys_prompt,
                quick_test=quick_test, context_length=context_length,
                benchmark_name=selected_benchmarks[0],
                remaining_ids=run_ids[1:] if len(run_ids) > 1 else None,
                marker_batch_id=batch_id,
            )
            ahead = _enqueue_request(request, run_ids[0])
            started = _drain_resume_queue()
            if run_ids[0] in started:
                return first_id, batch_id, f"Batch {batch_id[:8]} started — {len(run_ids)} benchmarks.", summary_df, batch_id[:8]
            if ahead and ahead > 0:
                msg = f"Batch {batch_id[:8]} queued — {ahead} run(s) ahead of it; it will start automatically when they finish."
            else:
                msg = f"Batch {batch_id[:8]} queued — it will start automatically when the active run finishes."
            return first_id, batch_id, msg, summary_df, batch_id[:8]
        except Exception as e:
            db.rollback()
            # Nothing was (or will be) started — don't leave a phantom batch marker.
            with _batch_lock:
                if _state.batch_is_active(batch_id):
                    clear_active_batch()
            logger.error(f"start_batch failed: {e}", exc_info=True)
            return None, "", str(e), pd.DataFrame(), ""


def pause_run(run_id: int) -> str:
    """Set a running benchmark to PAUSED status. The benchmark loop checks
    Run.status on every sample iteration and will stop processing until
    resumed. Only RUNNING runs can be paused."""
    with get_db() as db:
        try:
            run = db.query(Run).filter(Run.id == run_id).first()
            if not run:
                return "Run not found."
            if run.status != "RUNNING":
                return f"Cannot pause — status is {run.status}."
            # A run inside a live model queue runs inline in the queue thread.
            # Without a queue-level signal the worker would simply advance to
            # the next model, leaving this run PAUSED but abandoned (and the
            # model unloaded, so a later resume scored against the wrong one).
            in_queue = bool(run.batch_id and run.batch_id == active_model_queue_id())
            if in_queue:
                with _state._pause_events_lock:
                    pause_ev = _state._pause_events.get(run_id)
                    if pause_ev is None:
                        pause_ev = threading.Event()
                        _state._pause_events[run_id] = pause_ev
                    pause_ev.set()
                with _state._model_queue_lock:
                    _state._model_queue_state["status"] = "paused"
                    _state._model_queue_state["message"] = (
                        f"Queue paused on run {run_id} — resume it to continue in place.")
            run.status = "PAUSED"
            run.termination_reason = "paused"
            db.commit()
            msg = f"Run {run_id} paused."
            if in_queue:
                msg += " Model queue paused — it will wait here until resumed."
            return msg
        except Exception as e:
            logger.error(f"pause_run({run_id}) failed: {e}", exc_info=True)
            return str(e)


def resume_run(
    run_id: int,
    api_url: str = "",
    api_key: str = "",
    temp: Optional[float] = None,
    max_tokens: Optional[int] = None,
    sys_prompt: str = "",
    quick_test: Optional[bool] = None,
    disable_rep_detection: Optional[bool] = None,
    context_length: Optional[int] = None,
    stream_timeout: Optional[float] = None,
    stream_retries: Optional[int] = None,
) -> str:
    """Resume a non-completed benchmark run from its saved current_index.

    Works for PAUSED, HALTED, FAILED, and PENDING runs — covering user halts and
    shutdown-interrupted runs (which are marked FAILED on server restart). Uses
    the run's stored parameters (api_url, temperature, max_tokens, quick_test)
    as the source of truth, so a one-click resume works without re-entering
    connection settings. If the run belongs to a regular batch, remaining
    non-terminal sibling runs (same model) are chained afterwards.

    Resumed runs never overlap: if no benchmark thread is active the run starts
    immediately, otherwise it is queued FIFO and started automatically when the
    active run finishes (one after another — never concurrently).
    """
    with get_db() as db:
        try:
            run = db.query(Run).filter(Run.id == run_id).first()
            if not run:
                return "Run not found."
            if run.status == "COMPLETED":
                return f"Cannot resume — run {run_id} is already COMPLETED."
            if run.status == "RUNNING":
                return f"Cannot resume — run {run_id} is currently RUNNING."

            # Paused inside a live model queue: the queue worker is holding the
            # model loaded and waiting for this exact run. Do NOT enqueue a new
            # benchmark thread (it would score against whatever model happens
            # to be resident, and race the queue). Flip the status back and let
            # the queue re-open the run from its saved index on the same model.
            with _state._model_queue_lock:
                _queue_paused = _state._model_queue_state.get("status") == "paused"
                _queue_run = _state._model_queue_state.get("run_id")
            if (_queue_paused and _queue_run == run_id
                    and run.batch_id == active_model_queue_id()):
                with _halt_events_lock:
                    ev = _halt_events.get(run_id)
                    if ev:
                        ev.clear()
                with _state._pause_events_lock:
                    ev = _state._pause_events.get(run_id)
                    if ev:
                        ev.clear()
                run.status = "RUNNING"
                run.ended_at = None
                run.termination_reason = None
                run.error_class = None
                run.failed_at_index = None
                db.commit()
                with _state._model_queue_lock:
                    _state._model_queue_state["status"] = "running"
                    _state._model_queue_state["message"] = ""
                return f"Run {run_id} resumed in model queue."

            stored = run.get_parameters()
            api_url = stored.get("api_url") or api_url
            api_key = stored.get("api_key") or api_key
            temp = stored.get("temperature", temp)
            max_tokens = stored.get("max_completion_tokens", max_tokens)
            sys_prompt = stored.get("system_prompt", sys_prompt)
            if quick_test is None:
                quick_test = stored.get("quick_test", False)
            if disable_rep_detection is None:
                disable_rep_detection = stored.get("disable_repetition_detection", False)
            if stream_timeout is None:
                stream_timeout = stored.get("stream_timeout")
            if stream_retries is None:
                stream_retries = stored.get("stream_retries")
            stream_timeout, stream_retries = _clamp_stream_opts(stream_timeout, stream_retries)

            remaining_ids = None
            marker_batch_id = None
            if run.batch_id:
                siblings = (
                    db.query(Run.id)
                    .filter(
                        Run.batch_id == run.batch_id,
                        Run.id > run_id,
                        Run.model_name == run.model_name,
                        Run.status.in_(["PENDING", "HALTED", "FAILED", "PAUSED"]),
                    )
                    .order_by(Run.id)
                    .all()
                )
                if siblings:
                    with _active_threads_lock:
                        live = {rid for rid, t in _active_threads.items() if t.is_alive()}
                    remaining_ids = [s[0] for s in siblings if s[0] not in live]
                    if len(remaining_ids) != len(siblings):
                        logger.warning(
                            f"Run {run_id} resume: {len(siblings) - len(remaining_ids)} sibling(s) already "
                            "have active threads — those will not be re-chained."
                        )
                    # Batch marker is only set when the resume actually starts
                    # (drain), not while it waits in the queue.
                    if remaining_ids:
                        marker_batch_id = run.batch_id

            # Queue it and drain synchronously: on an idle server this starts
            # the run right away, otherwise it stays queued and starts when
            # the active run's thread finishes.
            original_params = run.get_parameters()
            stored_params = dict(original_params)
            stored_params["disable_repetition_detection"] = disable_rep_detection
            stored_params["stream_timeout"] = stream_timeout
            stored_params["stream_retries"] = stream_retries
            if context_length is not None:
                stored_params["context_length"] = context_length
            run.set_parameters(stored_params)
            previous_status = run.status
            run.status = "PENDING"
            run.ended_at = None
            run.termination_reason = None
            run.error_class = None
            run.failed_at_index = None
            db.commit()
            benchmark_name = run.benchmark_name
            with _halt_events_lock:
                halt_ev = _halt_events.get(run_id)
                if halt_ev is None:
                    halt_ev = threading.Event()
                    _halt_events[run_id] = halt_ev
                # Stale events left set by a previous halt/skip would instantly
                # re-halt the resumed run — clear before it starts.
                halt_ev.clear()

            request = _RunRequest(
                api_url=api_url, api_key=api_key, temperature=temp,
                max_tokens=max_tokens, sys_prompt=sys_prompt,
                quick_test=quick_test, context_length=context_length,
                benchmark_name=benchmark_name,
                remaining_ids=remaining_ids,
                marker_batch_id=marker_batch_id,
                previous_status=previous_status,
            )
            ahead = _enqueue_request(request, run_id)
            if ahead == -1:
                # Undo the mutation: the queued entry keeps the old settings,
                # so the user's new params must not be persisted.
                run.status = previous_status
                run.set_parameters(original_params)
                db.commit()
                logger.info(f"Resume for run {run_id} already queued — leaving it queued.")
                return f"Run {run_id} is already queued to resume — it will start when the active run finishes."
            started = _drain_resume_queue()
            if run_id in started:
                msg = f"Run {run_id} resumed."
                if remaining_ids:
                    msg += f" Continuing batch {run.batch_id[:8]} — {len(remaining_ids)} remaining benchmark(s)."
                return msg
            queued_msg = f"Run {run_id} queued — it will start automatically when the active run finishes."
            if ahead == 0:
                queued_msg = f"Run {run_id} queued behind the active run — it will start automatically."
            elif ahead > 0:
                queued_msg = f"Run {run_id} queued — {ahead} resume(s) ahead of it; runs will start one after another."
            if remaining_ids:
                queued_msg += f" Batch {run.batch_id[:8]} will continue with {len(remaining_ids)} remaining benchmark(s)."
            return queued_msg
        except Exception as e:
            logger.error(f"resume_run failed for run {run_id}: {e}", exc_info=True)
            return str(e)


def halt_run(run_id: int) -> str:
    """Permanently stop a benchmark run. Sets the halt event (so the
    benchmark thread exits its loop) and updates the DB status to HALTED.
    Unlike pause (which freezes in place), halt ends the thread — but the
    run can still be resumed later from its saved index via resume_run()."""
    with get_db() as db:
        try:
            run = db.query(Run).filter(Run.id == run_id).first()
            if not run:
                return "Run not found."
            # Only live states can be halted — flipping a finished run to HALTED
            # would silently drop it from the leaderboard (which reads COMPLETED/
            # FAILED) and corrupt its recorded duration.
            if run.status not in ("PENDING", "RUNNING", "PAUSED"):
                return f"Cannot halt — status is {run.status}."
            # Halting one run of a live model queue must stop the queue too;
            # otherwise the worker advances to the next model and the operator
            # sees "halt did nothing". The queue owns model load/unload.
            if run.batch_id and run.batch_id == active_model_queue_id():
                from backend.ops.modelqueue import halt_model_queue
                result = halt_model_queue()
                return f"Run {run_id} halted. {result}"
            with _halt_events_lock:
                halt_ev = _halt_events.get(run_id)
                if halt_ev:
                    halt_ev.set()
            run.status = "HALTED"
            run.termination_reason = "halted"
            db.commit()
            # Stop the run's telemetry sampler immediately so a halted run
            # records no further rows (the run thread also stops it in its
            # own finally block when it observes the halt).
            try:
                from backend.telemetry.run_sampler import stop_run_sampler
                stop_run_sampler(run_id)
            except Exception:
                logger.debug("stop_run_sampler failed after halt of run %s", run_id, exc_info=True)
            return f"Run {run_id} halted."
        except Exception as e:
            logger.error(f"halt_run({run_id}) failed: {e}", exc_info=True)
            return str(e)


def update_run_notes(run_id: int, notes: str) -> str:
    """Update a run's notes field (service layer).

    Raises :class:`RunNotFoundError` when the run does not exist. Notes are
    capped at 2000 characters — they are free-text UI annotations, not storage.
    """
    from backend.ops.errors import RunNotFoundError

    notes = (notes or "")[:2000]
    with get_db() as db:
        run = db.query(Run).filter(Run.id == run_id).first()
        if not run:
            raise RunNotFoundError(run_id)
        run.notes = notes or ""
        db.commit()
        return run.notes


# Back-compat alias — the literal set now lives once in backend.config.
RETRY_AGGREGATE_TASK_IDS = AGGREGATE_TASK_IDS
_RETRY_CHAIN_MAX = 10  # matches stats.py's chain walk depth


def retry_failed_samples(run_id: int, api_url: str = "", api_key: str = "",
                         only_skipped: bool = False,
                         failure_types: list[str] | None = None) -> dict:
    """Re-score the failed samples of ``run_id`` inside the same run.

    The run is reset to PENDING and its failed Result rows are purged when
    the retry pass actually starts (``BaseBenchmark._open_run``), then
    re-scored in place. No child run is created: history, leaderboard,
    exports and all stats reflect the retried results automatically.

    The stored parameters are kept (never replaced by current UI defaults);
    the request adds one-shot ``retry_task_ids``/``retry_in_place``/
    ``retry_failure_types``/``original_total_samples`` keys (removed at
    finalization so a plain resume later re-runs the full dataset) plus
    cumulative ``retry_count`` and ``last_retry_at``.

    Args:
        failure_types: Optional subset of :data:`backend.ops.failures.FAILURE_TYPES`
            to retry (e.g. ``["repetition"]``). ``None``/empty retries every
            failed sample (the original behaviour).
        only_skipped: Legacy flag — equivalent to ``failure_types=["skipped"]``.
            When both are given, the selections are merged.

    A selection that matches no failed row raises :class:`RunStateError` (409)
    naming the requested types; an unknown type name raises the same error
    before any run mutation.

    Returns ``{"run_id", "parent_run_id" (always None — kept for API
    back-compat), "retried", "message"}``.
    Raises :class:`RunNotFoundError` (404), :class:`RunStateError` (409).
    """
    from backend.database import Result
    from backend.ops.errors import RunNotFoundError, RunStateError
    from backend.config import is_runtime_generated
    from backend.ops.datasets import resolve_api_url
    from backend.ops.failures import classify_failure, normalize_failure_types

    # Validate before touching the run: a typo must never mutate state.
    try:
        requested_types = normalize_failure_types(failure_types, only_skipped)
    except ValueError as exc:
        raise RunStateError(str(exc)) from exc

    with get_db() as db:
        run = db.query(Run).filter(Run.id == run_id).first()
        if not run:
            raise RunNotFoundError(run_id)
        if run.status in ("PENDING", "RUNNING", "PAUSED"):
            raise RunStateError(
                f"Cannot retry run {run_id} — it is still {run.status}. Finish or halt it first."
            )
        if is_runtime_generated(run.benchmark_name):
            raise RunStateError(
                f"{run.benchmark_name} generates its samples at runtime, so failed "
                f"samples cannot be retried. Re-run the benchmark instead."
            )

        failed_rows = db.query(Result.task_id, Result.scoring_details, Result.error_message).filter(
            Result.run_id == run_id, Result.correct.is_(False),
        ).all()
        failed = [
            task_id for (task_id, sd, err) in failed_rows
            if task_id and task_id not in RETRY_AGGREGATE_TASK_IDS
            and (not requested_types or classify_failure(sd, err) in requested_types)
        ]
        # De-duplicate while preserving first-seen order.
        failed = list(dict.fromkeys(failed))
        if not failed:
            if requested_types == ["skipped"]:
                raise RunStateError(
                    f"Run {run_id} has no Docker-unavailable samples to retry. "
                    f"Use --only-skipped only on runs that contain ungraded Docker samples.")
            if requested_types:
                raise RunStateError(
                    f"Run {run_id} has no failed samples of type(s): "
                    f"{', '.join(requested_types)}.")
            raise RunStateError(f"Run {run_id} has no failed samples to retry.")

        # Keep the run's own stored settings — a retry must reproduce the
        # original configuration, not the current UI defaults. The one-shot
        # retry keys are consumed by _open_run / the finalization block.
        params = run.get_parameters()
        params.pop("api_key", None)  # provider keys are never persisted
        params["api_url"] = resolve_api_url(api_url or params.get("api_url", ""))

        # Snapshot for a clean cancel-restore (the queue entry carries it).
        original_params_json = run.parameters
        original_current_index = run.current_index or 0
        original_total = run.total_samples or 0
        original_status = run.status

        params["retry_task_ids"] = failed
        params["retry_in_place"] = True
        if requested_types:
            params["retry_failure_types"] = requested_types
        else:
            # A plain all-failed retry must not inherit a stale filter marker.
            params.pop("retry_failure_types", None)
        params["original_total_samples"] = original_total
        params["original_current_index"] = original_current_index
        params["retry_count"] = int(params.get("retry_count") or 0) + 1
        params["last_retry_at"] = datetime.now(timezone.utc).isoformat()
        # In-place retry: no parent link (legacy child runs keep theirs).
        params.pop("retry_of", None)
        run.retry_of = None  # indexed column mirrors the params snapshot

        # Capture scalars before commit — expire-on-commit detaches them once
        # the session closes.
        benchmark_name = run.benchmark_name
        quick_test = params.get("quick_test", False)
        context_length = params.get("context_length")

        run.status = "PENDING"
        run.current_index = 0
        run.ended_at = None
        run.termination_reason = None
        run.error_class = None
        run.failed_at_index = None
        run.set_parameters(params)
        db.commit()

    logger.info(
        "Retry: run %d in place (%d samples, benchmark=%s%s).",
        run_id, len(failed), benchmark_name,
        f", types={','.join(requested_types)}" if requested_types else "",
    )

    # Like resumes and fresh runs, a retry never starts while anything is
    # running — it is queued FIFO and auto-starts when the active run finishes.
    entry = {
        "run_id": run_id,
        "api_url": params.get("api_url", ""),
        "api_key": api_key,
        "temperature": params.get("temperature"),
        "max_tokens": params.get("max_completion_tokens", 2048),
        "sys_prompt": params.get("system_prompt", ""),
        "quick_test": quick_test,
        "context_length": context_length,
        "remaining_ids": None,
        # The same run is retried in place — no batch semantics to keep.
        "marker_batch_id": None,
        "benchmark_name": benchmark_name,
        "previous_status": original_status,
        # Cancel-restore: put the run back exactly as it was, failed rows
        # included (they are only purged at pass start).
        "params_snapshot": original_params_json,
        "previous_current_index": original_current_index,
        "previous_total_samples": original_total,
    }
    if _enqueue_resume(entry) == -1:
        # Should never happen (the status guard flips to PENDING first), but
        # never leave the run mutated behind an already-full queue.
        with get_db() as db:
            run = db.query(Run).filter(Run.id == run_id).first()
            if run and run.status == "PENDING":
                run.status = original_status
                run.current_index = original_current_index
                run.total_samples = original_total
                run.parameters = original_params_json
                db.commit()
        raise RunStateError(f"Run {run_id} is already queued to retry.")
    started = _drain_resume_queue()
    if run_id not in started:
        return {
            "run_id": run_id,
            "parent_run_id": None,
            "retried": len(failed),
            "message": f"Retry queued — run {run_id} will start automatically when the active run finishes.",
        }
    return {
        "run_id": run_id,
        "parent_run_id": None,
        "retried": len(failed),
        "message": f"Retrying {len(failed)} failed samples in run {run_id}.",
    }
