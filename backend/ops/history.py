"""History/detail/leaderboard/comparison reads and bulk deletes.

Renamed from ``backend/ops/reads.py`` (the module also owns deletes and bulk
operations, so "reads" no longer described it). ``backend/ops/reads.py``
remains as a re-export shim for existing importers.

The list/detail readers return small typed results (``HistoryPage``,
``RunDetails``) instead of hiding metadata in ``pandas.DataFrame.attrs``.
The frames inside stay DataFrames because exports and the History table
consume DataFrame operations (``empty``/``iterrows``/``merge``) directly.
"""

import json
import logging

from typing import NamedTuple

import pandas as pd
from sqlalchemy import func as sa_func
from sqlalchemy.orm import joinedload, load_only as sa_load_only

from backend.config import AGGREGATE_TASK_IDS
from backend.database import Run, Result, get_db
from backend.observability import SCORER_REV
from backend.ops.json_fields import parse_json_dict

from backend.ops.state import (  # noqa: E402
    _halt_events,
    _halt_events_lock,
    _active_threads,
    _active_threads_lock,
    _pause_events,
    _pause_events_lock,
    _resume_queue,
    _resume_queue_lock,
    clear_active_batch,
    clear_all_live_progress,
    clear_all_live_stats,
    clear_live_progress,
    clear_live_stats,
)

from backend.ops.stats import (
    _accuracy_pct, _add_scoring_columns, _backfill_category_map, _build_aggregated_token_chart,
    _build_batch_latency_chart, _build_per_category_chart, _build_tps_histogram,
    _build_ttft_histogram, _compute_batch_stats_sql, _compute_result_stats,
    _result_views,
    _stored_result_category,
)

logger = logging.getLogger(__name__)


class HistoryPage(NamedTuple):
    """Typed result of :func:`load_history`.

    ``runs`` keeps the historical per-run DataFrame (the UI/export columns)
    and ``total`` is the unpaginated run count. A NamedTuple (not a bare
    DataFrame) so callers read ``page.total`` instead of guessing tuple order,
    while existing ``df, total = load_history()`` unpacking keeps working.
    """

    runs: pd.DataFrame
    total: int


class RunDetails(NamedTuple):
    """Typed result of :func:`load_run_details`.

    Field order preserves the historical seven-value tuple contract (callers
    unpack ``summary, samples, failed, ...``); ``total_samples`` is the
    unpaginated sample count that used to be smuggled through
    ``samples.attrs["total_samples"]``.
    """

    summary: str
    samples: pd.DataFrame
    failed_tasks: list
    token_chart: pd.DataFrame
    ttft_histogram: pd.DataFrame
    tps_histogram: pd.DataFrame
    category_chart: pd.DataFrame
    total_samples: int



def _quiesce_runs(ids, timeout: float = 10.0) -> None:
    """Halt-signal benchmark threads and wait (bounded) for them to exit.

    Deleting a run's rows while its thread is still writing can violate the
    foreign key or resurrect deleted state. Best effort: a thread stuck in a
    long generation must not block deletion forever.
    """
    import time
    with _halt_events_lock:
        for rid in (ids if ids is not None else list(_halt_events)):
            ev = _halt_events.get(rid)
            if ev is not None:
                ev.set()
    with _pause_events_lock:
        for rid in (ids if ids is not None else list(_pause_events)):
            ev = _pause_events.get(rid)
            if ev is not None:
                ev.set()  # release a paused run so it can observe the halt
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with _active_threads_lock:
            alive = [
                t for rid, t in _active_threads.items()
                if (ids is None or rid in ids) and getattr(t, "is_alive", lambda: False)()
            ]
        if not alive:
            return
        time.sleep(0.25)


def _meta_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _meta_itl_p95(sample_meta) -> float | None:
    itl = _meta_dict(_meta_dict(sample_meta).get("itl"))
    value = itl.get("itl_p95_ms")
    try:
        return round(float(value), 3) if value is not None else None
    except (TypeError, ValueError):
        return None


def _meta_kb(sample_meta) -> float:
    value = _meta_dict(sample_meta).get("bytes_received") or 0
    try:
        return round(float(value) / 1024, 1)
    except (TypeError, ValueError):
        return 0.0


def load_history(offset: int = 0, limit: int = 0,
                 run_ids: list[int] | None = None) -> HistoryPage:
    """Load run history with aggregated statistics per run.

    Returns a DataFrame with columns: Run ID, Model, Benchmark, Status, Progress,
    Correct, Total, Accuracy, Needles (+Raw), Avg TPS, Avg TTFT, Avg Prompt TPS,
    Avg Tokens, Median Tokens, Total Tokens, Thinking Tokens, Response Tokens, Context Length
    (+Raw, K), Temperature, Max Tokens, System Prompt, Quick Test,
    Repetition Detection Off, API URL, Duration, Batch, Notes, Created.
    Supports pagination via offset/limit parameters.

    Args:
        offset: Number of runs to skip (for pagination).
        limit: Maximum runs to return (0 = all).
        run_ids: Optional id filter applied in SQL (selected-run export must
            not aggregate the whole history to keep a few ids).

    Returns:
        HistoryPage: ``runs`` (per-run DataFrame) + ``total`` (unpaginated count).
    """
    with get_db() as db:
        # PENDING runs were previously hidden from History, making an
        # in-flight or interrupted retry pass indistinguishable from
        # "deleted". Show them with a PENDING badge; a stale PENDING row is
        # flipped to PAUSED at startup by the main.py sweep.
        if run_ids is not None:
            base = db.query(Run).filter(Run.id.in_(run_ids))
            total = base.count()
        else:
            base = db.query(Run)
            total = db.query(sa_func.count(Run.id)).scalar()
        base = base.order_by(Run.id.desc())
        # ``limit=0`` means unlimited (the historical default). An offset is
        # still honored on its own so callers can page without a page size.
        query = base
        if offset > 0:
            query = query.offset(offset)
        if limit > 0:
            query = query.limit(limit)
        runs = query.all()
        run_ids = [r.id for r in runs]
        batch_stats = _compute_batch_stats_sql(db, run_ids) if run_ids else {}
        # Precompute per-needle stats for NIAHS (5 needles × 3 samples = 15 expanded points)
        needle_stats: dict[int, tuple[int, int]] = {}
        niahs_ids = [r.id for r in runs if r.benchmark_name == "NIAHS"]
        if niahs_ids:
            try:
                niahs_results = db.query(Result).options(
                    sa_load_only(Result.run_id, Result.correct, Result.scoring_details)
                ).filter(Result.run_id.in_(niahs_ids)).all()
                tmp: dict[int, list[int]] = {rid: [0, 0] for rid in niahs_ids}
                for res in niahs_results:
                    sd = None
                    if res.scoring_details:
                        try:
                            sd = json.loads(res.scoring_details)
                        except Exception:
                            sd = None
                    if isinstance(sd, dict):
                        per = sd.get("per_depth_correct")
                        if isinstance(per, dict) and per:
                            tmp[res.run_id][0] += sum(1 for v in per.values() if v)
                            tmp[res.run_id][1] += len(per)
                        elif "depth" in sd:
                            tmp[res.run_id][1] += 1
                            if res.correct:
                                tmp[res.run_id][0] += 1
                for rid, (c, t) in tmp.items():
                    if t:
                        needle_stats[rid] = (c, t)
            except Exception as e:
                logger.warning(f"Failed to compute NIAHS needle stats: {e}")
        rows = []
        for r in runs:
            stats = batch_stats.get(r.id, {"total": 0, "correct": 0, "avg_tps": 0, "avg_ttft": 0, "avg_prompt_tps": 0, "total_tk": 0, "avg_tokens": 0, "median_tokens": 0.0, "accuracy": 0})
            n = stats["total"]
            ok = stats["correct"]
            total_tk = stats["total_tk"]
            avg_tokens = stats["avg_tokens"]
            median_tokens = stats.get("median_tokens", 0.0)
            duration_str = "—"
            # Ended - started, never updated_at: notes/resume edits bump
            # updated_at and would inflate an old run's duration by days.
            # A missing ended_at means unknown, not "now".
            if r.status in ("COMPLETED", "FAILED", "HALTED"):
                start = r.started_at or r.created_at
                end = r.ended_at
                if start and end:
                    diff_sec = int((end - start).total_seconds())
                    if diff_sec >= 60:
                        duration_str = f"{diff_sec // 60}m {diff_sec % 60}s"
                    else:
                        duration_str = f"{diff_sec}s"
            elif r.status in ("RUNNING", "PAUSED"):
                duration_str = "In Progress"

            display_status = r.status
            if display_status == "FAILED":
                display_status = "ERROR"

            params_dict = r.get_parameters()
            run_meta = r.get_meta()
            # Effective scoring revision: a rescore supersedes the original.
            scoring_rev = (run_meta.get("last_rescore_scorer_rev")
                           or run_meta.get("scorer_rev") or "")
            ctx_len_val = params_dict.get("context_length")
            # Fallback for old NIAHS runs created before context_length was stored
            if ctx_len_val is None and r.benchmark_name == "NIAHS":
                ctx_len_val = 65536
            if ctx_len_val is not None:
                try:
                    ctx_int = int(ctx_len_val)
                    ctx_str = f"{ctx_int:,}"
                    ctx_k = f"{ctx_int // 1024}K" if ctx_int >= 1024 else str(ctx_int)
                except Exception:
                    ctx_str = str(ctx_len_val)
                    ctx_k = ctx_str
            else:
                ctx_str = "—"
                ctx_k = "—"
                ctx_len_val = None

            # NIAHS per-needle breakdown (e.g. 14/15 needles vs 2/3 strict samples)
            needle_disp = "—"
            needle_raw = ""
            if r.id in needle_stats:
                nc, nt = needle_stats[r.id]
                pct = _accuracy_pct(nc, nt)
                needle_disp = f"{nc}/{nt} ({pct}%)"
                needle_raw = f"{nc}/{nt}"

            rows.append({
                "Run ID": r.id,
                "Model": r.model_name,
                "Benchmark": r.benchmark_name,
                "Status": display_status,
                "Progress": f"{r.current_index}/{r.total_samples}",
                "Correct": ok,
                "Total": n,
                "Accuracy": f"{_accuracy_pct(ok, n)}%" if n else "0%",
                "Needles": needle_disp,
                "Needles Raw": needle_raw,
                "Avg TPS": stats["avg_tps"],
                "Avg TTFT": stats["avg_ttft"],
                "Avg Prompt TPS": stats["avg_prompt_tps"],
                "Avg Tokens": avg_tokens,
                "Median Tokens": median_tokens,
                "Total Tokens": total_tk,
                "Thinking Tokens": stats.get("think_tk", 0),
                "Response Tokens": stats.get("resp_tk", 0),
                "Context Length": ctx_str,
                "Context Length Raw": ctx_len_val if ctx_len_val is not None else "",
                "Context K": ctx_k,
                "Temperature": params_dict.get("temperature", ""),
                "Max Tokens": params_dict.get("max_completion_tokens", params_dict.get("max_tokens", "")),
                "System Prompt": params_dict.get("system_prompt") or "",
                "Quick Test": params_dict.get("quick_test", ""),
                "Repetition Detection Off": params_dict.get("disable_repetition_detection", ""),
                "Detection Off": bool(r.detection_off),
                "Queued At": r.queued_at,
                "Started At": r.started_at,
                "Ended At": r.ended_at,
                "Termination Reason": r.termination_reason or "",
                "Failed At Index": r.failed_at_index,
                "Error Class": r.error_class or "",
                "Dataset SHA256": run_meta.get("dataset_sha256") or "",
                "App Version": run_meta.get("app_version") or "",
                "Scoring Rev": scoring_rev,
                "Scoring Stale": bool(scoring_rev and scoring_rev != SCORER_REV),
                "API URL": params_dict.get("api_url", ""),
                "Duration": duration_str,
                "Batch": r.batch_id or "",
                "Retry Of": params_dict.get("retry_of"),
                "Retry Count": params_dict.get("retry_count") or 0,
                "Anti-loop Rejected": (params_dict.get("anti_loop") or {}).get("rejected", 0) if isinstance(params_dict.get("anti_loop"), dict) else 0,
                "Anti-loop Tokens Saved": (params_dict.get("anti_loop") or {}).get("tokens_saved", 0) if isinstance(params_dict.get("anti_loop"), dict) else 0,
                "Anti-loop Time Saved S": (params_dict.get("anti_loop") or {}).get("time_saved_s", 0) if isinstance(params_dict.get("anti_loop"), dict) else 0,
                "Notes": r.notes or "",
                "Created": r.created_at.strftime("%Y-%m-%d %H:%M") if r.created_at else "",
            })
        return HistoryPage(pd.DataFrame(rows) if rows else pd.DataFrame(), total)


def load_run_details(
    run_id_str: str, offset: int = 0, limit: int = 0,
) -> RunDetails:
    """Loads Run + all Results via joinedload, computes summary metrics (avg_tps, ttft, accuracy, token breakdown) and chart data (per-category, token, histograms). Accuracy = correct/total with 0-division guard.

    ``offset``/``limit`` page the per-sample table only — the summary,
    failure list and every chart are still computed from the full result set
    (otherwise a single page would distort accuracy and histograms).
    ``limit=0`` returns all remaining samples, preserving the old behavior.
    The unpaginated sample count is the explicit ``total_samples`` field of
    the returned :class:`RunDetails`.
    """
    with get_db() as db:
        try:
            run_id = int(run_id_str)
            # load_only (method form): the per-sample table/charts never
            # touch the big TEXT columns (prompt/raw_response/extracted_code).
            # Skipping them keeps 10k-sample runs from loading hundreds of
            # MB into memory just to slice the sample table at the API layer.
            run = db.query(Run).options(joinedload(Run.results).load_only(
                Result.id, Result.run_id, Result.task_id, Result.correct,
                Result.error_message, Result.tps, Result.ttft,
                Result.thinking_tokens, Result.response_tokens, Result.prompt_tokens,
                Result.scoring_details, Result.finish_reason, Result.error_category,
                Result.attempt_index, Result.retried_task_ids,
                # sample_meta_json is deliberately NOT eager-loaded: it averages
                # ~7.7KB/row and the table only shows two derived numbers for
                # the visible page, which are read lazily below.
            )).filter(Run.id == run_id).first()
            if not run:
                return RunDetails("Run not found.", pd.DataFrame(), [], pd.DataFrame(),
                                  pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), 0)

            results = run.results
            # Build the typed per-row view once: scoring_details is parsed
            # exactly once per row, shared by stats/histograms/charts/table.
            views = _result_views(results, include_sample_meta=False)
            stats = _compute_result_stats(views)
            n = stats["total"]
            ok = stats["correct"]
            tps_vals = stats["tps_vals"]
            ttft_vals = stats["ttft_vals"]
            total_tk = stats["total_tk"]
            think_tk = stats["think_tk"]
            resp_tk = stats["resp_tk"]

            params_dict = run.get_parameters()
            ctx_len_val = params_dict.get("context_length")
            if ctx_len_val is None and run.benchmark_name == "NIAHS":
                # legacy fallback
                ctx_len_val = 65536
            ctx_line = ""
            if ctx_len_val is not None:
                try:
                    ctx_int = int(ctx_len_val)
                    ctx_line = f"Context Length: {ctx_int:,} tokens ({ctx_int // 1024}K)  \n"
                except Exception:
                    ctx_line = f"Context Length: {ctx_len_val}  \n"
            elif run.benchmark_name == "NIAHS":
                ctx_line = "Context Length: 65,536 tokens (64K)  \n"

            # For NIAHS, compute per-needle (expanded 5×3=15) accuracy in addition to strict sample accuracy.
            needle_line = ""
            if run.benchmark_name == "NIAHS" and views:
                total_needles = 0
                correct_needles = 0
                for v in views:
                    sd = v["scoring_details"]
                    if isinstance(sd, dict):
                        per = sd.get("per_depth_correct")
                        if isinstance(per, dict) and per:
                            total_needles += len(per)
                            correct_needles += sum(1 for depth_ok in per.values() if depth_ok)
                        elif "depth" in sd:
                            # legacy single-needle
                            total_needles += 1
                            if v["correct"]:
                                correct_needles += 1
                if total_needles:
                    per_needle_pct = _accuracy_pct(correct_needles, total_needles)
                    needle_line = f"Needle Accuracy: {correct_needles}/{total_needles} ({per_needle_pct}%) — strict {ok}/{n} samples ({_accuracy_pct(ok, n)}%)  \n"
                    # Also enrich history stats: if user misses 1 of 5 in 1 of 3 samples,
                    # strict = 2/3 (66.7%), needle = 14/15 (93.3%). Both shown.

            # Plain text, not markdown: the History detail pane renders this
            # summary as a text node, so ** and ` would print literally.
            summary = (
                f"Run {run.id} — {run.benchmark_name}  \n"
                f"Model: {run.model_name}  \n"
                f"Status: {run.status}  |  "
                f"Accuracy: {ok}/{n} ({_accuracy_pct(ok, n)}%)  \n"
                f"{ctx_line}"
                f"{needle_line}"
                f"Avg TPS: {round(sum(tps_vals)/len(tps_vals), 1) if tps_vals else 0}  |  "
                f"Avg TTFT: {round(sum(ttft_vals)/len(ttft_vals), 3) if ttft_vals else 0}s  \n"
                f"Total Tokens: {total_tk}  "
                f"(Thinking: {round(think_tk / (think_tk + resp_tk) * 100, 1) if (think_tk + resp_tk) else 0}%, "
                f"Response: {round(resp_tk / (think_tk + resp_tk) * 100, 1) if (think_tk + resp_tk) else 0}%)  \n"
                f"Created: {run.created_at.strftime('%Y-%m-%d %H:%M:%S') if run.created_at else 'N/A'}"
            )

            rows = []
            failed_tasks = []
            # Old runs predate per-question category tracking — backfill from
            # the dataset so charts/table group correctly (e.g. LiveCodeBench
            # easy/medium/hard). Skipped when every result already has one.
            cat_backfill: dict[str, str] = {}
            try:
                if any(_stored_result_category(v) is None for v in views):
                    cat_backfill = _backfill_category_map(
                        run.benchmark_name, db, [v["task_id"] for v in views]
                    )
            except Exception:
                logger.debug("Category backfill failed for run %s", run.id, exc_info=True)
            for v in views:
                # Aggregate BMS rollup rows are not graded samples — hide them
                # from the table (they stay out of stats for the same reason).
                if v["task_id"] in AGGREGATE_TASK_IDS:
                    continue
                row = {
                    "ID": v["id"],
                    "Task": v["task_id"],
                    "Correct": "✅" if v["correct"] else "❌",
                    "TPS": round(v["tps"], 1) if v["tps"] else 0,
                    "TTFT (s)": round(v["ttft"], 3) if v["ttft"] else 0,
                    "Tokens": (v["thinking_tokens"] or 0) + (v["response_tokens"] or 0),
                    "Thinking": v["thinking_tokens"],
                    "Response": v["response_tokens"],
                    "Error": (v["error_message"] or "")[:80] if v["error_message"] else "",
                    "Finish Reason": v.get("finish_reason") or "",
                    "Error Category": v.get("error_category") or "",
                    "Attempt": v.get("attempt_index") or 0,
                    "ITL p95 (ms)": _meta_itl_p95(v.get("sample_meta")),
                    "Transport KB": _meta_kb(v.get("sample_meta")),
                }
                row = _add_scoring_columns(row, v)
                if "category" not in row and v["task_id"] in cat_backfill:
                    row["category"] = cat_backfill[v["task_id"]]
                rows.append(row)
                if not v["correct"] and v["task_id"] not in AGGREGATE_TASK_IDS:
                    failed_tasks.append(v["task_id"])

            total_samples = len(rows)
            paged_rows = rows[offset:] if limit <= 0 else rows[offset:offset + limit]
            # sample_meta_json was not eager-loaded (see the joinedload above).
            # Read it back for the visible page only and fill the two derived
            # table columns; other pages never pay for the blob.
            if paged_rows:
                page_ids = [row["ID"] for row in paged_rows if row.get("ID") is not None]
                meta_by_id: dict[int, dict] = {}
                if page_ids:
                    try:
                        for rid, raw_meta in db.query(Result.id, Result.sample_meta_json).filter(
                                Result.id.in_(page_ids)).all():
                            meta_by_id[rid] = parse_json_dict(raw_meta)
                    except Exception:
                        logger.debug("sample-meta page read failed for run %s", run.id, exc_info=True)
                for row in paged_rows:
                    meta = meta_by_id.get(row.get("ID"))
                    row["ITL p95 (ms)"] = _meta_itl_p95(meta)
                    row["Transport KB"] = _meta_kb(meta)
            samples_df = pd.DataFrame(paged_rows) if paged_rows else pd.DataFrame()
            token_df = _build_aggregated_token_chart(views)
            ttft_hist = _build_ttft_histogram(views, stats=stats)
            tps_hist = _build_tps_histogram(views, stats=stats)
            cat_chart = _build_per_category_chart(views, run.benchmark_name, backfill=cat_backfill)

            return RunDetails(summary, samples_df, failed_tasks, token_df,
                              ttft_hist, tps_hist, cat_chart, total_samples)
        except Exception as e:
            logger.error(f"load_run_details error: {e}", exc_info=True)
            return RunDetails(f"Error: {e}", pd.DataFrame(), [], pd.DataFrame(),
                              pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), 0)


def load_batch_summary(batch_id_str: str) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Load aggregated results for a batch of runs.

    Args:
        batch_id_str: The batch UUID string.

    Returns:
        Tuple of (summary_df, chart_df, latency_chart_df) — summary per benchmark,
        accuracy chart data, and latency/token chart data.
    """
    with get_db() as db:
        runs = db.query(Run).options(
            joinedload(Run.results).load_only(
                Result.task_id, Result.correct, Result.tps, Result.ttft,
                Result.thinking_tokens, Result.response_tokens, Result.prompt_tokens,
                Result.scoring_details,
            )
        ).filter(Run.batch_id == batch_id_str).order_by(Run.id).all()
        summary_rows = []
        chart_rows = []
        for r in runs:
            stats = _compute_result_stats(r.results)
            summary_rows.append({
                "Run ID": r.id,
                "Benchmark": r.benchmark_name,
                "Status": r.status,
                "Correct": stats["correct"],
                "Total": stats["total"],
                "Accuracy": f"{stats['accuracy']}%" if stats["total"] else "0%",
                "Avg TPS": stats["avg_tps"],
                "Avg TTFT": f"{stats['avg_ttft']}s" if stats["avg_ttft"] else "0s",
                "Total Tokens": stats["total_tk"],
            })
            chart_rows.append({
                "Benchmark": r.benchmark_name,
                "Status": r.status,
            })
        summary_df = pd.DataFrame(summary_rows) if summary_rows else pd.DataFrame()
        chart_df = pd.DataFrame(chart_rows) if chart_rows else pd.DataFrame()
        latency_df = _build_batch_latency_chart(runs)
    return summary_df, chart_df, latency_df


def load_leaderboard() -> pd.DataFrame:
    """Load the local leaderboard (completed runs with aggregated metrics).

    Returns:
        DataFrame with columns: Run ID, Model, Benchmark, Accuracy, Needles,
        Avg TPS, Avg TTFT, Avg Prompt TPS, Passed, Correct, Total, Tokens,
        Thinking Tokens, Response Tokens, Temperature, Max Tokens,
        System Prompt, API URL, Context Length (+Raw, K), Date, Notes,
        status, QuickTest.
    """
    with get_db() as db:
        runs = db.query(Run).filter(
            Run.status == "COMPLETED"
        ).order_by(Run.id.desc()).limit(500).all()
        run_ids = [r.id for r in runs]
        batch_stats = _compute_batch_stats_sql(db, run_ids) if run_ids else {}
        # Per-needle stats for NIAHS leaderboard
        needle_stats: dict[int, tuple[int, int]] = {}
        niahs_ids = [r.id for r in runs if r.benchmark_name == "NIAHS"]
        if niahs_ids:
            try:
                niahs_results = db.query(Result).options(
                    sa_load_only(Result.run_id, Result.correct, Result.scoring_details)
                ).filter(Result.run_id.in_(niahs_ids)).all()
                tmp: dict[int, list[int]] = {rid: [0, 0] for rid in niahs_ids}
                for res in niahs_results:
                    sd = None
                    if res.scoring_details:
                        try:
                            sd = json.loads(res.scoring_details)
                        except Exception:
                            sd = None
                    if isinstance(sd, dict):
                        per = sd.get("per_depth_correct")
                        if isinstance(per, dict) and per:
                            tmp[res.run_id][0] += sum(1 for v in per.values() if v)
                            tmp[res.run_id][1] += len(per)
                        elif "depth" in sd:
                            tmp[res.run_id][1] += 1
                            if res.correct:
                                tmp[res.run_id][0] += 1
                for rid, (c, t) in tmp.items():
                    if t:
                        needle_stats[rid] = (c, t)
            except Exception as e:
                logger.warning(f"Failed to compute NIAHS needle stats (leaderboard): {e}")
        rows = []
        for r in runs:
            stats = batch_stats.get(r.id, {"total": 0, "correct": 0, "avg_tps": 0, "avg_ttft": 0, "avg_prompt_tps": 0, "total_tk": 0, "accuracy": 0})
            n = stats["total"]
            ok = stats["correct"]
            accuracy = stats["accuracy"]
            avg_tps = stats["avg_tps"]
            avg_ttft = stats["avg_ttft"]
            avg_prompt_tps = stats["avg_prompt_tps"]
            total_tk = stats["total_tk"]
            params = r.get_parameters()
            # Never infer from sample count: a full speed test has 5 samples and
            # a RULER quick test has 11. Runs predating the stored flag are
            # treated as full runs, not hidden as quick tests.
            quick_test = bool(params.get("quick_test", False))
            ctx_len_val = params.get("context_length")
            if ctx_len_val is None and r.benchmark_name == "NIAHS":
                ctx_len_val = 65536
            if ctx_len_val is not None:
                try:
                    ctx_int = int(ctx_len_val)
                    ctx_str = f"{ctx_int:,}"
                    ctx_k = f"{ctx_int // 1024}K" if ctx_int >= 1024 else str(ctx_int)
                except Exception:
                    ctx_str = str(ctx_len_val)
                    ctx_k = ctx_str
            else:
                ctx_str = "—"
                ctx_k = "—"
                ctx_len_val = None
            needle_disp = "—"
            if r.id in needle_stats:
                nc, nt = needle_stats[r.id]
                pct = _accuracy_pct(nc, nt)
                needle_disp = f"{nc}/{nt} ({pct}%)"
            rows.append({
                "Run ID": r.id,
                "Model": r.model_name,
                "Benchmark": r.benchmark_name,
                "Accuracy": f"{accuracy}%",
                "Needles": needle_disp,
                "Avg TPS": avg_tps,
                "Avg TTFT": avg_ttft,
                "Avg Prompt TPS": avg_prompt_tps,
                "Passed": f"{ok}/{n}",
                "Correct": ok,
                "Total": n,
                "Tokens": total_tk,
                "Thinking Tokens": stats.get("think_tk", 0),
                "Response Tokens": stats.get("resp_tk", 0),
                "Temperature": params.get("temperature", ""),
                "Max Tokens": params.get("max_completion_tokens", params.get("max_tokens", "")),
                "System Prompt": params.get("system_prompt") or "",
                "API URL": params.get("api_url", ""),
                "Context Length": ctx_str,
                "Context Length Raw": ctx_len_val if ctx_len_val is not None else "",
                "Context K": ctx_k,
                "Date": r.created_at.strftime("%Y-%m-%d %H:%M") if r.created_at else "",
                "Notes": r.notes or "",
                "status": r.status,
                "QuickTest": quick_test,
            })
        return pd.DataFrame(rows) if rows else pd.DataFrame()


def delete_leaderboard_entry(run_id_str: str) -> tuple[pd.DataFrame, str]:
    """Delete a single leaderboard entry by run ID.

    Args:
        run_id_str: The run ID as a string.

    Returns:
        Tuple of (updated_leaderboard_df, status_message).
    """
    try:
        run_id = int(run_id_str)
    except (TypeError, ValueError):
        return load_leaderboard(), "Run not found."
    with get_db() as db:
        exists = db.query(Run.id).filter(Run.id == run_id).first() is not None
    if not exists:
        return load_leaderboard(), "Run not found."
    # Same path as the canonical bulk delete: halt+quiesce the thread, drop
    # queued intent and clean in-memory state. A raw row delete raced a
    # running writer into FK errors and leaked halt events.
    return delete_runs(str(run_id))


def delete_runs(run_ids_csv: str) -> tuple[pd.DataFrame, str]:
    """Delete multiple runs by comma-separated IDs in a single transaction.

    Args:
        run_ids_csv: Comma-separated run IDs (e.g. "1,2,3").

    Returns:
        Tuple of (updated_leaderboard_df, status_message).
    """
    ids = [int(x.strip()) for x in run_ids_csv.split(",") if x.strip().isdigit()]
    if not ids:
        return load_leaderboard(), "No valid run IDs provided."
    # Signal any in-flight benchmark threads and wait for them before rows
    # disappear underneath them; they check the event every sample iteration.
    _quiesce_runs(set(ids))
    # Drop queued intent first: the queue entry may own the rest of a batch
    # (remaining_ids), and those siblings must be parked, not stranded.
    from backend.ops.lifecycle import drop_queued_entry
    for rid in ids:
        try:
            drop_queued_entry(rid)
        except Exception:
            logger.debug("drop_queued_entry failed for run %s", rid, exc_info=True)
    with get_db() as db:
        try:
            runs = db.query(Run).filter(Run.id.in_(ids)).all()
            found = sorted(r.id for r in runs)
            if found:
                from backend.database import RunTelemetry
                # Bulk child deletes: ORM db.delete(r) loads every Result and
                # telemetry row into memory just to delete it one by one.
                # run_queue rows go with the runs via ON DELETE CASCADE.
                db.query(RunTelemetry).filter(
                    RunTelemetry.run_id.in_(found)).delete(synchronize_session=False)
                db.query(Result).filter(
                    Result.run_id.in_(found)).delete(synchronize_session=False)
                db.query(Run).filter(
                    Run.id.in_(found)).delete(synchronize_session=False)
            db.commit()
            # In-memory state for deleted runs would otherwise leak into a
            # future run that reuses the rowid.
            with _halt_events_lock:
                for rid in ids:
                    _halt_events.pop(rid, None)
            with _pause_events_lock:
                for rid in ids:
                    _pause_events.pop(rid, None)
            with _active_threads_lock:
                for rid in ids:
                    thread = _active_threads.get(rid)
                    # A thread that survived the quiesce wait must keep its
                    # registry entry: it still owns a run slot and the
                    # "nothing is running" gate. Its own finally removes it.
                    if thread is None or not getattr(thread, "is_alive", lambda: False)():
                        _active_threads.pop(rid, None)
            for rid in ids:
                clear_live_progress(rid)
                clear_live_stats(rid)
            missing = [i for i in ids if i not in set(found)]
            msg = f"Deleted {len(found)} run(s): {found}."
            if missing:
                msg += f" Not found: {missing}."
            return load_leaderboard(), msg
        except Exception as e:
            logger.error(f"delete_runs failed: {e}", exc_info=True)
            return pd.DataFrame(), str(e)


def clear_all_history(confirm_text: str) -> tuple[pd.DataFrame, pd.DataFrame, str]:
    """Clear all run history and leaderboard entries.

    Args:
        confirm_text: Must be exactly "CONFIRM" to proceed.

    Returns:
        Tuple of (history_df, leaderboard_df, status_message).
    """
    if confirm_text != "CONFIRM":
        h, _ = load_history()
        lb = load_leaderboard()
        return h, lb, "Type CONFIRM to clear all history."

    # Stop in-flight threads (and wait for them) so they don't write into
    # deleted rows.
    _quiesce_runs(None)
    with get_db() as db:
        try:
            from backend.database import RunTelemetry
            db.query(RunTelemetry).delete()  # bulk delete bypasses ORM cascades
            db.query(Result).delete()
            db.query(Run).delete()
            db.commit()
            # In-memory run state so the next poll doesn't re-serve
            # deleted data, reference stale halt events, or report a
            # phantom active batch.
            with _halt_events_lock:
                _halt_events.clear()
            with _pause_events_lock:
                _pause_events.clear()
            with _active_threads_lock:
                _active_threads.clear()
            with _resume_queue_lock:
                _resume_queue.clear()
            clear_all_live_progress()
            clear_all_live_stats()
            clear_active_batch()
            h = pd.DataFrame()
            lb = pd.DataFrame()
            return h, lb, "All history cleared."
        except Exception as e:
            return load_history()[0], load_leaderboard(), str(e)


def load_cross_comparison(run_ids_csv: str) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Load cross-run comparison data for the selected runs.

    Args:
        run_ids_csv: Comma-separated run IDs (e.g. "1,2,3").

    Returns:
        Tuple of (accuracy_df, latency_df, tokens_df) — comparison data across runs.
    """
    if not run_ids_csv:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    # De-dupe, preserving the caller's requested order.
    ids = list(dict.fromkeys(int(x.strip()) for x in run_ids_csv.split(",") if x.strip().isdigit()))
    if not ids:
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
    with get_db() as db:
        acc_rows = []
        lat_rows = []
        tok_rows = []
        # Stats need correct/tps/ttft/tokens + scoring_details (for the
        # skipped-row accounting — there is no `skipped` column) and
        # prompt_tokens (avg prompt t/s). Full TEXT columns are not fetched.
        runs = db.query(Run).options(joinedload(Run.results).load_only(
            Result.task_id, Result.correct, Result.tps, Result.ttft,
            Result.thinking_tokens, Result.response_tokens, Result.prompt_tokens,
            Result.scoring_details,
        )).filter(Run.id.in_(ids)).all()
        order = {rid: i for i, rid in enumerate(ids)}
        runs.sort(key=lambda r: order.get(r.id, len(order)))
        for run in runs:
            stats = _compute_result_stats(run.results)
            n = stats["total"]
            ok = stats["correct"]
            total_tk = stats["total_tk"]
            label = f"#{run.id} {run.benchmark_name}"
            acc_rows.append({
                "Run ID": run.id,
                "Run": label,
                "Model": run.model_name,
                "Benchmark": run.benchmark_name,
                "Status": run.status,
                "Accuracy": stats["accuracy"],
                "Correct": ok,
                "Total": n,
                "Skipped": stats.get("skipped", 0),
            })
            lat_rows.append({
                "Run ID": run.id,
                "Run": label,
                "Model": run.model_name,
                "Benchmark": run.benchmark_name,
                "Avg TPS": stats["avg_tps"],
                "Avg TTFT (s)": stats["avg_ttft"],
                "Avg Prompt TPS (t/s)": stats["avg_prompt_tps"],
            })
            tok_rows.append({
                "Run ID": run.id,
                "Run": label,
                "Model": run.model_name,
                "Benchmark": run.benchmark_name,
                "Thinking": stats["think_tk"],
                "Response": stats["resp_tk"],
                # Renamed here (not just in the export) so the tokens frame is
                # self-describing and merges/joins without colliding with the
                # accuracy frame's "Total" (sample count).
                "Total Tokens": total_tk,
                "Avg Tokens/Sample": stats["avg_tokens"],
                "Median Tokens/Sample": stats.get("median_tokens", 0.0),
            })
        return (
            pd.DataFrame(acc_rows) if acc_rows else pd.DataFrame(),
            pd.DataFrame(lat_rows) if lat_rows else pd.DataFrame(),
            pd.DataFrame(tok_rows) if tok_rows else pd.DataFrame(),
        )


# ── Sample inspector reads (moved out of the API layer) ─────────────────────

def _parse_json_or_invalid(raw) -> dict:
    """Parse a JSON object column with the canonical fallback policy.

    Kept as a named alias because callers/tests referenced it historically;
    the policy is the shared one from backend/ops/json_fields.py (malformed
    or non-object -> {}), not a per-module variant.
    """
    return parse_json_dict(raw)


def get_sample_detail(run_id: int, task_id: str) -> dict | None:
    """Full stored detail for one sample by task id (History inspector)."""
    with get_db() as db:
        row = db.query(Result).filter(
            Result.run_id == run_id, Result.task_id == task_id).first()
        if row is None:
            return None
        try:
            meta = row.get_meta()
        except (ValueError, TypeError):
            meta = {"_invalid": True, "raw": str(row.sample_meta_json or "")}
        return {
            "id": row.id,
            "run_id": row.run_id,
            "task_id": row.task_id,
            "correct": bool(row.correct),
            "prompt": row.prompt or "",
            "raw_response": row.raw_response or "",
            "extracted_code": row.extracted_code or "",
            "error_message": row.error_message or "",
            "error_category": row.error_category or "",
            "finish_reason": row.finish_reason or "",
            "elapsed_time": row.elapsed_time or 0.0,
            "tps": row.tps or 0.0,
            "ttft": row.ttft or 0.0,
            "thinking_tokens": row.thinking_tokens or 0,
            "response_tokens": row.response_tokens or 0,
            "prompt_tokens": row.prompt_tokens or 0,
            "scoring_details": _parse_json_or_invalid(row.scoring_details),
            "sample_meta": meta,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }


def get_sample_meta(run_id: int, sample_id: int) -> dict | None:
    """Full stored detail for one sample by its Result id (inspector drawer)."""
    with get_db() as db:
        row = db.query(Result).filter(
            Result.id == sample_id, Result.run_id == run_id).first()
        if row is None:
            return None
        try:
            meta = row.get_meta()
        except (ValueError, TypeError):
            meta = {"_invalid": True, "raw": str(row.sample_meta_json or "")}
        return {
            "run_id": run_id, "sample_id": row.id, "task_id": row.task_id,
            "sample_meta": meta,
            "scoring_details": _parse_json_or_invalid(row.scoring_details),
            "finish_reason": row.finish_reason or "",
            "error_category": row.error_category or "",
            "attempt_index": row.attempt_index or 0,
            "retried_task_ids": row.retried_task_ids or None,
            "correct": bool(row.correct),
            "error_message": row.error_message or "",
        }
