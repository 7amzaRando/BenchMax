"""Retry-chain walking and effective accuracy (split from ops/stats.py)."""

import json
import logging
import threading
from typing import Optional

from sqlalchemy import not_ as sa_not

from backend.config import AGGREGATE_TASK_IDS
from backend.database import Result, Run, get_db
from backend.ops.json_fields import is_skipped_details, parse_json_dict, skipped_sql
from .sql_aggregates import _accuracy_pct, _runs_generation

logger = logging.getLogger(__name__)


def _coerce_retry_id(v) -> int | None:
    """Coerce a retry_of / retry_count parameter value to int.

    Runs carry these as whatever JSON the writer emitted — int, float (JSON
    has no int/float distinction), or a numeric string. All three call sites
    (chain walk, LIKE confirm, in-place parameters) share this coercion so
    they agree on the value. Returns None for anything unparseable (callers
    treat that as "no retry" — strings like "abc" can never become a run id).
    """
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def load_retry_chain(run_id: int, db) -> list[int]:
    """Root-first retry chain ending at ``run_id`` (leaf last).

    Walks ``parameters.retry_of`` upward, capped at ``_RETRY_CHAIN_MAX``.
    Guards against corrupt self-referencing params (repeated id stops the
    walk). ``[run_id]`` when the run has no retries.
    """
    from backend.ops.lifecycle import _RETRY_CHAIN_MAX  # lazy: lifecycle imports stats

    chain = [run_id]
    seen = {run_id}
    current = run_id
    for _ in range(_RETRY_CHAIN_MAX):
        parent_row = db.query(Run).filter(Run.id == current).first()
        if not parent_row:
            break
        parent_id = _coerce_retry_id(getattr(parent_row, "retry_of", None))
        if parent_id is None:  # legacy run: retry_of only lives in parameters
            parent_id = _coerce_retry_id((parent_row.get_parameters() or {}).get("retry_of"))
        if parent_id is None or parent_id in seen:
            if parent_id is not None:
                logger.warning(
                    "Retry chain for run %s has a cycle (retry_of=%s already visited) — stopping.",
                    run_id, parent_id,
                )
            break
        chain.append(parent_id)
        seen.add(parent_id)
        current = parent_id
    chain.reverse()
    return chain


def resolve_retry_root(run_id: int, db) -> int:
    """Walk ``parameters.retry_of`` up to the original (root) run id."""
    chain = load_retry_chain(run_id, db)
    return chain[0]


def _retry_of_from_params(params_text: str | None) -> int | None:
    """Parse ``retry_of`` out of a Run.parameters JSON blob.

    The LIKE probes below are only a pre-filter — a pathological system
    prompt can carry the literal ``"retry_of": 5,`` text. Candidate rows are
    confirmed through this parser before they influence the chain walk.
    """
    try:
        d = json.loads(params_text or "{}")
    except Exception:
        return None
    if not isinstance(d, dict):
        return None
    return _coerce_retry_id(d.get("retry_of"))


def _find_retry_children(db, run_id: int, leaf: bool = True, limit: Optional[int] = None) -> list[int]:
    """Ids of runs whose ``retry_of`` equals ``run_id``.

    New runs carry an indexed ``runs.retry_of`` column, so the common case is
    one equality lookup. Legacy rows (which only have the JSON parameter) are
    found by a LIKE scan that runs at most once per database generation and is
    cached (see ``_legacy_retry_children``) — never on every status poll.
    """
    try:
        column_ids = [
            rid for (rid,) in db.query(Run.id)
            .filter(Run.id != run_id, Run.retry_of == run_id)
            .order_by(Run.id.desc())
            .all()
        ]
    except Exception:  # pre-migration schema (no retry_of column)
        logger.debug("retry_of column unavailable — falling back to legacy probe", exc_info=True)
        column_ids = []
    ids = sorted(set(column_ids) | set(_legacy_retry_children(db, run_id)), reverse=True)
    if limit is not None:
        ids = ids[:limit]
    return ids


# Legacy retry links live only in Run.parameters JSON, so they need an
# unindexable LIKE scan. Cache the parent->children map for the current runs
# generation: the scan then happens once per database state, not per poll.
_legacy_retry_cache: dict = {"generation": None, "by_parent": {}}
_legacy_retry_lock = threading.Lock()


def _legacy_retry_children(db, run_id: int) -> list[int]:
    """Legacy (parameters-only) retry children of ``run_id``, cached per generation."""
    generation = _runs_generation(db)
    with _legacy_retry_lock:
        if _legacy_retry_cache["generation"] == generation:
            return [rid for rid in _legacy_retry_cache["by_parent"].get(run_id, ()) if rid != run_id]
    try:
        rows = (
            db.query(Run.id, Run.parameters)
            .filter(Run.retry_of.is_(None), Run.parameters.like("%retry_of%"))
            .order_by(Run.id.desc())
            .all()
        )
    except Exception:  # pre-migration schema
        rows = (
            db.query(Run.id, Run.parameters)
            .filter(Run.parameters.like("%retry_of%"))
            .order_by(Run.id.desc())
            .all()
        )
    by_parent: dict[int, list[int]] = {}
    for rid, params in rows:
        parent = _retry_of_from_params(params)
        if parent is not None:
            by_parent.setdefault(parent, []).append(rid)
    with _legacy_retry_lock:
        _legacy_retry_cache["generation"] = generation
        _legacy_retry_cache["by_parent"] = by_parent
    return [rid for rid in by_parent.get(run_id, ()) if rid != run_id]


def compute_effective_stats(run_id: int, db) -> dict:
    """Merge correctness across the retry chain, latest result per task_id wins.

    Excludes the aggregate pseudo task ids exactly as ``load_run_details()``
    does. Returns ``effective_correct``/``effective_total``/``effective_accuracy``
    plus chain info (``retry_chain``, ``retry_of``, ``retry_count``).
    """
    from backend.ops.lifecycle import _RETRY_CHAIN_MAX  # lazy: avoids import cycle

    # When called on a parent run, descend to its newest leaf descendant so
    # the whole chain (parent + retries) is merged; on a leaf this is a no-op.
    leaf = run_id
    for _ in range(_RETRY_CHAIN_MAX):
        child_ids = _find_retry_children(db, leaf, limit=1)
        if not child_ids:
            break
        leaf = child_ids[0]
    chain = load_retry_chain(leaf, db)
    merged: dict[str, bool] = {}
    # One indexed IN() query for the whole chain rather than one query per
    # link; group by run_id and then walk root-first so the leaf wins.
    chain_rows: dict[int, list[tuple]] = {rid: [] for rid in chain}
    if chain:
        # Filter aggregate pseudo-rows and Docker skips in SQL so the chain
        # merge never transfers them; only the columns the merge reads are
        # selected. The canonical Python predicate stays the final arbiter for
        # rows the LIKE can't classify (odd JSON whitespace).
        for row in db.query(Result.run_id, Result.task_id, Result.correct,
                            Result.scoring_details).filter(
                Result.run_id.in_(chain),
                Result.task_id.isnot(None),
                Result.task_id.notin_(tuple(AGGREGATE_TASK_IDS)),
                sa_not(skipped_sql(Result.scoring_details)),
        ).all():
            chain_rows.setdefault(row[0], []).append((row[1], row[2], row[3]))
    for chain_id in chain:  # root first, so the leaf (latest) result wins
        for task_id, correct, details_raw in chain_rows.get(chain_id, ()):
            if is_skipped_details(parse_json_dict(details_raw)):
                continue  # skipped (no Docker) is not a graded result in any chain link
            merged[task_id] = bool(correct)
    total = len(merged)
    correct = sum(1 for v in merged.values() if v)
    result = {
        "effective_correct": correct,
        "effective_total": total,
        "effective_accuracy": _accuracy_pct(correct, total),
        "retry_chain": chain,
        "retry_of": chain[-2] if len(chain) > 1 else None,
        "retry_count": len(chain) - 1,
    }
    if len(chain) == 1:
        # In-place retries (no child runs): retry_count is stored in the run's
        # own parameters, cumulatively. The merged map IS the run's rows.
        row = db.query(Run.parameters).filter(Run.id == chain[0]).first()
        try:
            p = json.loads(row[0] or "{}") if row else {}
        except Exception:
            p = {}
        params_retry_count = p.get("retry_count") or 0
        if isinstance(params_retry_count, int) and params_retry_count > 0:
            result["retry_count"] = params_retry_count
    return result


def get_failure_breakdown(run_id: int, db) -> dict:
    """Classify the run's own failed rows into retry-able failure buckets.

    Counts exactly what ``retry_failed_samples(run_id)`` would retry: rows
    with ``correct=False``, aggregate pseudo task_ids excluded, and duplicate
    task_ids collapsed (the retry filter de-dupes the same way). All buckets
    are always present (zero when empty) so the UI can render a stable list.
    """
    from backend.ops.failures import FAILURE_TYPES, classify_failure

    breakdown = {bucket: 0 for bucket in FAILURE_TYPES}
    rows = db.query(Result.task_id, Result.scoring_details, Result.error_message).filter(
        Result.run_id == run_id, Result.correct.is_(False),
    ).all()
    seen: set[str] = set()
    for task_id, scoring_details, error_message in rows:
        if not task_id or task_id in AGGREGATE_TASK_IDS or task_id in seen:
            continue
        seen.add(task_id)
        breakdown[classify_failure(scoring_details, error_message)] += 1
    return {"failure_breakdown": breakdown, "failure_total": len(seen)}


def get_retry_summary(run_id: int) -> dict:
    """Effective-accuracy chain stats for one run (service layer, never raises).

    Used by the run-details endpoint so a retried run can show
    "effective accuracy after N retries" without mutating stored rows, plus
    ``failure_breakdown``/``failure_total`` for the retry-by-type control.
    """
    try:
        with get_db() as db:
            result = compute_effective_stats(run_id, db)
            result.update(get_failure_breakdown(run_id, db))
            return result
    except Exception:
        logger.debug("get_retry_summary failed for run %s", run_id, exc_info=True)
        from backend.ops.failures import FAILURE_TYPES  # lazy: avoids import cycle

        return {
            "effective_correct": 0,
            "effective_total": 0,
            "effective_accuracy": 0.0,
            "retry_chain": [],
            "retry_of": None,
            "retry_count": 0,
            "failure_breakdown": {bucket: 0 for bucket in FAILURE_TYPES},
            "failure_total": 0,
        }


def _run_has_retry_links(run_id: int, run, db) -> bool:
    """True when the run is a retry child/in-place retry, or has retry children.

    Cheap probe: the run's own JSON parameters (no chain walk) plus one
    indexed child lookup; the legacy parameters-only LIKE scan behind it is
    cached per database generation, so polls never repeat it.
    """
    params = run.get_parameters() or {}
    if params.get("retry_of") is not None or params.get("retry_count"):
        return True
    return bool(_find_retry_children(db, run_id, limit=1))
