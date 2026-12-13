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
    expand_paired_benchmarks,
    paired_role_map,
    HUMANEVAL_PAIR,
)
from backend.ops.stats import (
    _build_batch_summary,
)

logger = logging.getLogger(__name__)


def _fire_progress(run_id, status, *, model_name=None, benchmark_name=None,
                   samples_done=None, total_samples=None, batch_id=None,
                   detail=None) -> None:
    """Best-effort progress webhook — a delivery failure must never break a run."""
    try:
        from backend.ops.webhooks import fire_run_progress
        fire_run_progress(
            run_id, status, model_name=model_name or "",
            benchmark_name=benchmark_name or "",
            samples_done=samples_done or 0, total_samples=total_samples or 0,
            batch_id=batch_id or "", detail=detail or {},
        )
    except Exception:
        logger.debug("progress webhook failed for run %s (%s)", run_id, status,
                     exc_info=True)


def _fire_terminal_progress(run_id: int) -> None:
    """Fire the terminal status from the actual row after a benchmark thread ends."""
    try:
        with get_db() as db:
            run = db.query(Run).filter(Run.id == run_id).first()
            if run is None:
                return
            status = (run.status or "").lower()
            if status not in ("completed", "failed", "halted"):
                return
            _fire_progress(
                run_id, status, model_name=run.model_name,
                benchmark_name=run.benchmark_name,
                samples_done=run.current_index or 0,
                total_samples=run.total_samples, batch_id=run.batch_id,
            )
    except Exception:
        logger.debug("terminal progress webhook failed for run %s", run_id, exc_info=True)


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
    # Queue metadata only — deliberately not part of to_entry() (the stored
    # entry dict must stay byte-for-byte compatible with existing consumers).
    kind: str = "fresh"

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
    return _enqueue_resume(request.to_entry(run_id), kind=request.kind)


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


def _paired_runs(db, run, params: dict) -> list[Run]:
    """Other Run rows sharing this run's HumanEval/+ generation-pass token."""
    token = params.get("_he_pair_token")
    if not token or not run.batch_id:
        return []
    out = []
    for other in db.query(Run).filter(Run.batch_id == run.batch_id,
                                      Run.id != run.id).all():
        if (other.get_parameters() or {}).get("_he_pair_token") == token:
            out.append(other)
    return out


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
            if params.get("_docker_unavailable") or params.get("_failure_class") == "DockerUnavailable":
                # A sandbox outage is an environment problem, not a model
                # failure: keep the distinct reason so the UI/history can say
                # so instead of the generic "sample_failures".
                reason = "docker_unavailable"
                run.error_class = "DockerUnavailable"
                run.failed_at_index = params.get("_failed_at_index")
            elif fatal_exc is not None or status == "FAILED":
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
        batch_id_val = None
        try:
            with get_db() as db:
                try:
                    run = db.query(Run).filter(Run.id == run_id).first()
                    if not run:
                        logger.error(f"Run {run_id} not found for thread start.")
                        return
                    params = run.get_parameters()
                    model_name = run.model_name
                    batch_id_val = run.batch_id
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
            _fire_terminal_progress(run_id)
            # Pop + chain + drain are atomic with respect to the model queue's
            # idle check (_queue_wait_for_idle takes this same lock). Without
            # it, the queue could look in the window between this thread's
            # self-pop and the chained thread's registration, decide the
            # server is idle, and load the next model under a running
            # benchmark. The lock is reentrant: _chain_batch and
            # _drain_resume_queue re-enter it on this thread.
            with _resume_drain_lock:
                with _active_threads_lock:
                    _active_threads.pop(run_id, None)
                with _halt_events_lock:
                    _halt_events.pop(run_id, None)
                # Chain + drain must both run no matter what — a failure here can
                # never leave a queued resume stalled.
                try:
                    if _remaining_ids:
                        _chain_batch(_remaining_ids, api_url, api_key, temp, max_tokens, sys_prompt, quick_test, context_length)
                    else:
                        # Last run of a batch (or a single run): clear the marker
                        # here, because _chain_batch(empty) is never called for the
                        # final sibling and poll() would keep showing a finished
                        # batch card until the next batch or a restart.
                        with _batch_lock:
                            if batch_id_val and _state.batch_is_active(batch_id_val):
                                clear_active_batch()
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
    _fire_progress(
        run_id, "running", benchmark_name=benchmark_name,
        samples_done=0, total_samples=None, batch_id=None,
        detail={"source": "thread_start"},
    )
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
        # A HumanEval/+ companion only has generations to replay when its
        # primary actually completed. If the primary was halted or failed,
        # skip the companion instead of silently re-prompting the model.
        pair_primary_id = (run.get_parameters() or {}).get("_he_pair_primary_id")
        if pair_primary_id:
            primary = db.query(Run).filter(Run.id == pair_primary_id).first()
            if primary is None or primary.status != "COMPLETED":
                status = (primary.status if primary and primary.status in
                          ("HALTED", "FAILED", "PAUSED") else "HALTED")
                logger.info(
                    "Paired companion run %s skipped — primary run %s ended as %s.",
                    next_run_id, pair_primary_id,
                    primary.status if primary else "missing",
                )
                run.status = status
                run.termination_reason = "paired_primary_not_completed"
                db.commit()
                if rest:
                    _chain_batch(rest, api_url, api_key, temp, max_tokens,
                                 sys_prompt, quick_test, context_length)
                else:
                    with _batch_lock:
                        clear_active_batch()
                return

        # Docker-aware chaining: when the sandbox is down, a Docker-only
        # benchmark would just abort again at preflight. Mark it FAILED with
        # the same reason and move on; non-Docker benchmarks still run, and
        # partial-Docker ones start normally (they grade their non-Docker
        # slice). The probe is short-TTL cached, so a whole batch costs at
        # most one docker info.
        from backend.config import benchmark_requires_docker
        if benchmark_requires_docker(run.benchmark_name):
            from backend.sandbox.docker_executor import is_sandbox_usable_cached, wait_for_docker
            if not is_sandbox_usable_cached():
                # A daemon restart may still be in progress: wait out the
                # bounded schedule. The shared cool-down (armed when a full
                # schedule is exhausted) keeps a batch from paying it once per
                # Docker-only sibling.
                def _batch_stopped() -> bool:
                    if _state.get_active_batch()[0] != run.batch_id:
                        return True
                    with _halt_events_lock:
                        ev = _halt_events.get(next_run_id)
                        return bool(ev and ev.is_set())

                wait_for_docker(stop_check=_batch_stopped)
            if not is_sandbox_usable_cached():
                logger.warning(
                    "Batch chaining: Docker unavailable — skipping %s (run %s).",
                    run.benchmark_name, next_run_id)
                run.status = "FAILED"
                run.termination_reason = "docker_unavailable"
                run.error_class = "DockerUnavailable"
                run.ended_at = datetime.now(timezone.utc)
                skipped_params = run.get_parameters()
                skipped_params["_docker_unavailable"] = True
                skipped_params["_failure_class"] = "DockerUnavailable"
                run.set_parameters(skipped_params)
                db.commit()
                if rest:
                    _chain_batch(rest, api_url, api_key, temp, max_tokens,
                                 sys_prompt, quick_test, context_length)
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


def _enqueue_resume(entry: dict, kind: str = "") -> int:
    """Persist a queue entry, then mirror it into the in-process FIFO.

    Returns the number of runs queued ahead of it (0 = it will start as soon
    as possible), or ``-1`` when that run_id is already queued. The DB's
    UNIQUE(run_id) is the final arbiter: only a successful DB insert is
    mirrored, so a stale in-memory copy can never resurrect a duplicate.
    """
    from backend.ops import queue_store

    run_id = entry["run_id"]
    with _resume_queue_lock:
        ahead = queue_store.enqueue(entry, kind=kind)
        if ahead == -1:
            return -1
        # Drop any stale mirror copy (e.g. left by a previous process) so the
        # in-memory order matches the newly persisted tail exactly.
        _resume_queue[:] = [e for e in _resume_queue if e["run_id"] != run_id]
        _resume_queue.append(entry)
    _fire_progress(
        run_id, "queued", benchmark_name=entry.get("benchmark_name"),
        samples_done=0, total_samples=None,
        batch_id=entry.get("marker_batch_id"), detail={"position": ahead},
    )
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


def _is_local_api_url(url: str) -> bool:
    """True for loopback provider URLs (no API key needed)."""
    try:
        from urllib.parse import urlparse
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return host in ("localhost", "127.0.0.1", "::1", "0.0.0.0")


def _drain_resume_queue() -> list[int]:
    """Start queued resumed runs, one at a time, while nothing is running.

    Called from every benchmark thread's finally block (so resumes unblock as
    soon as the previous run finishes) and from ``resume_run`` itself (so a
    resume on an idle server starts immediately). Returns the run_ids it
    actually started (0 or 1 — starting one makes something active).
    """
    from backend.ops import queue_store

    started: list[int] = []
    with _resume_drain_lock:
        while True:
            if _any_benchmark_thread_active():
                break
            # Pop the first queued entry whose run is still PENDING (the only
            # status a queued resume is allowed to be in). Anything else
            # (halted/deleted/already-started run) is dropped from BOTH views
            # at the moment of the pop — the DB is the source of truth.
            entry = None
            kind = ""
            with _resume_queue_lock:
                while _resume_queue:
                    candidate = _resume_queue.pop(0)
                    kind = queue_store.get_kind(candidate["run_id"])
                    queue_store.remove(candidate["run_id"])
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
            # A restored entry lost its api_key (never persisted). Auto-starting
            # a non-local provider without one would 401 every sample and fail
            # the run unattended; park it so the user can supply the key. An
            # empty URL means the local default, so it is left alone.
            url = entry.get("api_url") or ""
            if (entry.get("_restored") and url and not entry.get("api_key")
                    and not _is_local_api_url(url)):
                with get_db() as db:
                    run = db.query(Run).filter(Run.id == run_id).first()
                    if run and run.status == "PENDING":
                        run.status = "PAUSED"
                        db.commit()
                logger.warning(
                    "Queued run %s restored without an API key for %s — leaving it PAUSED.",
                    run_id, entry.get("api_url"))
                continue
            with get_db() as db:
                run = db.query(Run).filter(Run.id == run_id).first()
                if run is None:
                    continue
                benchmark_name = run.benchmark_name
                marker_batch_id = entry.get("marker_batch_id")
                # Compare-and-set: a halt/pause that lands between the PENDING
                # check above and this write must win, never be overwritten by
                # RUNNING (the old unconditional assignment lost the halt).
                updated = db.query(Run).filter(
                    Run.id == run_id, Run.status == "PENDING",
                ).update({"status": "RUNNING"}, synchronize_session=False)
                db.commit()
                if updated == 0:
                    logger.info(
                        "Queued run %s left PENDING before start — dropping it.", run_id)
                    continue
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
                # back at the front of BOTH views so a later drain can retry,
                # and leave the run PENDING (the queue holds the intent).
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
                queue_store.insert_front(entry, kind=kind)
                logger.warning(f"Queued resume for run {run_id} could not start — kept in queue.")
                break
            started.append(run_id)
            break  # one started → something is active now → stop
    return started


def list_queued_resumes() -> list[dict]:
    """Snapshot of the resume queue (FIFO order) with run metadata.

    Read-only: no DB writes, no side effects. Entries whose run row was
    deleted are filtered out (they will be dropped on the next drain).
    The persisted queue is authoritative; the in-memory mirror is not read.
    """
    from backend.ops import queue_store

    entries = queue_store.peek_all()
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


def drop_queued_entry(run_id: int, *, pause_siblings: bool = True) -> None:
    """Remove a run's queued intent (mirror + DB) without restoring its status.

    Used when a control action (halt) or a delete takes a run out of PENDING:
    the queue entry must go too. The entry may own the rest of a batch
    (``remaining_ids``); those never-started siblings are parked as PAUSED,
    otherwise they stay PENDING forever with no thread to chain them.

    Never holds a DB session across the drain lock (lock order:
    drain lock -> queue locks -> DB).
    """
    from backend.ops import queue_store

    with _resume_drain_lock:
        with _resume_queue_lock:
            entry = next((e for e in _resume_queue if e["run_id"] == run_id), None)
            if entry is not None:
                _resume_queue.remove(entry)
            db_entry = queue_store.remove(run_id)
            if entry is None:
                entry = db_entry
        if not pause_siblings or entry is None:
            return
        remaining = entry.get("remaining_ids") or []
        if not remaining:
            return
        with get_db() as db:
            for sid in remaining:
                sib = db.query(Run).filter(Run.id == sid).first()
                if sib and sib.status == "PENDING":
                    sib.status = "PAUSED"
            db.commit()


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
    from backend.ops import queue_store
    from backend.ops.errors import RunNotFoundError, RunStateError

    # Take the drain lock so a cancel can't race a start: whatever the drain
    # decides below, this call either removes the entry or the run starts —
    # never both. Both the persisted row and the mirror must be removed.
    with _resume_drain_lock:
        with _resume_queue_lock:
            entry = next((e for e in _resume_queue if e["run_id"] == run_id), None)
            if entry is not None:
                _resume_queue.remove(entry)
            db_entry = queue_store.remove(run_id)
            if entry is None:
                entry = db_entry  # mirror may be cold (fresh process)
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
    from backend.ops import queue_store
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
            queue_store.move(run_id, direction)  # DB is authoritative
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

    # HumanEval and HumanEval+ share their questions: start both as one linked
    # chain so the second scores the same generations instead of re-prompting
    # the model. The user's choice is always the primary (first) run.
    expanded = expand_paired_benchmarks([benchmark_name])
    pair_token = str(uuid.uuid4()) if len(expanded) == 2 else None
    roles = paired_role_map(expanded) if pair_token else {}
    with get_db() as db:
        try:
            run_ids: list[int] = []
            primary_id: int | None = None
            for bn in expanded:
                params_dict = _build_run_params(api_url, max_tokens, sys_prompt, temp, quick_test, disable_rep_detection, context_length, stream_timeout, stream_retries)
                if pair_token:
                    params_dict["_he_pair_token"] = pair_token
                    params_dict["_he_pair_role"] = roles[bn]
                    if roles[bn] == "secondary":
                        params_dict["_he_pair_primary_id"] = primary_id
                run = _create_run_row(db, selected_model, bn, params_dict,
                                      batch_id=pair_token)
                if primary_id is None:
                    primary_id = run.id
                run_ids.append(run.id)
            run_id = primary_id

            logger.info(
                "Triggering run %d: model=%s benchmark=%s temp=%s max_tokens=%d quick_test=%s batch=%s",
                run_id, selected_model, "+".join(expanded),
                f"{temp:.2f}" if temp is not None else "default",
                max_tokens, quick_test,
                "yes" if pair_token or _state.get_active_batch()[0] else "no",
            )

            # Like resumes, a fresh run never starts while anything is running:
            # it is queued FIFO and auto-starts when the active run finishes.
            # A paired companion is chained directly behind its primary.
            request = _RunRequest(
                api_url=api_url, api_key=api_key, temperature=temp,
                max_tokens=max_tokens, sys_prompt=sys_prompt,
                quick_test=quick_test, context_length=context_length,
                benchmark_name=expanded[0],
                remaining_ids=run_ids[1:] if len(run_ids) > 1 else None,
                marker_batch_id=pair_token,
                kind="batch" if pair_token else "fresh",
            )
            ahead = _enqueue_request(request, run_id)
            started = _drain_resume_queue()
            pair_note = ""
            if pair_token:
                pair_note = (f" Companion run {run_ids[1]} ({expanded[1]}) scores the "
                             "same generations with its own tests — no second model pass.")
            if run_id in started:
                return run_id, f"Run {run_id} started.{pair_note}"
            if ahead and ahead > 0:
                return run_id, (f"Run {run_id} queued — {ahead} run(s) ahead of it; "
                                f"runs will start one after another.{pair_note}")
            return run_id, (f"Run {run_id} queued — it will start automatically when "
                            f"the active run finishes.{pair_note}")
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
    # Selecting HumanEval and HumanEval+ together means one generation pass,
    # not two — deduplicate into a single linked pair (same as a single start).
    selected_benchmarks = expand_paired_benchmarks(selected_benchmarks)
    unknown = [bn for bn in selected_benchmarks if not benchmark_exists(bn)]
    if unknown:
        return None, "", f"Unknown benchmark(s): {', '.join(unknown)}", pd.DataFrame(), ""

    batch_id = str(uuid.uuid4())
    roles = paired_role_map(selected_benchmarks)
    primary_ids: dict[str, int] = {}
    run_ids = []
    with get_db() as db:
        try:
            for bn in selected_benchmarks:
                params_dict = _build_run_params(api_url, max_tokens, sys_prompt, temp, quick_test, disable_rep_detection, context_length, stream_timeout, stream_retries)
                if roles and bn in roles:
                    params_dict["_he_pair_token"] = batch_id
                    params_dict["_he_pair_role"] = roles[bn]
                    if roles[bn] == "secondary":
                        params_dict["_he_pair_primary_id"] = primary_ids.get(HUMANEVAL_PAIR[bn])
                run = _create_run_row(db, selected_model, bn, params_dict, batch_id)
                primary_ids.setdefault(bn, run.id)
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
                kind="batch",
            )
            ahead = _enqueue_request(request, run_ids[0])
            started = _drain_resume_queue()
            pair_note = (" HumanEval/+ share one generation pass." if roles else "")
            if run_ids[0] in started:
                return (first_id, batch_id,
                        f"Batch {batch_id[:8]} started — {len(run_ids)} benchmarks.{pair_note}",
                        summary_df, batch_id[:8])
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
            _fire_progress(
                run_id, "paused", model_name=run.model_name,
                benchmark_name=run.benchmark_name, samples_done=run.current_index,
                total_samples=run.total_samples, batch_id=run.batch_id,
            )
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
                _fire_progress(
                    run_id, "resumed", model_name=run.model_name,
                    benchmark_name=run.benchmark_name, samples_done=run.current_index,
                    total_samples=run.total_samples, batch_id=run.batch_id,
                )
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
            resume_meta = dict(
                model_name=run.model_name, benchmark_name=benchmark_name,
                samples_done=run.current_index, total_samples=run.total_samples,
                batch_id=run.batch_id,
            )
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
                kind="resume",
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
                _fire_progress(run_id, "resumed", **resume_meta)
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
    # A queued run may own the rest of its batch (remaining_ids): drop that
    # intent and park the siblings before halting, otherwise they stay
    # PENDING forever with no thread to chain them. No DB session is held here
    # (drain lock order).
    with _resume_queue_lock:
        is_queued = any(e["run_id"] == run_id for e in _resume_queue)
    if is_queued:
        drop_queued_entry(run_id)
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
                meta = dict(model_name=run.model_name, benchmark_name=run.benchmark_name,
                            samples_done=run.current_index, total_samples=run.total_samples,
                            batch_id=run.batch_id)
                result = halt_model_queue()
                _fire_progress(run_id, "halted", **meta)
                return f"Run {run_id} halted. {result}"
            with _halt_events_lock:
                halt_ev = _halt_events.get(run_id)
                if halt_ev:
                    halt_ev.set()
            run.status = "HALTED"
            run.termination_reason = "halted"
            # A paired HumanEval/+ run must not leave its companion generating
            # (or waiting to replay) after the operator halted the pair.
            for other in _paired_runs(db, run, run.get_parameters() or {}):
                if other.status in ("PENDING", "RUNNING", "PAUSED"):
                    other.status = "HALTED"
                    other.termination_reason = "paired_run_halted"
                    with _halt_events_lock:
                        peer_ev = _halt_events.get(other.id)
                        if peer_ev:
                            peer_ev.set()
                    try:
                        from backend.telemetry.run_sampler import stop_run_sampler
                        stop_run_sampler(other.id)
                    except Exception:
                        logger.debug("stop_run_sampler failed for paired run %s",
                                     other.id, exc_info=True)
            db.commit()
            _fire_progress(
                run_id, "halted", model_name=run.model_name,
                benchmark_name=run.benchmark_name, samples_done=run.current_index,
                total_samples=run.total_samples, batch_id=run.batch_id,
            )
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
                         failure_types: list[str] | None = None,
                         max_completion_tokens: int | None = None) -> dict:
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
        max_completion_tokens: Optional one-shot generation budget for this
            pass (e.g. retry truncated no-answer samples with more room). The
            pre-retry value is restored at finalization.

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

        # One-shot generation budget for this pass. Keep the pre-retry value so
        # a later plain resume goes back to the run's original configuration.
        if max_completion_tokens is not None:
            try:
                budget = int(max_completion_tokens)
            except (TypeError, ValueError):
                raise RunStateError("max_completion_tokens must be a positive integer")
            if budget < 1:
                raise RunStateError("max_completion_tokens must be a positive integer")
            if "retry_original_max_completion_tokens" not in params:
                params["retry_original_max_completion_tokens"] = params.get("max_completion_tokens")
            params["max_completion_tokens"] = budget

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
    if _enqueue_resume(entry, kind="retry") == -1:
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
