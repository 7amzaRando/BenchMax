"""Anti-loop aggregates for the poll payload and run details (split from ops/stats.py)."""

import logging

from sqlalchemy import (
    and_ as sa_and, case as sa_case, func as sa_func, not_ as sa_not, or_ as sa_or,
)

from backend.database import Result, Run, get_db
from backend.ops.state import get_live_stats, seed_live_anti_loop

logger = logging.getLogger(__name__)


def _run_token_budget(run) -> int:
    """The run's generation cap, used to price anti-loop saved tokens."""
    max_tokens = 2048
    if run is not None:
        try:
            params = run.get_parameters() or {}
        except Exception:
            params = {}
        for key in ("max_completion_tokens", "max_tokens"):
            v = params.get(key)
            if v not in (None, ""):
                try:
                    max_tokens = int(v)
                    break
                except (TypeError, ValueError):
                    continue
    return max_tokens


def compute_anti_loop_aggregate(run_id: int, db, run=None) -> dict:
    """Compute the anti-loop aggregate for a run from its Result rows.

    ``rejected`` = number of distinct task_ids whose failed row has an
    ``error_message`` containing "Repetition". ``tokens_saved`` is an upper
    bound: ``sum(max(0, max_tokens - generated_tokens))`` assumes each aborted
    sample would otherwise have run to the run's token cap. ``time_saved_s``
    prices that bound at the run's *normal* throughput (rows that were not
    aborted) — aborted streams are short and their TPS is not representative.

    When a task has several repetition rows (an in-place retry that looped
    again), the most recent row wins so the figure is deterministic.

    Live runs are served from the in-memory tally (see _anti_loop_for_poll);
    this row-scanning path remains for runs without one and for backfill.
    """
    if run is None:
        try:
            run = db.query(Run).filter(Run.id == run_id).first()
        except Exception:
            run = None
    max_tokens = _run_token_budget(run)
    # Two indexed SQL aggregates instead of loading every Result row into ORM
    # objects on every 3s poll. ``error_category`` covers new rows; the prefix
    # LIKE covers legacy rows (the abort message always starts with it).
    rep = sa_or(sa_func.coalesce(Result.error_category, "") == "repetition",
                sa_func.coalesce(Result.error_message, "").like("Repetition%"))
    try:
        sub = (
            db.query(Result.task_id.label("tid"), sa_func.max(Result.id).label("mid"))
            .filter(Result.run_id == run_id, rep, Result.task_id.isnot(None))
            .group_by(Result.task_id).subquery()
        )
        latest = db.query(Result.task_id, Result.thinking_tokens, Result.response_tokens).join(
            sub, Result.id == sub.c.mid
        ).all()
    except Exception:
        logger.debug("anti-loop repetition rows failed for run %s", run_id, exc_info=True)
        latest = []
    generated_tokens = [int(t or 0) + int(r or 0) for _, t, r in latest]
    rejected = len(generated_tokens)
    tokens_saved = sum(max(0, int(max_tokens) - generated) for generated in generated_tokens)
    try:
        normal_avg, normal_n, all_avg, all_n = db.query(
            sa_func.avg(sa_case((sa_and(Result.tps > 0, sa_not(rep)), Result.tps), else_=None)),
            sa_func.count(sa_case((sa_and(Result.tps > 0, sa_not(rep)), 1), else_=None)),
            sa_func.avg(sa_case((Result.tps > 0, Result.tps), else_=None)),
            sa_func.count(sa_case((Result.tps > 0, 1), else_=None)),
        ).filter(Result.run_id == run_id).one()
    except Exception:
        logger.debug("anti-loop TPS aggregate failed for run %s", run_id, exc_info=True)
        normal_avg = normal_n = all_avg = all_n = None
    # Normal rows price the saved tokens; fall back to all rows when a run has
    # no successful sample with a recorded TPS.
    avg_tps = float(normal_avg) if (normal_n or 0) > 0 and normal_avg is not None else (
        float(all_avg) if (all_n or 0) > 0 and all_avg is not None else 0.0)
    time_saved_s = (tokens_saved / avg_tps) if avg_tps > 0 else 0.0
    return {
        "rejected": rejected,
        "tokens_saved": tokens_saved,
        "time_saved_s": round(time_saved_s, 1),
    }


def get_anti_loop(run_id: int, db=None, run=None) -> dict:
    """Service-level anti-loop aggregate (never raises). Persisted value wins;
    falls back to computing from rows for runs that predate the feature.

    ``db``/``run`` may be supplied by poll() so a terminal run can be answered
    from the already-open session without a second connection.
    """
    def _cached(params):
        cached = (params or {}).get("anti_loop")
        if isinstance(cached, dict) and all(
            k in cached for k in ("rejected", "tokens_saved", "time_saved_s")
        ):
            return {
                "rejected": int(cached.get("rejected", 0) or 0),
                "tokens_saved": int(cached.get("tokens_saved", 0) or 0),
                "time_saved_s": float(cached.get("time_saved_s", 0) or 0),
            }
        return None

    try:
        if db is not None:
            if run is None:
                run = db.query(Run).filter(Run.id == run_id).first()
            hit = _cached(run.get_parameters() if run is not None else None)
            return hit or compute_anti_loop_aggregate(run_id, db, run)
        with get_db() as own_db:
            own_run = own_db.query(Run).filter(Run.id == run_id).first()
            hit = _cached(own_run.get_parameters() if own_run is not None else None)
            return hit or compute_anti_loop_aggregate(run_id, own_db, own_run)
    except Exception:
        logger.debug("get_anti_loop failed for run %s", run_id, exc_info=True)
        return {"rejected": 0, "tokens_saved": 0, "time_saved_s": 0.0}


def _anti_loop_for_poll(run, db) -> dict:
    """Terminal runs read the persisted aggregate; live runs use the tally.

    The in-memory live stats are folded per sample (state.update_live_stats),
    so the 3s poll never re-scans Result rows. Runs whose snapshot predates
    the tally (resume seeding) compute the aggregate once and seed it.
    """
    if getattr(run, "status", None) in ("COMPLETED", "FAILED", "HALTED"):
        return get_anti_loop(run.id, db=db, run=run)
    live = get_live_stats(run.id)
    if live is not None and "rejected" in live:
        max_tokens = _run_token_budget(run)
        rejected = int(live.get("rejected") or 0)
        aborted = int(live.get("aborted_tokens") or 0)
        tokens_saved = max(0, rejected * max_tokens - aborted)
        tps_n = int(live.get("tps_n") or 0)
        avg_tps = (float(live.get("tps_sum") or 0.0) / tps_n) if tps_n else 0.0
        return {
            "rejected": rejected,
            "tokens_saved": tokens_saved,
            "time_saved_s": round(tokens_saved / avg_tps, 1) if avg_tps > 0 else 0.0,
        }
    try:
        agg = compute_anti_loop_aggregate(run.id, db, run)
        if live is not None:
            seed_live_anti_loop(run.id, agg["rejected"], agg["tokens_saved"],
                                _run_token_budget(run))
        return agg
    except Exception:
        logger.debug("live anti-loop aggregate failed for run %s", run.id, exc_info=True)
        return {"rejected": 0, "tokens_saved": 0, "time_saved_s": 0.0}
