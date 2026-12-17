"""Batch runs: start a batch and chain its benchmarks one after another.

Split out of ``backend.ops.lifecycle``; that module re-exports every name here.
"""

import logging
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from typing import Optional

import pandas as pd

from backend.database import Run, get_db

import backend.ops.state as _state
from backend.ops.state import (
    _halt_events,
    _halt_events_lock,
    _batch_lock,
    _active_threads,
    _active_threads_lock,
    clear_active_batch,
)
from backend.ops.bench import (
    expand_paired_benchmarks,
    paired_role_map,
    HUMANEVAL_PAIR,
)
from backend.ops.lifecycle_common import _RunRequest, facade
from backend.ops.run_options import RunOptions, resolve_run_options
from backend.ops.stats import _build_batch_summary

logger = logging.getLogger(__name__)


def _chain_batch(remaining_ids, options: RunOptions):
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
                _chain_batch(rest, options)
            else:
                with _batch_lock:
                    clear_active_batch()
            return
        if run.status == "COMPLETED":
            # A sibling can complete while a queued resume waits (e.g. the user
            # started it manually); re-running it would be meaningless.
            logger.info(f"Batch chaining: run {next_run_id} completed while queued — skipping it.")
            if rest:
                _chain_batch(rest, options)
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
                    _chain_batch(rest, options)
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
                    _chain_batch(rest, options)
                else:
                    with _batch_lock:
                        clear_active_batch()
                return

        # Prefer each chained run's own stored settings so resumed batches
        # continue with the connection config the run was originally created with.
        stored = run.get_parameters()
        options = replace(
            options,
            api_url=stored.get("api_url") or options.api_url,
            api_key=stored.get("api_key") or options.api_key,
            temperature=stored.get("temperature", options.temperature),
            max_tokens=stored.get("max_completion_tokens", options.max_tokens),
            system_prompt=stored.get("system_prompt", options.system_prompt),
            # A chained run re-reads quick_test from its own stored params.
            quick_test=None,
        )
        bn = run.benchmark_name
        facade("_start_benchmark_thread")(
            next_run_id, options, benchmark_name=bn, _remaining_ids=rest,
        )


def start_batch(
    selected_model: str,
    selected_benchmarks: list[str],
    options: Optional[RunOptions] = None,
) -> tuple[int | None, str, str, pd.DataFrame, str]:
    """Start a batch run — one model across multiple benchmarks sequentially.

    Creates one Run row per benchmark, all sharing a batch_id UUID. The first
    benchmark starts immediately; subsequent benchmarks are chained via
    ``_chain_next_batch_run()`` when each completes. Each Run stores its own
    api_url/api_key so resumes are independent.

    Args:
        selected_model: Model name or ID.
        selected_benchmarks: List of benchmark names to run in sequence.
        options: RunOptions bundle (provider URL/key, sampling, context and
            stream knobs). None keeps the historical defaults.

    Returns:
        Tuple of (first_run_id, batch_id, message, summary_df, batch_id_display).
    """
    benchmark_exists = facade("benchmark_exists")
    get_db = facade("get_db")
    _build_run_params = facade("_build_run_params")
    _create_run_row = facade("_create_run_row")
    _enqueue_request = facade("_enqueue_request")
    _drain_resume_queue = facade("_drain_resume_queue")

    options = resolve_run_options(options, temperature_default=0.0)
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
                params_dict = _build_run_params(options)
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
                options=options,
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
