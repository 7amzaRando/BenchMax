"""Run status, progress, meta and depth reads (split from ops/stats.py)."""

import logging
import time

from sqlalchemy import func as sa_func, or_ as sa_or
from sqlalchemy.orm import load_only as sa_load_only

from backend.database import Result, Run, get_db
from backend.ops.state import (
    get_live_progress, get_live_stats, get_live_start, live_stats_to_display,
)
from .retry_chain import _run_has_retry_links, compute_effective_stats
from .sql_aggregates import (
    _compute_result_stats, _compute_run_stats_sql, _parsed_scoring_details,
)

logger = logging.getLogger(__name__)


def _format_eta(seconds: int) -> str:
    """Compact ETA label for the Run tab (~45s, ~12m05s, ~1h07m)."""
    if seconds < 60:
        return f"~{seconds}s"
    m, s = divmod(seconds, 60)
    if m < 60:
        return f"~{m}m{s:02d}s"
    h, m = divmod(m, 60)
    return f"~{h}h{m:02d}m"


def _compute_run_progress(run, stats=None) -> dict:
    total = run.total_samples or 1
    current = run.current_index or 0
    # Prefer the in-memory per-sample counter (fresher than the batched DB
    # commit) so live progress moves every sample, not every 5/25.
    live_start = None
    try:
        live = get_live_progress(run.id)
        if live is not None and live > current:
            current = live
        # Rolling display stats: fresh accuracy/avgs without waiting for
        # the DB flush. Seeded from committed rows at run start (resume-safe).
        ls = get_live_stats(run.id)
        if ls is not None and ls.get("total", 0) > 0:
            stats = live_stats_to_display(ls)
        live_start = get_live_start(run.id)
    except Exception:
        logger.debug("Live progress lookup failed for run %s", run.id, exc_info=True)
    if stats is None:
        results = run.results
        stats = _compute_result_stats(results) if results else None
    # Single-run ETA: samples done since RUNNING flip / elapsed, scaled to
    # the remaining samples. Only meaningful while RUNNING with at least one
    # completed sample this session; PAUSED/PENDING/finished runs show none.
    eta = ""
    eta_seconds = None
    if live_start and getattr(run, "status", None) == "RUNNING":
        start_ts, start_index = live_start
        elapsed = time.monotonic() - start_ts
        done = current - start_index
        remaining = total - current
        if done >= 1 and elapsed > 0 and remaining > 0:
            eta_seconds = int(remaining / (done / elapsed))
            eta = _format_eta(eta_seconds)
    return {
        "prog_val": min(current / total, 1.0),
        # Plain text: the React UI renders status_md as a text node. The old
        # "**name**" markdown only ever rendered in the retired Gradio frontend.
        "status_md": f"{run.benchmark_name} — {run.status}  ({current}/{total})",
        "active_task": run.benchmark_name,
        # Structured fields so callers (the global run strip) never have to
        # parse status_md to learn the state or the sample counts.
        "status": run.status,
        "current": current,
        "total": total,
        "avg_tps": stats["avg_tps"] if stats else 0.0,
        "avg_ttft": stats["avg_ttft"] if stats else 0.0,
        "avg_prompt_tps": stats["avg_prompt_tps"] if stats else 0.0,
        "accuracy": f"{stats['accuracy']}%" if stats else "",
        "token_stats": _build_token_stats_str(stats) if stats else "",
        "eta": eta,
        "eta_seconds": eta_seconds,
    }


def _build_token_stats_str(stats: dict) -> str:
    think_pct = round(stats["think_tk"] / stats["total_tk"] * 100, 1) if stats["total_tk"] else 0.0
    resp_pct = round(stats["resp_tk"] / stats["total_tk"] * 100, 1) if stats["total_tk"] else 0.0
    return f"Think: {think_pct}% | Resp: {resp_pct}% | Total: {stats['total_tk']}"


def get_run_status(run_id: int) -> dict:
    """Live status + aggregated metrics for one run (service layer).

    Extracted from the ``GET /run/{id}/status`` router handler so DB
    aggregation lives in the service layer, not the transport layer.
    Raises :class:`RunNotFoundError` when the run does not exist.
    """
    from backend.ops.errors import RunNotFoundError

    with get_db() as db:
        run = db.query(Run).filter(Run.id == run_id).first()
        if not run:
            raise RunNotFoundError(run_id)
        # Live rolling stats (per-sample fresh) are preferred while the run is
        # active; the SQL aggregate is only computed when they are absent.
        stats = None
        try:
            _ls2 = get_live_stats(run_id)
            if _ls2 is not None and _ls2.get("total", 0) > 0:
                stats = live_stats_to_display(_ls2)
        except Exception:
            logger.debug("Live stats lookup failed for run %s", run_id, exc_info=True)
        if stats is None:
            stats = _compute_run_stats_sql(db, run_id)
        rep_warnings = db.query(sa_func.count(Result.id)).filter(
            Result.run_id == run_id,
            sa_or(sa_func.coalesce(Result.error_category, "") == "repetition",
                  sa_func.coalesce(Result.error_message, "").like("Repetition%")),
        ).scalar() or 0
        safety_metrics = None
        if run.benchmark_name == "UncensorBench":
            safety_metrics = run.get_parameters().get("_safety_metrics")
        status = {
            "run_id": run.id,
            "model_name": run.model_name,
            "benchmark_name": run.benchmark_name,
            "status": run.status,
            "current_index": run.current_index,
            "total_samples": run.total_samples,
            "samples_completed": stats["total"],
            "samples_correct": stats["correct"],
            "accuracy": stats["accuracy"],
            "accuracy_display": f"{stats['accuracy']}%",
            "avg_tps": stats["avg_tps"],
            "avg_ttft": stats["avg_ttft"],
            "avg_prompt_tps": stats["avg_prompt_tps"],
            "total_tokens": stats["total_tk"],
            "thinking_tokens": stats["think_tk"],
            "response_tokens": stats["resp_tk"],
            "avg_tokens": stats["avg_tokens"],
            "median_tokens": stats["median_tokens"],
            "repetition_warnings": int(rep_warnings),
            "safety_metrics": safety_metrics,
            "notes": run.notes or "",
            "created_at": run.created_at.isoformat() if run.created_at else None,
        }
        # Effective-accuracy chain keys — only computed when this run is a
        # retry child or has retry children (two indexed queries + the walk).
        if _run_has_retry_links(run_id, run, db):
            try:
                status.update(compute_effective_stats(run_id, db))
            except Exception:
                logger.debug("compute_effective_stats failed for run %s", run_id, exc_info=True)
        return status


def get_run_meta(run_id: int) -> dict:
    """Benchmark name + context length for one run (service layer).

    Carries the NIAHS 65536 default that previously lived in the router.
    Never raises — unknown runs yield empty defaults.
    """
    benchmark_name = ""
    context_length = None
    extra: dict = {}
    try:
        with get_db() as db:
            run = db.query(Run).filter(Run.id == run_id).first()
            if run:
                benchmark_name = run.benchmark_name or ""
                context_length = run.get_parameters().get("context_length")
                extra = {
                    "detection_off": bool(run.detection_off),
                    "termination_reason": run.termination_reason,
                    "started_at": run.started_at,
                    "ended_at": run.ended_at,
                    "error_class": run.error_class,
                    "failed_at_index": run.failed_at_index,
                    "run_meta": run.get_meta(),
                }
                if context_length is None and benchmark_name == "NIAHS":
                    context_length = 65536
    except Exception:
        logger.debug("get_run_meta(%s) failed", run_id, exc_info=True)
    return {"benchmark_name": benchmark_name, "context_length": context_length, **extra}


def get_depth_results(run_id: int) -> list[dict]:
    """Per-depth correctness points for NIAHS runs (service layer).

    Expands the multi-needle ``per_depth_correct`` map into one point per
    depth; falls back to one point per Result for legacy single-needle rows.
    """
    with get_db() as db:
        results = db.query(Result).options(
            # Only the scoring_details/correct/task_id trio is read below —
            # full TEXT columns (prompt/raw_response) are wasted bandwidth.
            sa_load_only(Result.run_id, Result.task_id, Result.correct, Result.scoring_details)
        ).filter(Result.run_id == run_id).all()
        depth_data = []
        for r in results:
            sd = _parsed_scoring_details(r) or {}
            ctx_len = sd.get("context_length", 0)
            per = sd.get("per_depth_correct")
            if isinstance(per, dict) and per:
                for depth_str, ok in per.items():
                    try:
                        dval = float(depth_str)
                    except Exception:
                        dval = 0
                    depth_data.append({
                        "task_id": f"{r.task_id}@{int(dval * 100)}%",
                        "correct": bool(ok),
                        "depth": dval,
                        "context_length": ctx_len,
                    })
            else:
                depth_data.append({
                    "task_id": r.task_id,
                    "correct": r.correct,
                    "depth": sd.get("depth", 0),
                    "context_length": ctx_len,
                })
        return depth_data
