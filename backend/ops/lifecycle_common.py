"""Shared helpers for the split lifecycle modules.

``backend.ops.lifecycle`` is the compatibility facade that re-exports every
name these modules define. Because tests and callers still patch attributes on
that facade (its historical home), internal callers resolve patch-sensitive
names through :func:`facade` instead of importing them directly.
"""

import json
import logging
from dataclasses import dataclass
from typing import Optional

from backend.database import Run, get_db
from backend.ops.run_options import RunOptions

logger = logging.getLogger(__name__)


def facade(name: str):
    """Resolve ``name`` on the legacy ``backend.ops.lifecycle`` facade.

    The lifecycle god module was split into focused ``lifecycle_*`` modules,
    but tests and external callers patch attributes on
    ``backend.ops.lifecycle`` (where this code used to live). Looking the name
    up through the facade at call time keeps those patches effective, exactly
    as when everything shared one module namespace.
    """
    from backend.ops import lifecycle

    return getattr(lifecycle, name)


# Progress statuses that are also advertised lifecycle stage events. "halted"
# is deliberately absent: halt_run fires it explicitly (the terminal progress
# fire would otherwise deliver run.halted twice for one halt).
_STAGE_BY_STATUS = {"queued": "queued", "running": "started",
                    "paused": "paused", "resumed": "resumed"}


def _fire_stage(run_id, stage, *, model_name=None, benchmark_name=None,
                batch_id=None, **fields) -> None:
    """Best-effort lifecycle stage webhook (run.started/paused/halted/...)."""
    try:
        from backend.ops.webhooks import fire_run_stage
        fire_run_stage(
            run_id, stage, model_name=model_name or "",
            benchmark_name=benchmark_name or "", batch_id=batch_id or "",
            **fields,
        )
    except Exception:
        logger.debug("stage webhook failed for run %s (%s)", run_id, stage,
                     exc_info=True)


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
        stage = _STAGE_BY_STATUS.get((status or "").lower())
        if stage:
            _fire_stage(run_id, stage, model_name=model_name,
                        benchmark_name=benchmark_name, batch_id=batch_id)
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

    ``options`` is the same RunOptions carrier the public entry points take;
    the remaining fields are queue metadata. ``to_entry()`` keeps the persisted
    queue-entry shape byte-for-byte compatible with existing rows/consumers.
    """

    options: RunOptions
    benchmark_name: Optional[str] = None
    remaining_ids: Optional[list[int]] = None
    marker_batch_id: Optional[str] = None
    previous_status: str = "PENDING"
    # Queue metadata only — deliberately not part of to_entry() (the stored
    # entry dict must stay byte-for-byte compatible with existing consumers).
    kind: str = "fresh"

    def to_entry(self, run_id: int) -> dict:
        """Shape consumed by ``_enqueue_resume``/``_drain_resume_queue``."""
        opts = self.options
        entry = {
            "run_id": run_id,
            "api_url": opts.api_url,
            "api_key": opts.api_key,
            "temperature": opts.temperature,
            "max_tokens": opts.max_tokens,
            "sys_prompt": opts.system_prompt,
            "quick_test": opts.quick_test,
            "context_length": opts.context_length,
            "remaining_ids": self.remaining_ids,
            "marker_batch_id": self.marker_batch_id,
            "benchmark_name": self.benchmark_name,
            "previous_status": self.previous_status,
        }
        # Only non-default values are added so older queue rows/consumers keep
        # the exact legacy shape; from_mapping() defaults the rest on restore.
        if opts.notes:
            entry["notes"] = opts.notes
        if opts.pause_on_no_answer is not None:
            entry["pause_on_no_answer"] = opts.pause_on_no_answer
        if opts.disable_repetition_detection:
            entry["disable_repetition_detection"] = True
        if opts.stream_timeout is not None:
            entry["stream_timeout"] = opts.stream_timeout
        if opts.stream_retries is not None:
            entry["stream_retries"] = opts.stream_retries
        return entry


def _create_run_row(db, model_name: str, benchmark_name: str, params: dict,
                    batch_id: Optional[str] = None) -> Run:
    """Create, commit and refresh one PENDING Run row."""
    run = Run(
        model_name=model_name,
        benchmark_name=benchmark_name,
        status="PENDING",
        batch_id=batch_id,
        parameters=json.dumps(params),
        notes=(params.get("notes") or "")[:2000] or None,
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
        from backend.observability import net_delta, net_snapshot, resource_peaks, utcnow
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
