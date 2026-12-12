"""Persistent, database-backed run queue.

``backend.ops.state._resume_queue`` is the in-process fast mirror used by the
benchmark threads; the ``run_queue`` table is the source of truth and survives
a hard stop. Every queue mutation goes through the helpers below so the two
views stay in lockstep.

All helpers are serialized by a module-level RLock. Lifecycle callers hold
``state._resume_drain_lock`` (and often ``state._resume_queue_lock``) around
their mutations; the lock order is always

    _resume_drain_lock -> _resume_queue_lock -> queue_store._lock

so no path deadlocks. Entries are stored as the exact dict produced by
``_RunRequest.to_entry()`` (or the retry variant with cancel-restore keys),
JSON-encoded with ``default=str`` so nested dicts/lists/None round-trip losslessly.
"""
import json
import threading

from sqlalchemy import func

from backend.database import Run, RunQueue, get_db
from backend.ops.errors import RunStateError

_lock = threading.RLock()


def _decode(row) -> dict:
    return json.loads(row.entry_json)


def _durable_json(entry: dict) -> str:
    """Serialize a queue entry for the database, WITHOUT provider API keys.

    Keys are deliberately ephemeral in BenchMax (they travel in memory only).
    Persisting one here would silently defeat that contract and write a secret
    into ``benchmax.db``. The in-process queue keeps the real value; only the
    restart-rehydrated copy loses it, which matches how resumed runs have
    always behaved after a server restart.
    """
    stored = dict(entry)
    if stored.get("api_key"):
        stored["api_key"] = ""
    # In-memory-only marker (set on restore); never round-trip it.
    stored.pop("_restored", None)
    return json.dumps(stored, default=str)


def _renumber(db) -> None:
    """Reassign dense 0-based positions after a pop/remove/insert."""
    rows = db.query(RunQueue).order_by(RunQueue.position, RunQueue.id).all()
    for index, row in enumerate(rows):
        if row.position != index:
            row.position = index


def _prune(db, require_pending: bool = False) -> None:
    """Delete orphan rows (missing run); optionally also non-PENDING runs.

    Normal operations only drop orphans — a queued run may briefly be flipped
    to another status by a control action before the queue is drained, and
    that entry must still be removable/cancellable. ``restore_from_db`` uses
    ``require_pending=True`` because only PENDING intent survives a restart.
    """
    rows = db.query(RunQueue).all()
    if not rows:
        return
    ids = [r.run_id for r in rows]
    runs = {
        r.id: r
        for r in db.query(Run).filter(Run.id.in_(ids)).all()
    }
    changed = False
    for row in rows:
        run = runs.get(row.run_id)
        if run is None:
            db.delete(row)
            changed = True
            continue
        # A queue entry cannot predate the run it points at. If it does, the
        # run row was deleted and its SQLite rowid reused (e.g. a wiped test
        # DB), so this entry belongs to a previous run and must not be treated
        # as a live queue intent.
        if (run.created_at is not None and row.queued_at is not None
                and run.created_at > row.queued_at):
            db.delete(row)
            changed = True
            continue
        if require_pending and run.status != "PENDING":
            db.delete(row)
            changed = True
    if changed:
        db.flush()
        _renumber(db)


def enqueue(entry: dict, kind: str = "") -> int:
    """Persist ``entry`` at the tail of the queue.

    Returns the number of entries ahead of it (0 = front), or ``-1`` when a
    row for that run_id already exists (the UNIQUE constraint is the final
    arbiter; the explicit check gives us the count without a DB error).
    """
    run_id = entry.get("run_id")
    with _lock:
        with get_db() as db:
            _prune(db)
            if db.query(RunQueue).filter(RunQueue.run_id == run_id).first():
                return -1
            ahead = int(db.query(func.count(RunQueue.id)).scalar() or 0)
            db.add(RunQueue(
                run_id=run_id,
                position=ahead,
                entry_json=_durable_json(entry),
                kind=kind or None,
            ))
            db.commit()
            return ahead


def insert_front(entry: dict, kind: str = "") -> int:
    """Re-insert an entry that could not start, ahead of everything else.

    Used only on the drain "could not start" path so the retry happens before
    any later queued run. Returns 0, or ``-1`` if run_id is already present.
    """
    run_id = entry.get("run_id")
    with _lock:
        with get_db() as db:
            _prune(db)
            if db.query(RunQueue).filter(RunQueue.run_id == run_id).first():
                return -1
            for row in db.query(RunQueue).all():
                row.position = row.position + 1
            db.add(RunQueue(
                run_id=run_id,
                position=0,
                entry_json=_durable_json(entry),
                kind=kind or None,
            ))
            db.commit()
            return 0


def dequeue() -> dict | None:
    """Atomically pop the first row, renumber the rest, return its entry.

    Test helper only: production callers pop with ``remove(run_id)`` after
    reading ``peek_all()`` (the drain path), never with this function.
    """
    with _lock:
        with get_db() as db:
            _prune(db)
            row = db.query(RunQueue).order_by(RunQueue.position, RunQueue.id).first()
            if row is None:
                db.commit()  # keep any _prune() deletions
                return None
            entry = _decode(row)
            db.delete(row)
            db.flush()
            _renumber(db)
            db.commit()
            return entry


def peek_all() -> list[dict]:
    """All entries in FIFO order (read-only)."""
    with _lock:
        with get_db() as db:
            rows = db.query(RunQueue).order_by(RunQueue.position, RunQueue.id).all()
            return [_decode(row) for row in rows]


def remove(run_id: int) -> dict | None:
    """Remove the entry for ``run_id``, renumber, return it (None if absent)."""
    with _lock:
        with get_db() as db:
            _prune(db)
            row = db.query(RunQueue).filter(RunQueue.run_id == run_id).first()
            if row is None:
                db.commit()  # keep any _prune() deletions
                return None
            entry = _decode(row)
            db.delete(row)
            db.flush()
            _renumber(db)
            db.commit()
            return entry


def move(run_id: int, direction: str) -> str:
    """Swap ``run_id`` with its neighbour; raise RunStateError on bad/edge/missing."""
    direction = (direction or "").lower()
    if direction not in ("up", "down"):
        raise RunStateError("direction must be 'up' or 'down'")
    with _lock:
        with get_db() as db:
            _prune(db)
            row = db.query(RunQueue).filter(RunQueue.run_id == run_id).first()
            if row is None:
                db.commit()  # keep any _prune() deletions
                raise RunStateError(f"Run {run_id} is not queued to start.")
            target = row.position - 1 if direction == "up" else row.position + 1
            last = int(db.query(func.max(RunQueue.position)).scalar() or 0)
            if target < 0 or target > last:
                edge = "front" if direction == "up" else "end"
                db.commit()  # keep any _prune() deletions
                raise RunStateError(f"Run {run_id} is already at the {edge} of the queue.")
            other = db.query(RunQueue).filter(RunQueue.position == target).first()
            if other is None:
                db.commit()  # keep any _prune() deletions
                raise RunStateError(f"Run {run_id} is not queued to start.")
            source_position = row.position
            row.position, other.position = target, source_position
            db.commit()
            return f"Run {run_id} moved {direction} in the queue."


def get_kind(run_id: int) -> str:
    """Return the stored kind label for a queued run ('' when absent)."""
    with _lock:
        with get_db() as db:
            row = db.query(RunQueue).filter(RunQueue.run_id == run_id).first()
            return (row.kind or "") if row else ""


def restore_from_db() -> int:
    """Rebuild the in-memory mirror from persisted rows at startup.

    Rows whose run is missing or no longer PENDING are deleted (a stale queue
    entry must never auto-start after a restart). Returns the number restored.
    """
    from backend.ops import state as _state

    with _state._resume_drain_lock:
        with _state._resume_queue_lock:
            with _lock:
                with get_db() as db:
                    _prune(db, require_pending=True)
                    db.commit()
                    rows = db.query(RunQueue).order_by(RunQueue.position, RunQueue.id).all()
                    entries = [_decode(row) for row in rows]
            del _state._resume_queue[:]
            for entry in entries:
                # Marks a copy rehydrated after a restart (its api_key was
                # stripped on disk) so the drain can avoid auto-starting a
                # cloud run that would 401 unattended. In-memory only.
                entry["_restored"] = True
            _state._resume_queue.extend(entries)
            return len(entries)


def clear_all() -> None:
    """Delete every queued row (test helper / full queue reset)."""
    with _lock:
        with get_db() as db:
            db.query(RunQueue).delete()
            db.commit()
