"""FIFO resume/run queue: enqueue, drain, list, cancel, move, drop entries.

Split out of ``backend.ops.lifecycle``; that module re-exports every name here.
"""

import logging
import time

from backend.database import Run, get_db

import backend.ops.state as _state
from backend.ops.state import (
    _batch_lock,
    _active_threads,
    _active_threads_lock,
    _resume_queue,
    _resume_queue_lock,
    _resume_drain_lock,
    clear_active_batch,
    set_active_batch,
)
from backend.ops.lifecycle_common import _RunRequest, _fire_stage, facade
from backend.ops.run_options import RunOptions

logger = logging.getLogger(__name__)


def _park_siblings(db, entry: dict) -> bool:
    """Move a dropped queue entry's never-started batch siblings to PAUSED.

    An entry may own the rest of its batch (remaining_ids); discarding the
    entry without parking them leaves invisible PENDING zombies with no
    thread and no queue intent. Returns True when a row changed.
    """
    ids = [int(i) for i in (entry.get("remaining_ids") or [])
           if isinstance(i, int)]
    if not ids:
        return False
    changed = False
    for sib in db.query(Run).filter(Run.id.in_(ids)).all():
        if sib.status == "PENDING":
            sib.status = "PAUSED"
            changed = True
    return changed


def _enqueue_request(request: _RunRequest, run_id: int) -> int:
    """Enqueue one request; returns the count of runs queued ahead of it."""
    return facade("_enqueue_resume")(request.to_entry(run_id), kind=request.kind)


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
    facade("_fire_progress")(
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
                        # Dropping the entry abandons its batch intent; park
                        # the siblings instead of leaving them PENDING forever.
                        if _park_siblings(db, candidate):
                            db.commit()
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
                        # The entry owned the rest of its batch: park the
                        # siblings too, or they stay invisible PENDING zombies.
                        _park_siblings(db, entry)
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
                result = facade("_start_benchmark_thread")(
                    run_id, RunOptions.from_mapping(entry),
                    benchmark_name=benchmark_name,
                    _remaining_ids=entry.get("remaining_ids"),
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
            _fire_stage(run_id, "cancelled",
                        benchmark_name=entry.get("benchmark_name"),
                        batch_id=entry.get("marker_batch_id"))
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
        def _find() -> int:
            return next((i for i, e in enumerate(_resume_queue) if e["run_id"] == run_id), -1)

        with _resume_queue_lock:
            idx = _find()
        if idx == -1:
            # Cold mirror (fresh process): the persisted queue is
            # authoritative, so rehydrate the mirror from it first. Done
            # OUTSIDE _resume_queue_lock (a plain Lock) because
            # restore_from_db acquires it itself; the drain lock is an
            # RLock, so holding it across the call is re-entrant-safe.
            queue_store.restore_from_db()
            with _resume_queue_lock:
                idx = _find()
            if idx == -1:
                raise RunStateError(f"Run {run_id} is not queued to start.")
        with _resume_queue_lock:
            j = idx - 1 if direction == "up" else idx + 1
            if j < 0 or j >= len(_resume_queue):
                edge = "front" if direction == "up" else "end"
                raise RunStateError(f"Run {run_id} is already at the {edge} of the queue.")
            queue_store.move(run_id, direction)  # DB is authoritative
            _resume_queue[idx], _resume_queue[j] = _resume_queue[j], _resume_queue[idx]
    return f"Run {run_id} moved {'up' if direction == 'up' else 'down'} in the queue."
