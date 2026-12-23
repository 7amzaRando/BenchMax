"""Live poll payload and telemetry ring buffer (GET /api/poll, /api/poll/stream).

Split out of ``backend/ops/stats.py``. This module imports stats one-way for
the SQL stats/progress helpers; stats re-exports ``poll`` lazily so
``from backend.ops.stats import poll`` keeps working without an import cycle.
"""

import asyncio
import json
import logging
import time
from typing import Callable

import pandas as pd

from backend.database import Run, get_db

import backend.ops.state as _state
from backend.ops.state import (
    MAX_HISTORY_LEN,
    telemetry_history,
    _EMA_ALPHA,
    _telemetry_lock,
    get_live_stats,
    live_stats_to_display,
)

import backend.ops.stats as _stats
from backend.ops.stats import (
    _anti_loop_for_poll,
    _compute_batch_stats_sql,
    _compute_run_progress,
    _compute_run_stats_sql,
)

logger = logging.getLogger(__name__)

# Mid-run reasoning-budget warning: enough graded samples to be meaningful and
# at least half of them without a final answer.
_NO_ANSWER_NOTICE_MIN = 5
_NO_ANSWER_NOTICE_RATE = 0.5


def _diag_history_enabled() -> bool:
    """Whether the telemetry ring buffer has a consumer.

    Only ``GET /api/diag/telemetry`` reads it, and that endpoint is registered
    only when ``backend.main.ENABLE_DIAG`` is on (default: off). Imported
    lazily to avoid an import cycle; any failure means "off" because the
    buffer is diagnostic-only.
    """
    try:
        from backend.main import ENABLE_DIAG
        return bool(ENABLE_DIAG)
    except Exception:
        return False


def _update_telemetry_history() -> tuple[dict, float, float]:
    """Append a smoothed telemetry sample to the history ring buffer.

    EMA state lives in the module-level `_ema_state` dict so smoothing
    survives across API calls (the previous parameter-passing approach
    discarded the smoothed values on every call, making the EMA inert).

    When the diag endpoint is disabled nothing ever reads the ring buffer or
    the EMA, so both are skipped (the raw metrics are still returned).
    """
    # Read through the stats module binding so existing patch paths
    # (backend.ops.stats.get_system_metrics) keep working unchanged.
    metrics = _stats.get_system_metrics()
    raw_cpu = metrics.get("cpu_percent", 0.0)
    raw_gpu = metrics.get("gpu_load", 0.0)
    if not _diag_history_enabled():
        return metrics, raw_cpu, raw_gpu
    # Single lock acquisition (threading.Lock is NOT re-entrant): the ring
    # cap is done inline rather than via a helper taking this same lock,
    # which would deadlock here.
    with _telemetry_lock:
        prev_cpu = _state._ema_state["cpu"]
        prev_gpu = _state._ema_state["gpu"]
        smooth_cpu = prev_cpu + _EMA_ALPHA * (raw_cpu - prev_cpu) if prev_cpu else raw_cpu
        smooth_gpu = prev_gpu + _EMA_ALPHA * (raw_gpu - prev_gpu) if prev_gpu else raw_gpu
        _state._ema_state["cpu"] = smooth_cpu
        _state._ema_state["gpu"] = smooth_gpu
        telemetry_history.append({
            "timestamp": time.time(),
            "cpu_percent": smooth_cpu,
            "ram_used_gb": metrics.get("ram_used_gb", 0.0),
            "ram_total_gb": metrics.get("ram_total_gb", 0.0),
            "gpu_load": smooth_gpu,
            "vram_used_mb": metrics.get("vram_used_mb", 0.0),
            "vram_total_mb": metrics.get("vram_total_mb", 0.0),
        })
        overflow = len(telemetry_history) - MAX_HISTORY_LEN
        if overflow > 0:
            del telemetry_history[:overflow]
    return metrics, smooth_cpu, smooth_gpu


def build_poll_payload(result: dict):
    """Shape a ``poll()`` result dict into the ``GET /api/poll`` response.

    Single builder shared by ``GET /api/poll`` and ``GET /api/poll/stream``
    so the two payloads cannot drift (previously constructed inline twice).
    Kept here (not in api.py) so both router handlers share one shape;
    DataFrame conversion is inlined to avoid an api↔operations import cycle.
    """
    batch_df = result.get("batch_summary_df")
    if batch_df is None or (hasattr(batch_df, "empty") and batch_df.empty):
        batch_summary = []
    else:
        batch_summary = batch_df.to_dict(orient="records")

    metrics = result["metrics"]
    return {
        "telemetry": {
            "cpu_percent": metrics["cpu_percent"],
            "ram_used_gb": metrics["ram_used_gb"],
            "ram_total_gb": metrics["ram_total_gb"],
            "ram_percent": metrics["ram_percent"],
            "gpu_available": metrics["gpu_available"],
            "gpu_name": metrics["gpu_name"],
            "gpu_load": metrics["gpu_load"],
            "vram_total_mb": metrics["vram_total_mb"],
            "vram_used_mb": metrics["vram_used_mb"],
            "vram_percent": metrics["vram_percent"],
        },
        "run_progress": {
            "progress": result["prog_val"],
            "status_md": result["status_md"],
            # Structured status so UI code never has to regex-parse status_md.
            "status": result.get("status", ""),
            "active_task": result["active_task"],
            "avg_tps": result["avg_tps"],
            "avg_ttft": result["avg_ttft"],
            "accuracy": result["accuracy"],
            "token_stats": result["token_stats"],
            "eta": result.get("run_eta_str", ""),
            "eta_seconds": result.get("run_eta_seconds"),
            "current": result.get("current"),
            "total": result.get("total"),
            "no_answer": result.get("no_answer", 0),
            "reasoning_notice": result.get("reasoning_notice"),
        },
        "batch_progress": {
            "progress": result["batch_prog_val"],
            "status_md": result["batch_status_md"],
            "eta": result["batch_eta_str"],
            "summary": batch_summary,
            "batch_id": result["batch_id_val"],
            "completed": result["batch_done"],
            "total": result["batch_total"],
            "current_benchmark": result["batch_current_name"],
        },
        "active_run_override": result["active_run_override"],
        "live_turn": result.get("live_turn"),
        "active_runs": result.get("active_runs", []),
        "resume_queue": result.get("resume_queue", []),
        "anti_loop": result.get("anti_loop", {"rejected": 0, "tokens_saved": 0, "time_saved_s": 0.0}),
        "docker_notice": result.get("docker_notice"),
        "docker_wait": result.get("docker_wait"),
    }


def poll_event_stream(
    active_run_id: int | None,
    *,
    poll_fn: Callable[[int | None], dict],
    build_payload_fn: Callable[[dict], dict],
    serialize_fn: Callable[[dict], dict] = lambda payload: payload,
    interval_sec: float = 3.0,
):
    """Yield the ``GET /api/poll/stream`` SSE frames (retry hint + 3s updates).

    The router injects ``poll``, ``build_poll_payload`` and
    ``sanitize_for_json``: this module must not import the API layer (which
    imports poll itself), and keeping the functions as arguments preserves the
    router-level patch targets the stream tests rely on.
    """

    async def gen():
        yield "retry: 3000\n\n"
        while True:
            try:
                result = await asyncio.to_thread(poll_fn, active_run_id)
                payload = build_payload_fn(result)
                # Match GET /api/poll: NaN/Inf from external telemetry must
                # become 0.0 before serialization (allow_nan=False rejects them).
                data = json.dumps(serialize_fn(payload), allow_nan=False)
                yield f"data: {data}\n\n"
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("poll/stream iteration failed")
                yield 'event: error\ndata: {"error":"poll failed"}\n\n'
            await asyncio.sleep(interval_sec)

    return gen()


def poll(active_run_id: int | None = None) -> dict:
    """Returns telemetry + run_progress + batch_progress. GPU/PowerShell telemetry cached with 2s TTL; CPU/RAM always fresh. When a batch run completes and another is PENDING, fires active_run_override to show its live progress."""
    metrics, _, _ = _update_telemetry_history()

    # Single run-progress block shared by the active run and the batch
    # override (previously unpacked twice with nine near-identical lines).
    run_prog = {
        "prog_val": 0.0, "status_md": "", "status": "", "active_task": "",
        "avg_tps": 0.0, "avg_ttft": 0.0, "accuracy": "", "token_stats": "",
        "run_eta_str": "", "run_eta_seconds": None,
        "anti_loop": {"rejected": 0, "tokens_saved": 0, "time_saved_s": 0.0},
        "docker_wait": None,
        "no_answer": 0,
        "reasoning_notice": None,
    }

    def _apply_run(run, db) -> None:
        # Live rolling stats are fresher than the DB aggregate; only pay for
        # the SQL aggregate when the run has no live stats (legacy/terminal).
        stats = None
        try:
            _ls = get_live_stats(run.id)
            if _ls is not None and _ls.get("total", 0) > 0:
                stats = live_stats_to_display(_ls)
        except Exception:
            # A malformed live-stats snapshot must not break the poll, but it
            # is a bug worth seeing in the log before falling back to SQL.
            logger.debug("live stats unavailable for run %s — falling back to SQL",
                         run.id, exc_info=True)
            stats = None
        if stats is None:
            stats = _compute_run_stats_sql(db, run.id)
        rp = _compute_run_progress(run, stats=stats)
        run_prog.update({
            "prog_val": rp["prog_val"], "status_md": rp["status_md"],
            "status": rp.get("status", ""),
            "active_task": rp["active_task"], "avg_tps": rp["avg_tps"],
            "avg_ttft": rp["avg_ttft"], "accuracy": rp["accuracy"],
            "token_stats": rp["token_stats"], "run_eta_str": rp.get("eta", ""),
            "run_eta_seconds": rp.get("eta_seconds"),
            # Structured sample counts for the global run strip (it used to
            # read rp.current/rp.total, which were never forwarded).
            "current": rp.get("current"), "total": rp.get("total"),
        })
        run_prog["anti_loop"] = _anti_loop_for_poll(run, db)
        # Reasoning-budget signal: many samples with no final answer usually
        # means the model spent the whole max_tokens budget thinking. Warn
        # mid-run instead of leaving it to a TROUBLESHOOTING row after the fact.
        total_na = int(stats.get("total") or 0)
        na = int(stats.get("no_answer") or 0)
        run_prog["no_answer"] = na
        notice = None
        if total_na >= _NO_ANSWER_NOTICE_MIN and na / total_na >= _NO_ANSWER_NOTICE_RATE:
            p = run.get_parameters() or {}
            budget = p.get("max_completion_tokens") or p.get("max_tokens")
            notice = {
                "run_id": run.id,
                "no_answer": na,
                "total": total_na,
                "rate": round(na / total_na, 3),
                "max_tokens": budget,
                "auto_pause": bool(p.get("pause_on_no_answer")),
                "message": (
                    f"{na} of {total_na} samples produced no final answer - the model "
                    f"is likely running out of budget mid-thinking"
                    + (f" (max tokens: {budget})" if budget else "")
                    + ". Raise the token budget or retry the no-answer samples."
                ),
            }
        run_prog["reasoning_notice"] = notice
        # Mid-run Docker-loss wait: surface it in the structured payload and
        # in the status line the UI already renders, so the pause is visible.
        docker_wait = _state.get_docker_wait(run.id)
        run_prog["docker_wait"] = docker_wait
        if docker_wait:
            msg = docker_wait.get("message", "Waiting for Docker")
            run_prog["status_md"] = f"{run_prog['status_md']} · {msg}" if run_prog["status_md"] else msg

    batch_prog_val = 0.0
    batch_status_md = ""
    batch_eta_str = ""
    batch_summary_df = pd.DataFrame()
    batch_id_val = ""
    batch_done = 0
    batch_total = 0
    batch_current_name = ""
    active_run_override = None
    active_runs: list[dict] = []
    docker_notice = None
    bid, bst = _state.get_active_batch()

    # Resume-queue snapshot — queued resumes are intentionally invisible in run
    # history, so the poll payload is the one place the UI can show them (with a
    # cancel affordance) without a separate fetch. The in-memory mirror is
    # checked first: it is empty on the common tick, so list_queued_resumes()
    # (which opens the persisted queue in the DB) only runs when something is
    # actually queued. Read BEFORE the session below so the queue lock is never
    # taken while holding a DB connection (lock order: queue locks -> DB).
    resume_queue: list[dict] = []
    try:
        with _state._resume_queue_lock:
            queued = bool(_state._resume_queue)
        if queued:
            from backend.ops.lifecycle import list_queued_resumes
            resume_queue = list_queued_resumes()
    except Exception:
        logger.debug("resume-queue snapshot failed", exc_info=True)

    # Use a single DB session for all queries
    with get_db() as db:
        if active_run_id:
            run = db.query(Run).filter(Run.id == active_run_id).first()
            if run:
                _apply_run(run, db)

        if bid:
            batch_id_val = bid
            runs = db.query(Run).filter(Run.batch_id == bid).order_by(Run.id).all()
            if runs:
                batch_total = len(runs)
                batch_done = sum(1 for r in runs if r.status in ("COMPLETED", "FAILED", "HALTED"))
                batch_prog_val = batch_done / batch_total if batch_total > 0 else 0
                running_names = [r.benchmark_name for r in runs if r.status == "RUNNING"]
                batch_current_name = running_names[0] if running_names else (runs[-1].benchmark_name if runs else "")
                batch_status_md = f"Batch: {batch_done}/{batch_total} — Current: {batch_current_name}"

                if bst and batch_done > 0:
                    total_done_samples = sum(r.current_index or 0 for r in runs if r.status in ("COMPLETED", "FAILED"))
                    # HALTED members will never make progress — don't count
                    # their samples as "remaining" or the ETA never converges.
                    total_remaining = sum((r.total_samples or 1) - (r.current_index or 0) for r in runs if r.status not in ("COMPLETED", "FAILED", "HALTED"))
                    if total_done_samples > 0 and total_remaining > 0:
                        elapsed = time.time() - bst
                        avg = elapsed / total_done_samples
                        est = int(avg * total_remaining)
                        batch_eta_str = f"{est // 60}m{est % 60}s" if est > 60 else f"~{est}s"

                rows = []
                batch_run_ids = [r.id for r in runs]
                batch_stats = _compute_batch_stats_sql(db, batch_run_ids)
                for r in runs:
                    stats = batch_stats[r.id]
                    if r.status == "RUNNING":
                        _ls = get_live_stats(r.id)
                        if _ls is not None and _ls.get("total", 0) > 0:
                            stats = live_stats_to_display(_ls)
                    rows.append(_stats._batch_summary_row(r, stats))
                batch_summary_df = pd.DataFrame(rows) if rows else pd.DataFrame()

            # active_run_override: if active run is done but batch continues
            if active_run_id:
                orig_run = db.query(Run).filter(Run.id == active_run_id).first()
                if orig_run and orig_run.status in ("COMPLETED", "FAILED", "HALTED"):
                    running = db.query(Run).filter(
                        Run.batch_id == bid, Run.status == "RUNNING"
                    ).order_by(Run.id).first()
                    if running:
                        _apply_run(running, db)
                        active_run_override = running.id
                    else:
                        active_run_override = None
                else:
                    active_run_override = None
            else:
                active_run_override = None

        try:
            for r in db.query(Run).filter(
                Run.status.in_(["RUNNING", "PAUSED"])
            ).order_by(Run.id.desc()).limit(10).all():
                active_runs.append({
                    "run_id": r.id,
                    "model_name": r.model_name,
                    "benchmark_name": r.benchmark_name,
                    "status": r.status,
                    "batch_id": r.batch_id,
                    "current_index": r.current_index or 0,
                    "total_samples": r.total_samples or 0,
                })
        except Exception:
            active_runs = []
        # Latest Docker-aborted run: the UI turns this into a dismissible
        # popup explaining why a benchmark stopped. Dismissal is per run id
        # on the client, so the same notice never nags twice.
        try:
            aborted = (db.query(Run)
                       .filter(Run.termination_reason == "docker_unavailable")
                       .order_by(Run.id.desc())
                       .first())
            if aborted is not None:
                docker_notice = {
                    "run_id": aborted.id,
                    "benchmark": aborted.benchmark_name,
                    "model": aborted.model_name,
                    "message": (
                        f"Run #{aborted.id} ({aborted.benchmark_name}) was stopped because "
                        f"Docker is unavailable. Start Docker Desktop, then retry the "
                        f"skipped samples from History."
                    ),
                    "at": aborted.ended_at.isoformat() if aborted.ended_at else None,
                }
        except Exception:
            logger.debug("docker notice snapshot failed", exc_info=True)
            docker_notice = None

    # Live multi-turn progress (if any multi-turn benchmark is currently running)
    live_turn = None
    try:
        from backend.benchmarks.multi_turn_base import get_live_turn_state
        lt = get_live_turn_state(active_run_id)
        if lt and lt.get("turn") and (time.time() - lt.get("ts", 0) < 30):
            live_turn = lt
    except Exception:
        logger.debug("live turn-state snapshot failed for run %s", active_run_id, exc_info=True)

    # NOTE: history/recent-runs were previously (re)loaded here on every poll
    # tick and then discarded by the API layer — a huge amount of full-text
    # Result loading per request. The frontend fetches /api/runs separately,
    # so this is intentionally removed. Poll now only serves telemetry,
    # run progress, and batch progress.

    return {
        **run_prog,
        "batch_prog_val": batch_prog_val, "batch_status_md": batch_status_md,
        "batch_eta_str": batch_eta_str, "batch_summary_df": batch_summary_df,
        "batch_id_val": batch_id_val, "batch_done": batch_done, "batch_total": batch_total,
        "batch_current_name": batch_current_name, "active_run_override": active_run_override,
        "metrics": metrics,
        "live_turn": live_turn,
        "active_runs": active_runs,
        "resume_queue": resume_queue,
        "docker_notice": docker_notice,
    }
