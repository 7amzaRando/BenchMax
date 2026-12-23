"""Startup recovery for runs orphaned by a hard stop (crash / power loss).

Extracted from ``backend/main.py`` so the entrypoint stays a composition root.
The lifespan calls :func:`_sweep_stale_runs` before restoring the persistent
queue; the function is also imported by tests through ``backend.main``.
"""

import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)


def _is_retry_pass_run(run) -> bool:
    """True when the run was interrupted mid-retry-in-place pass."""
    import json as _json
    try:
        params = _json.loads(run.parameters or "{}")
    except Exception:
        return False
    return bool(params.get("retry_in_place")) and bool(params.get("retry_task_ids"))


def _sweep_stale_runs(db) -> tuple[int, int, int]:
    """Startup sweep for rows orphaned by a hard stop (crash / power loss /
    `os._exit`). Returns (stale_running_marked, stale_retry_marked,
    stale_pending_marked). Retry-in-place passes are resumable merges, so they
    become PAUSED (visible + resumable) instead of FAILED."""
    from backend.database import Run
    stale = db.query(Run).filter(Run.status == "RUNNING").all()
    retry = pending = 0
    for r in stale:
        if _is_retry_pass_run(r):
            logger.warning(
                "Marking stale retry-in-place run #%s (%s) as PAUSED (interrupted mid-retry pass, server restart)",
                r.id, r.benchmark_name,
            )
            r.status = "PAUSED"
            r.termination_reason = "interrupted_mid_retry"
            marker = "interrupted mid-retry pass — resume to continue"
            existing = (r.notes or "").strip()
            r.notes = f"{existing} | {marker}" if existing else marker
            retry += 1
        else:
            logger.warning(f"Marking stale running run #{r.id} ({r.benchmark_name}) as FAILED (server restart)")
            r.status = "FAILED"
            r.termination_reason = "server_restart"
            r.error_class = "ServerRestart"
            r.ended_at = datetime.now(timezone.utc)
    # Queued-at-restart PENDING runs (never started) would otherwise be
    # invisible zombies: History hides PENDING, so flip them to PAUSED —
    # EXCEPT rows that have a persistent queue entry. Those are restored by
    # queue_store.restore_from_db() below and must stay PENDING to auto-start.
    queued_ids = _persisted_queue_run_ids(db)
    pending_runs = db.query(Run).filter(Run.status == "PENDING").all()
    for r in pending_runs:
        if r.id in queued_ids:
            logger.info(
                "Keeping run #%s PENDING — it has a persistent queue entry.", r.id
            )
            continue
        logger.warning(f"Marking stale pending run #{r.id} ({r.benchmark_name}) as PAUSED (server restart)")
        r.status = "PAUSED"
        r.termination_reason = "queued_at_restart"
        pending += 1
    # A crash between the terminal-status commit and the retry-marker restore
    # leaves a finished run carrying retry_in_place/retry_task_ids and the
    # reduced total_samples. Repair it now, otherwise a later retry snapshots
    # the reduced values as its "original". (Mid-pass PAUSED runs are kept.)
    from backend.benchmarks.base import _restore_retry_pass
    repaired = 0
    for r in db.query(Run).filter(
            Run.status.in_(["COMPLETED", "FAILED", "HALTED"])).all():
        if not _is_retry_pass_run(r):
            continue
        # Terminal repair uses the same index rule as the benchmark's own
        # finalizer: only a COMPLETED pass may claim the full-dataset end;
        # FAILED/HALTED restore the pre-retry position so a resume cannot purge.
        _restore_retry_pass(
            r, index_mode="complete" if r.status == "COMPLETED" else "original")
        repaired += 1
    if repaired:
        logger.warning("Repaired %d half-finalized retry-pass run(s).", repaired)
    return len(stale) - retry, retry, pending


def _persisted_queue_run_ids(db) -> set[int]:
    """Run ids with a durable queue row. Uses raw SQL so startup works even
    before the queue module is imported; an empty set is fail-safe (legacy DB).
    """
    from sqlalchemy import text as _sa_text_q
    try:
        rows = db.execute(_sa_text_q("SELECT run_id FROM run_queue")).fetchall()
        return {int(r[0]) for r in rows}
    except Exception:
        return set()
