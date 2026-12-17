"""Retry-failed bookkeeping: re-score a finished run's failed samples in place.

Split out of ``backend.ops.lifecycle``; that module re-exports every name here.
"""

import logging
from datetime import datetime, timezone

from backend.config import AGGREGATE_TASK_IDS
from backend.database import Run

from backend.ops.lifecycle_common import facade

logger = logging.getLogger(__name__)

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

    get_db = facade("get_db")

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
    if facade("_enqueue_resume")(entry, kind="retry") == -1:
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
    started = facade("_drain_resume_queue")()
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
