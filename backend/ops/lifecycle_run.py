"""Run control and the benchmark thread: start, pause, resume, halt.

Split out of ``backend.ops.lifecycle``; that module re-exports every name here.
"""

import logging
import threading
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from typing import Optional

from backend.database import Run, get_db

import backend.ops.state as _state
from backend.ops.state import (
    _halt_events,
    _halt_events_lock,
    _batch_lock,
    _active_threads,
    _active_threads_lock,
    _run_slots,
    MAX_CONCURRENT_RUNS,
    _resume_queue,
    _resume_queue_lock,
    _resume_drain_lock,
    active_model_queue_id,
    clear_active_batch,
)
from backend.ops.bench import (
    clamp_stream_opts,
    _run_async,
    expand_paired_benchmarks,
    paired_role_map,
)
from backend.ops.lifecycle_batch import _chain_batch
from backend.ops.lifecycle_common import (
    _RunRequest,
    _paired_runs,
    _finalize_run_observability,
    _fire_progress,
    _fire_stage,
    _fire_terminal_progress,
    facade,
)
from backend.ops.lifecycle_queue import _drain_resume_queue, drop_queued_entry
from backend.ops.run_options import RunOptions, resolve_run_options

logger = logging.getLogger(__name__)


def _start_benchmark_thread(
    run_id: int,
    options: RunOptions,
    benchmark_name: str = "HumanEval",
    _remaining_ids: Optional[list[int]] = None,
):
    def _run():
        api_url = options.api_url
        api_key = options.api_key
        temp = options.temperature
        max_tokens = options.max_tokens
        sys_prompt = options.system_prompt
        quick_test = options.quick_test
        context_length = options.context_length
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
                    from backend.observability import net_snapshot, utcnow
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

                    client = facade("_make_client")(api_url, api_key)
                    client._rep_disabled = params.get("disable_repetition_detection", False)
                    # Let the streaming layer abort an in-flight generation as
                    # soon as halt is requested instead of waiting for the
                    # sample to finish (up to max_tokens at ~20-60 tps).
                    client._halt_event = halt_ev
                    try:
                        from backend.observability import model_meta
                        run.set_meta(model_meta(client, run.model_name,
                                                metadata=_run_async(client.get_models_metadata())))
                    except Exception:
                        logger.debug("model metadata capture failed", exc_info=True)
                    if model_queue_run:
                        loaded = _run_async(client.load_model(model_name))
                        if not isinstance(loaded, dict) or loaded.get("status_code") not in (200, 201):
                            raise RuntimeError(f"Failed to load model {model_name} for resumed queue run")
                        logger.info("Loaded model %s for resumed model-queue run %s", model_name, run_id)
                    bench = facade("_instantiate_benchmark")(benchmark_name, db, client, quick_test)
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
                            run.ended_at = run.ended_at or datetime.now(timezone.utc)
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
                        _chain_batch(_remaining_ids, options)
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


def trigger_run(
    selected_model: str,
    benchmark_name: str,
    options: Optional[RunOptions] = None,
    **legacy_options,
) -> tuple[int | None, str]:
    """Start a single benchmark run.

    Creates a Run row in the database and spawns a daemon thread to execute the
    benchmark evaluation loop. The thread calls ``BaseBenchmark.run_evaluation()``
    which iterates over samples, generates completions, scores them, and writes
    Result rows incrementally.

    Args:
        selected_model: Model name or ID as recognized by the API provider.
        benchmark_name: One of the registered benchmark names (e.g. "HumanEval").
        options: RunOptions bundle (provider URL/key, sampling, context and
            stream knobs). None keeps the historical defaults.
        legacy_options: Pre-RunOptions keyword spellings (api_url, temp,
            max_tokens, ...) still used by in-tree callers such as the scheduler.

    Returns:
        Tuple of (run_id, message). run_id is None on failure.
    """
    benchmark_exists = facade("benchmark_exists")
    get_db = facade("get_db")
    _build_run_params = facade("_build_run_params")
    _create_run_row = facade("_create_run_row")
    _enqueue_request = facade("_enqueue_request")
    _drain_resume_queue = facade("_drain_resume_queue")

    options = resolve_run_options(options, legacy_options, temperature_default=0.0)
    temp = options.temperature
    max_tokens = options.max_tokens
    quick_test = options.quick_test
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
                params_dict = _build_run_params(options)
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
                options=options,
                benchmark_name=expanded[0],
                remaining_ids=run_ids[1:] if len(run_ids) > 1 else None,
                marker_batch_id=pair_token,
                kind="batch" if pair_token else "fresh",
            )
            try:
                ahead = _enqueue_request(request, run_id)
            except Exception:
                # The PENDING rows are already committed; without a queue entry
                # they would be invisible zombies only a startup sweep parks.
                db.query(Run).filter(
                    Run.id.in_(run_ids), Run.status == "PENDING",
                ).update({"status": "PAUSED"}, synchronize_session=False)
                db.commit()
                raise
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


def pause_run(run_id: int) -> str:
    """Set a running benchmark to PAUSED status. The benchmark loop checks
    Run.status on every sample iteration and will stop processing until
    resumed. Only RUNNING runs can be paused.

    Raises :class:`RunNotFoundError` (404) when the run does not exist and
    :class:`RunStateError` (409) when it is not RUNNING.
    """
    from backend.ops.errors import RunControlError, RunNotFoundError, RunStateError

    get_db = facade("get_db")
    with get_db() as db:
        try:
            run = db.query(Run).filter(Run.id == run_id).first()
            if not run:
                raise RunNotFoundError(run_id)
            if run.status != "RUNNING":
                raise RunStateError(f"Cannot pause — status is {run.status}.")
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
        except (RunNotFoundError, RunStateError, RunControlError):
            raise
        except Exception as e:
            logger.error(f"pause_run({run_id}) failed: {e}", exc_info=True)
            raise RunControlError(str(e)) from e


def resume_run(
    run_id: int,
    options: Optional[RunOptions] = None,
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

    Raises :class:`RunNotFoundError` (404) when the run does not exist and
    :class:`RunStateError` (409) when it is COMPLETED or already RUNNING.
    """
    from backend.ops.errors import RunControlError, RunNotFoundError, RunStateError

    get_db = facade("get_db")
    halt_events = facade("_halt_events")
    _enqueue_request = facade("_enqueue_request")
    _drain_resume_queue = facade("_drain_resume_queue")

    # Resume treats "not sent" as "keep the run's stored value": the three
    # fields whose defaults differ from a fresh start stay None.
    options = options or RunOptions(
        max_tokens=None, quick_test=None, disable_repetition_detection=None)

    with get_db() as db:
        try:
            run = db.query(Run).filter(Run.id == run_id).first()
            if not run:
                raise RunNotFoundError(run_id)
            if run.status == "COMPLETED":
                raise RunStateError(f"Cannot resume — run {run_id} is already COMPLETED.")
            if run.status == "RUNNING":
                raise RunStateError(f"Cannot resume — run {run_id} is currently RUNNING.")

            # Resolve explicit option updates against the run's stored settings
            # (omitted fields keep the stored value) and apply them now, before
            # any resume path: the model-queue-paused branch below re-opens the
            # run from its stored parameters and must see the same updates.
            original_params = run.get_parameters()
            original_notes = run.notes
            stored = original_params
            api_url = stored.get("api_url") or options.api_url
            api_key = stored.get("api_key") or options.api_key
            temp = stored.get("temperature", options.temperature)
            max_tokens = stored.get("max_completion_tokens", options.max_tokens)
            sys_prompt = stored.get("system_prompt", options.system_prompt)
            quick_test = options.quick_test
            if quick_test is None:
                quick_test = stored.get("quick_test", False)
            disable_rep_detection = options.disable_repetition_detection
            if disable_rep_detection is None:
                disable_rep_detection = stored.get("disable_repetition_detection", False)
            stream_timeout = options.stream_timeout
            if stream_timeout is None:
                stream_timeout = stored.get("stream_timeout")
            stream_retries = options.stream_retries
            if stream_retries is None:
                stream_retries = stored.get("stream_retries")
            stream_timeout, stream_retries = clamp_stream_opts(stream_timeout, stream_retries)
            # Only an explicit value changes the run's setting: a bare resume
            # from History must keep a previously enabled auto-pause.
            pause_on_no_answer = options.pause_on_no_answer
            if pause_on_no_answer is None:
                pause_on_no_answer = bool(stored.get("pause_on_no_answer"))
            stored_params = dict(stored)
            stored_params["disable_repetition_detection"] = disable_rep_detection
            stored_params["stream_timeout"] = stream_timeout
            stored_params["stream_retries"] = stream_retries
            stored_params["pause_on_no_answer"] = bool(pause_on_no_answer)
            if options.context_length is not None:
                stored_params["context_length"] = options.context_length
            # Notes are set at launch; a resume only overwrites them when the
            # caller explicitly sends a non-empty value (the API default is "").
            resume_notes = (options.notes or "").strip()[:2000]
            if resume_notes:
                stored_params["notes"] = resume_notes
                run.notes = resume_notes
            run.set_parameters(stored_params)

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
                    ev = halt_events.get(run_id)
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
            previous_status = run.status
            previous_terminal = (run.ended_at, run.termination_reason,
                                 run.error_class, run.failed_at_index)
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
                halt_ev = halt_events.get(run_id)
                if halt_ev is None:
                    halt_ev = threading.Event()
                    halt_events[run_id] = halt_ev
                # Stale events left set by a previous halt/skip would instantly
                # re-halt the resumed run — clear before it starts.
                halt_ev.clear()

            request = _RunRequest(
                options=replace(
                    options,
                    api_url=api_url, api_key=api_key, temperature=temp,
                    max_tokens=max_tokens, system_prompt=sys_prompt,
                    quick_test=quick_test,
                ),
                benchmark_name=benchmark_name,
                remaining_ids=remaining_ids,
                marker_batch_id=marker_batch_id,
                previous_status=previous_status,
                kind="resume",
            )
            try:
                ahead = _enqueue_request(request, run_id)
            except Exception:
                # Same restore as the -1 branch: the PENDING commit stands even
                # though no queue entry exists, so undo it here instead of
                # leaving a hidden zombie for the startup sweep.
                run.status = previous_status
                run.set_parameters(original_params)
                run.notes = original_notes
                (run.ended_at, run.termination_reason,
                 run.error_class, run.failed_at_index) = previous_terminal
                db.commit()
                raise
            if ahead == -1:
                # Undo the mutation: the queued entry keeps the old settings,
                # so the user's new params must not be persisted.
                run.status = previous_status
                run.set_parameters(original_params)
                run.notes = original_notes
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
        except (RunNotFoundError, RunStateError, RunControlError):
            raise
        except Exception as e:
            logger.error(f"resume_run failed for run {run_id}: {e}", exc_info=True)
            raise RunControlError(str(e)) from e


def halt_run(run_id: int) -> str:
    """Permanently stop a benchmark run. Sets the halt event (so the
    benchmark thread exits its loop) and updates the DB status to HALTED.
    Unlike pause (which freezes in place), halt ends the thread — but the
    run can still be resumed later from its saved index via resume_run().

    Raises :class:`RunNotFoundError` (404) when the run does not exist and
    :class:`RunStateError` (409) when its status is not PENDING/RUNNING/PAUSED.
    """
    from backend.ops.errors import RunControlError, RunNotFoundError, RunStateError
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
                raise RunNotFoundError(run_id)
            # Only live states can be halted — flipping a finished run to HALTED
            # would silently drop it from the leaderboard (which reads COMPLETED/
            # FAILED) and corrupt its recorded duration.
            if run.status not in ("PENDING", "RUNNING", "PAUSED"):
                raise RunStateError(f"Cannot halt — status is {run.status}.")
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
                _fire_stage(run_id, "halted", model_name=run.model_name,
                            benchmark_name=run.benchmark_name, batch_id=run.batch_id)
                return f"Run {run_id} halted. {result}"
            with _halt_events_lock:
                halt_ev = _halt_events.get(run_id)
                if halt_ev:
                    halt_ev.set()
            now = datetime.now(timezone.utc)
            run.status = "HALTED"
            run.termination_reason = "halted"
            run.ended_at = run.ended_at or now
            # A paired HumanEval/+ run must not leave its companion generating
            # (or waiting to replay) after the operator halted the pair.
            for other in _paired_runs(db, run, run.get_parameters() or {}):
                if other.status in ("PENDING", "RUNNING", "PAUSED"):
                    other.status = "HALTED"
                    other.termination_reason = "paired_run_halted"
                    other.ended_at = other.ended_at or now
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
            _fire_stage(run_id, "halted", model_name=run.model_name,
                        benchmark_name=run.benchmark_name, batch_id=run.batch_id)
            # Stop the run's telemetry sampler immediately so a halted run
            # records no further rows (the run thread also stops it in its
            # own finally block when it observes the halt).
            try:
                from backend.telemetry.run_sampler import stop_run_sampler
                stop_run_sampler(run_id)
            except Exception:
                logger.debug("stop_run_sampler failed after halt of run %s", run_id, exc_info=True)
            return f"Run {run_id} halted."
        except (RunNotFoundError, RunStateError, RunControlError):
            raise
        except Exception as e:
            logger.error(f"halt_run({run_id}) failed: {e}", exc_info=True)
            raise RunControlError(str(e)) from e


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
        # Launch-time notes also live in parameters (staged by
        # _build_run_params); keep the two copies from diverging so a resume
        # or export never resurrects a stale annotation.
        params = run.get_parameters()
        if notes:
            params["notes"] = notes
        else:
            params.pop("notes", None)
        run.set_parameters(params)
        db.commit()
        return run.notes
