"""Statistics, charts, run-status reads, and the poll() payload builder."""

import json
import logging
import statistics
import threading
import time
from typing import Optional

import pandas as pd
from sqlalchemy import func as sa_func, cast as sa_cast, case as sa_case, Integer as sa_Integer, Float as sa_Float, and_ as sa_and, or_ as sa_or, not_ as sa_not
from sqlalchemy.orm import joinedload, load_only as sa_load_only

from backend.config import AGGREGATE_TASK_IDS
from backend.database import Run, Result, get_db
from backend.telemetry.monitor import get_system_metrics

import backend.ops.state as _state  # noqa: E402
from backend.ops.state import (  # noqa: E402
    MAX_HISTORY_LEN,
    telemetry_history,
    _EMA_ALPHA,
    _telemetry_lock,
    get_live_progress, get_live_stats, get_live_start,
    live_stats_to_display,
)

from backend.ops.bench import _instantiate_benchmark

logger = logging.getLogger(__name__)

_UNSET = object()


def _rv(row, key, default=None):
    """Dual-mode field access: typed view dicts (``_result_views``) or ORM rows."""
    if isinstance(row, dict):
        return row.get(key, default)
    return getattr(row, key, default)


def _accuracy_pct(correct: int, total: int) -> float:
    """Accuracy percentage at 2-decimal precision.

    1 decimal silently turned 67.69 into 67.7; a benchmark score must keep the
    precision its correct/total ratio actually produced.
    """
    return round(correct / total * 100, 2) if total else 0.0


def _parse_json_safe(value):
    """Parse a JSON string into a dict; tolerate None/legacy garbage."""
    if not value:
        return {}
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _parsed_scoring_details(result):
    """Parse ``scoring_details`` exactly once per Result row (cached on the row).

    The run-details path used to re-parse the same JSON 3-6 times per row
    (backfill probe, stats pass, two histograms, category chart, table
    assembly). The parsed dict is cached on the ORM instance itself; typed
    view rows carry the parsed value inline instead.
    """
    cached = getattr(result, "_parsed_scoring_details", _UNSET)
    # Exotic objects (e.g. MagicMock) auto-create any attribute — only a
    # dict or None is a valid cached parse; anything else means "not cached".
    if cached is None or isinstance(cached, dict):
        return cached
    raw = getattr(result, "scoring_details", None)
    sd = None
    if raw:
        if isinstance(raw, dict):
            sd = raw
        else:
            try:
                sd = json.loads(raw)
                if not isinstance(sd, dict):
                    sd = None
            except Exception:
                logger.debug("Malformed scoring_details for result %s", getattr(result, "id", "?"))
                sd = None
    try:
        result._parsed_scoring_details = sd
    except AttributeError:
        # Not a taggable object (shouldn't happen for ORM rows) — cache is
        # best-effort; correctness never depends on it.
        pass
    return sd


def _scoring_details_of(row):
    """Parsed scoring_details dict for a row (ORM or typed view); None if absent/bad."""
    if isinstance(row, dict):
        sd = row.get("scoring_details")
        return sd if isinstance(sd, dict) else None
    return _parsed_scoring_details(row)


def _result_views(results) -> list[dict]:
    """Typed per-row view built once per load — ``scoring_details`` parsed once.

    Feeds the stats/histogram/chart/table builders in the run-details path so
    no builder re-parses JSON. Dict rows are accepted everywhere a Result row
    was (see ``_rv``), so the builders stay callable with plain ORM lists too.
    """
    views = []
    for r in results:
        sd = _scoring_details_of(r)
        skipped = False
        category = None
        if isinstance(sd, dict):
            skipped = bool(sd.get("skipped"))
            cat = sd.get("category")
            if cat and cat != "unknown":
                category = str(cat)
        views.append({
            "id": _rv(r, "id"),
            "run_id": _rv(r, "run_id"),
            "task_id": _rv(r, "task_id"),
            "correct": bool(_rv(r, "correct")),
            "error_message": _rv(r, "error_message"),
            "tps": _rv(r, "tps"),
            "ttft": _rv(r, "ttft"),
            "thinking_tokens": _rv(r, "thinking_tokens") or 0,
            "response_tokens": _rv(r, "response_tokens") or 0,
            "prompt_tokens": _rv(r, "prompt_tokens") or 0,
            "finish_reason": _rv(r, "finish_reason"),
            "error_category": _rv(r, "error_category"),
            "attempt_index": _rv(r, "attempt_index") or 0,
            "retried_task_ids": _rv(r, "retried_task_ids"),
            "sample_meta": (_rv(r, "sample_meta_json") and
                           _parse_json_safe(_rv(r, "sample_meta_json"))) or {},
            "scoring_details": sd,
            "skipped": skipped,
            "category": category,
            # NOTE: the category chart reads raw sd (not this pre-filtered
            # "category") so its "unknown"-category output stays byte-identical
            # to the pre-refactor path.
        })
    return views


def _update_telemetry_history() -> tuple[dict, float, float]:
    """Append a smoothed telemetry sample to the history ring buffer.

    EMA state lives in the module-level `_ema_state` dict so smoothing
    survives across API calls (the previous parameter-passing approach
    discarded the smoothed values on every call, making the EMA inert).
    """
    metrics = get_system_metrics()
    raw_cpu = metrics.get("cpu_percent", 0.0)
    raw_gpu = metrics.get("gpu_load", 0.0)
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


def _add_scoring_columns(row: dict, result) -> dict:
    row = dict(row)
    extra = _scoring_details_of(result)
    if isinstance(extra, dict):
        for k, v in extra.items():
            if k not in row:
                row[k] = v
    return row


def _stored_result_category(result) -> str | None:
    """Category recorded in a result's scoring_details (None if absent)."""
    extra = _scoring_details_of(result)
    if isinstance(extra, dict):
        cat = extra.get("category")
        if cat and cat != "unknown":
            return str(cat)
    return None


def _sample_category_for_benchmark(sample: dict, benchmark_name: str) -> str | None:
    """Derive a sample's category the same way current benchmark code does,
    so backfilled old runs match what new runs record in scoring_details."""
    if benchmark_name == "LiveCodeBench":
        return sample.get("difficulty") or None
    if benchmark_name == "Aider Polyglot":
        return sample.get("language") or None
    if benchmark_name in ("BigCodeBench", "BigCodeBench-Hard"):
        return benchmark_name
    for key in ("category", "topic", "domain", "subject"):
        val = sample.get(key)
        if isinstance(val, str) and val and val != "unknown":
            return val
    return None


# Compact task_id -> category index, built once per benchmark. The old path
# re-instantiated the benchmark and loaded the whole dataset (LiveCodeBench is
# ~587 MB on disk) on every History click. Only these small string maps are
# cached, never the dataset itself; the cap covers every registered benchmark
# so an eviction never forces a re-parse in one session.
_CATEGORY_INDEX_CACHE_MAX = 64
_category_index_cache: dict[str, dict[str, str]] = {}
_category_index_lock = threading.Lock()


def _category_index(benchmark_name: str, db) -> dict[str, str]:
    with _category_index_lock:
        hit = _category_index_cache.get(benchmark_name)
        if hit is not None:
            return hit
    try:
        bench = _instantiate_benchmark(benchmark_name, db, None)
        dataset = bench.load_dataset()
    except Exception:
        logger.debug("Category backfill skipped for %s (dataset unavailable)", benchmark_name, exc_info=True)
        return {}
    index: dict[str, str] = {}
    for s in dataset:
        if not isinstance(s, dict):
            continue
        cat = _sample_category_for_benchmark(s, benchmark_name)
        if not cat:
            continue
        for key in (s.get("task_id"), s.get("question_id"), s.get("key")):
            if isinstance(key, str) and key:
                index[key] = cat
    with _category_index_lock:
        if len(_category_index_cache) >= _CATEGORY_INDEX_CACHE_MAX:
            _category_index_cache.pop(next(iter(_category_index_cache)))
        _category_index_cache[benchmark_name] = index
    return index


def _backfill_category_map(benchmark_name: str, db, task_ids: list[str]) -> dict[str, str]:
    """Map task_id → category from a cached compact index (old runs only).
    Returns {} on any failure (dataset removed, redesigned, or genuinely
    single-category like HumanEval)."""
    index = _category_index(benchmark_name, db)
    return {tid: index[tid] for tid in task_ids if tid in index}


def _compute_run_stats_sql(db, run_id: int) -> dict:
    """Compute aggregate result statistics for a single run via SQL."""
    batch = _compute_batch_stats_sql(db, [run_id])
    return batch.get(run_id, {
        "tps_vals": [], "ttft_vals": [], "prompt_tps_vals": [],
        "total_tk": 0, "think_tk": 0, "resp_tk": 0,
        "avg_tps": 0.0, "avg_ttft": 0.0, "avg_prompt_tps": 0.0,
        "avg_tokens": 0, "median_tokens": 0.0, "accuracy": 0.0, "correct": 0, "total": 0, "skipped": 0,
    })


def _is_skipped_sql():
    """Rows skipped because Docker was unavailable (CRUXEval/LiveBench code slices).

    Scoring details are JSON text without a guaranteed key order, so match the
    compact and pretty separators both. NULL details normalise to "" so the
    expression is never NULL (NULL would falsenot everything else).
    Excluded from correctness and token totals — they are not graded samples at all.
    """
    sd = sa_func.coalesce(Result.scoring_details, "")
    return sa_or(sd.like('%"skipped": true%'),
                 sd.like('%"skipped":true%'))


def _is_skipped_row(r) -> bool:
    if isinstance(r, dict):
        return bool(r.get("skipped"))
    details = _parsed_scoring_details(r)
    return bool(details.get("skipped")) if isinstance(details, dict) else False


# Short-TTL memo for _compute_batch_stats_sql. poll() is called every ~3s
# (and History/leaderboard reads more often than a run's results change);
# each call otherwise re-runs the full aggregate incl. the SQLite
# window-function median.
#
# Correctness: the memo can NEVER serve rows from a logically different
# state, so the key is (sorted run-id set, results fingerprint): COUNT(*),
# MAX(id) and MAX(created_at) over the candidate rows — one indexed
# aggregate. MAX(created_at) is microsecond-precision in SQLite, so wiped
# and re-seeded rows with identical rowids (the test suite reuses
# sequences constantly) still produce distinct keys. The fingerprint busts
# the cache exactly when new results land; unchanged id sets share one
# computation for the 3s TTL window. Single-process only (like all ops
# state); bounded to 128 keys; nested dicts are treated as read-only and
# shallow-copied at the boundary.
_BATCH_STATS_MEMO_TTL = 3.0
_BATCH_STATS_MEMO_MAX = 128
_batch_stats_memo: dict[tuple, tuple[float, dict]] = {}
_batch_stats_memo_lock = threading.Lock()


def _compute_batch_stats_sql(db, run_ids: list[int]) -> dict[int, dict]:
    """Compute aggregate stats for multiple runs in a single SQL query (avoids N+1)."""
    if not run_ids:
        return {}
    ids_sorted = tuple(sorted(set(run_ids)))
    fp_row = db.query(
        sa_func.count(Result.id),
        sa_func.coalesce(sa_func.max(Result.id), 0),
        sa_func.max(Result.created_at),
    ).filter(Result.run_id.in_(ids_sorted)).first()
    fp_ts = fp_row[2].isoformat() if fp_row and fp_row[2] else ""
    key = (ids_sorted, int(fp_row[0] or 0), int(fp_row[1] or 0), fp_ts)
    with _batch_stats_memo_lock:
        hit = _batch_stats_memo.get(key)
        if hit and (time.monotonic() - hit[0]) < _BATCH_STATS_MEMO_TTL:
            return dict(hit[1])  # shallow copy; nested dicts shared read-only
    skipped = _is_skipped_sql()
    not_skipped = sa_not(sa_or(skipped, Result.task_id.in_(tuple(AGGREGATE_TASK_IDS))))
    rows = db.query(
        Result.run_id,
        sa_func.count(Result.id).label("total"),
        sa_func.sum(sa_case((not_skipped, 1), else_=0)).label("gradable"),
        sa_func.sum(sa_case((not_skipped, sa_cast(Result.correct, sa_Integer)), else_=0)).label("correct"),
        sa_func.avg(sa_case((not_skipped & (Result.tps > 0), Result.tps), else_=None)).label("avg_tps"),
        sa_func.avg(sa_case((not_skipped & (Result.ttft > 0), Result.ttft), else_=None)).label("avg_ttft"),
        sa_func.avg(sa_case(
            (not_skipped & (Result.ttft > 0), sa_cast(Result.prompt_tokens, sa_Float) / Result.ttft),
            else_=None
        )).label("avg_prompt_tps"),
        sa_func.sum(sa_case((not_skipped,
                             sa_func.coalesce(Result.thinking_tokens, 0) + sa_func.coalesce(Result.response_tokens, 0)),
                            else_=0)).label("total_tk"),
        sa_func.sum(sa_case((not_skipped, sa_func.coalesce(Result.thinking_tokens, 0)), else_=0)).label("think_tk"),
        sa_func.sum(sa_case((not_skipped, sa_func.coalesce(Result.response_tokens, 0)), else_=0)).label("resp_tk"),
    ).filter(Result.run_id.in_(run_ids)).group_by(Result.run_id).all()
    # Median per-sample tokens. The old implementation re-ran a window sort
    # over every result row on every poll tick (3s/tab), even when nothing had
    # finished. Terminal runs now read a value persisted once at finalization;
    # active runs take the median from the in-memory rolling stats (already
    # maintained per sample). Legacy terminal runs without a persisted value
    # still get a one-off window sort so historical accuracy is unchanged.
    median_tk: dict[int, float] = {}
    needs_window: list[int] = []
    for rid, status, meta_json in db.query(Run.id, Run.status, Run.run_meta_json).filter(
        Run.id.in_(run_ids)
    ).all():
        if status in ("COMPLETED", "FAILED", "HALTED"):
            persisted = _parse_json_safe(meta_json).get("median_tokens")
            if isinstance(persisted, (int, float)):
                median_tk[rid] = float(persisted)
                continue
            needs_window.append(rid)
        else:
            live = get_live_stats(rid)
            if live is not None and live.get("tk_list"):
                median_tk[rid] = float(statistics.median(live["tk_list"]))
            else:
                median_tk[rid] = 0.0
    if needs_window:
        token_vals = sa_func.coalesce(Result.thinking_tokens, 0) + sa_func.coalesce(Result.response_tokens, 0)
        sub = (
            db.query(Result.run_id.label("run_id"), token_vals.label("tk"))
            .filter(Result.run_id.in_(needs_window), not_skipped)
            .subquery()
        )
        rn = sa_func.row_number().over(partition_by=sub.c.run_id, order_by=sub.c.tk).label("rn")
        cnt = sa_func.count().over(partition_by=sub.c.run_id).label("cnt")
        ranked = db.query(sub.c.run_id, sub.c.tk, rn, cnt).subquery()
        # Cast back to INTEGER for floor semantics: odd counts collapse onto
        # the single middle row; even counts select the two middle rows.
        mid_lo = sa_cast((ranked.c.cnt + 1) / 2, sa_Integer)
        mid_hi = sa_cast(ranked.c.cnt / 2 + 1, sa_Integer)
        mid_rows: dict[int, list[int]] = {}
        for rid, tk in db.query(ranked.c.run_id, ranked.c.tk).filter(
            ranked.c.rn >= mid_lo, ranked.c.rn <= mid_hi
        ).all():
            mid_rows.setdefault(rid, []).append(int(tk))
        median_tk.update({rid: statistics.fmean(vals) for rid, vals in mid_rows.items()})
    result = {}
    for row in rows:
        gradable = int(row.gradable or 0)
        skipped_n = int((row.total or 0) - gradable)
        total = gradable
        correct = int(row.correct or 0)
        result[row.run_id] = {
            "tps_vals": [], "ttft_vals": [], "prompt_tps_vals": [],
            "total_tk": int(row.total_tk or 0), "think_tk": int(row.think_tk or 0), "resp_tk": int(row.resp_tk or 0),
            "avg_tps": round(float(row.avg_tps), 1) if row.avg_tps else 0.0,
            "avg_ttft": round(float(row.avg_ttft), 1) if row.avg_ttft else 0.0,
            "avg_prompt_tps": round(float(row.avg_prompt_tps), 1) if row.avg_prompt_tps else 0.0,
            "avg_tokens": round(int(row.total_tk or 0) / total, 1) if total else 0,
            "median_tokens": round(float(median_tk.get(row.run_id, 0.0)), 1),
            "accuracy": _accuracy_pct(correct, total),
            "correct": correct, "total": total, "skipped": skipped_n,
        }
    # Fill in missing run_ids (no results yet) with empty stats
    for rid in run_ids:
        if rid not in result:
            result[rid] = {
                "tps_vals": [], "ttft_vals": [], "prompt_tps_vals": [],
                "total_tk": 0, "think_tk": 0, "resp_tk": 0,
                "avg_tps": 0.0, "avg_ttft": 0.0, "avg_prompt_tps": 0.0,
                "avg_tokens": 0, "median_tokens": 0.0, "accuracy": 0.0, "correct": 0, "total": 0, "skipped": 0,
            }
    with _batch_stats_memo_lock:
        if len(_batch_stats_memo) >= _BATCH_STATS_MEMO_MAX:
            _batch_stats_memo.clear()
        _batch_stats_memo[key] = (time.monotonic(), dict(result))
    return result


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


def _is_aggregate_row(r) -> bool:
    """The BenchMax Personal/Lite/Tectonic BMS rollup pseudo-rows are not
    graded samples — exclude them from correctness and token totals."""
    return bool(_rv(r, "task_id")) and _rv(r, "task_id") in AGGREGATE_TASK_IDS


def _compute_result_stats(results):
    """Compute aggregate statistics from a list of Result objects.
    Single-pass over results for O(N) instead of O(6N).
    Returns a dict with tps_vals, ttft_vals, total_tk, think_tk, resp_tk,
    avg_tps, avg_ttft, avg_prompt_tps, avg_tokens, median_tokens, accuracy.
    Handles empty results gracefully."""
    tps_vals = []
    ttft_vals = []
    prompt_tps_vals = []
    token_vals = []
    total_tk = 0
    think_tk = 0
    resp_tk = 0
    correct = 0
    total = 0
    skipped = 0
    for r in results:
        if _is_skipped_row(r):
            skipped += 1
            continue
        if _is_aggregate_row(r):
            continue
        total += 1
        tps = _rv(r, "tps")
        if tps and tps > 0:
            tps_vals.append(tps)
        ttft = _rv(r, "ttft")
        if ttft and ttft > 0:
            ttft_vals.append(ttft)
        prompt_tokens = _rv(r, "prompt_tokens")
        if ttft and ttft > 0 and prompt_tokens and prompt_tokens > 0:
            prompt_tps_vals.append(prompt_tokens / ttft)
        think = _rv(r, "thinking_tokens") or 0
        resp = _rv(r, "response_tokens") or 0
        t = think + resp
        token_vals.append(t)
        total_tk += t
        think_tk += think
        resp_tk += resp
        if _rv(r, "correct"):
            correct += 1
    return {
        "tps_vals": tps_vals,
        "ttft_vals": ttft_vals,
        "prompt_tps_vals": prompt_tps_vals,
        "total_tk": total_tk,
        "think_tk": think_tk,
        "resp_tk": resp_tk,
        "avg_tps": round(sum(tps_vals) / len(tps_vals), 1) if tps_vals else 0.0,
        "avg_ttft": round(sum(ttft_vals) / len(ttft_vals), 1) if ttft_vals else 0.0,
        "avg_prompt_tps": round(sum(prompt_tps_vals) / len(prompt_tps_vals), 1) if prompt_tps_vals else 0.0,
        "avg_tokens": round(total_tk / total, 1) if total else 0,
        "median_tokens": round(statistics.median(token_vals), 1) if token_vals else 0.0,
        "accuracy": _accuracy_pct(correct, total),
        "correct": correct,
        "total": total,
        "skipped": skipped,
    }


def _build_histogram(results, value_key: str, label: str, bins: int = 15, precision: int = 2, stats: Optional[dict] = None) -> pd.DataFrame:
    """Build a histogram DataFrame for a given metric (tps or ttft).

    ``stats`` lets the run-details path pass the already-computed
    ``_compute_result_stats`` dict so histograms don't rebuild it.
    """
    if stats is None:
        stats = _compute_result_stats(results)
    vals = stats[value_key]
    if not vals:
        return pd.DataFrame()
    if len(set(vals)) <= 1:
        val = vals[0]
        return pd.DataFrame({label: [f"{round(val, precision)}"], "Count": [len(vals)]})
    counts, edges = pd.cut(pd.Series(vals), bins=bins, retbins=True, precision=precision)
    bin_labels = [f"{round(edges[i], precision)}-{round(edges[i+1], precision)}" for i in range(len(edges) - 1)]
    return pd.DataFrame({label: bin_labels, "Count": counts.value_counts(sort=False).values})


def _build_tps_histogram(results, bins=15, stats=None) -> pd.DataFrame:
    return _build_histogram(results, "tps_vals", "TPS Range", bins=bins, precision=1, stats=stats)


def _build_ttft_histogram(results, bins=15, stats=None) -> pd.DataFrame:
    return _build_histogram(results, "ttft_vals", "TTFT Range (s)", bins=bins, precision=3, stats=stats)


def _decimate_token_rows(rows: list[dict], max_points: int) -> list[dict]:
    """Bucket-average token rows down to ~``max_points`` (evenly spaced).

    Mirrors the telemetry series decimation: consecutive samples are grouped
    into ``ceil(n / max_points)`` buckets and averaged. The Sample label
    becomes the bucket's first sample id — the frontend renders this chart
    with a hidden x-axis, so bucket position (not the label) carries order.
    """
    bucket_n = -(-len(rows) // max_points)  # ceil
    out = []
    for i in range(0, len(rows), bucket_n):
        bucket = rows[i:i + bucket_n]
        n = len(bucket)
        out.append({
            "Sample": bucket[0]["Sample"],
            "Thinking": round(sum(b["Thinking"] for b in bucket) / n, 1),
            "Response": round(sum(b["Response"] for b in bucket) / n, 1),
        })
    return out


def _build_aggregated_token_chart(results, max_points: int = 500) -> pd.DataFrame:
    """Per-sample token chart rows; decimated server-side above ``max_points``.

    Small runs (<= max_points) are returned untouched; larger suites
    (10k+ samples) get bucket-averaged rows so the SPA doesn't have to
    render/decimate tens of thousands of bars.
    """
    rows = []
    for r in results:
        rows.append({
            "Sample": _rv(r, "task_id"),
            "Thinking": _rv(r, "thinking_tokens") or 0,
            "Response": _rv(r, "response_tokens") or 0,
        })
    if not rows:
        return pd.DataFrame()
    if max_points and len(rows) > max_points:
        rows = _decimate_token_rows(rows, max_points)
    return pd.DataFrame(rows)


def _build_per_category_chart(results, benchmark_name="", backfill=None) -> pd.DataFrame:
    rows = []
    for r in results:
        extra = _scoring_details_of(r) or {}
        task_id = _rv(r, "task_id") or ""
        cat = extra.get("category")
        if not cat and backfill:
            cat = backfill.get(task_id)
        if not cat:
            cat = task_id.split("/")[0] if "/" in task_id else benchmark_name
        rows.append({"Category": cat, "Correct": 1 if _rv(r, "correct") else 0, "Total": 1})
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    grouped = df.groupby("Category", sort=True).agg({"Correct": "sum", "Total": "sum"}).reset_index()
    grouped["Accuracy"] = (grouped["Correct"] / grouped["Total"] * 100).round(2)
    grouped = grouped.sort_values("Category", key=lambda s: s.str.lower()).reset_index(drop=True)
    return grouped


def _build_batch_latency_chart(runs) -> pd.DataFrame:
    rows = []
    for r in runs:
        results = r.results
        stats = _compute_result_stats(results)
        rows.append({
            "Benchmark": r.benchmark_name,
            "Avg TPS": stats["avg_tps"],
            "Avg TTFT (s)": stats["avg_ttft"],
        })
    return pd.DataFrame(rows) if rows else pd.DataFrame()


def _build_batch_summary(batch_id: str) -> pd.DataFrame:
    with get_db() as db:
        runs = db.query(Run).options(
            joinedload(Run.results).load_only(
                Result.correct, Result.tps, Result.ttft,
                Result.thinking_tokens, Result.response_tokens, Result.prompt_tokens,
                Result.scoring_details,
            )
        ).filter(Run.batch_id == batch_id).order_by(Run.id).all()
        rows = []
        for r in runs:
            results = r.results
            stats = _compute_result_stats(results)
            rows.append({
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
        return pd.DataFrame(rows) if rows else pd.DataFrame()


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
    one equality lookup instead of up to ten unindexable ``LIKE '%retry_of%'``
    full-table scans. Legacy rows (which only have the JSON parameter) are
    still found via a LIKE probe restricted to rows where the indexed column
    is NULL, then confirmed by parsing the JSON — so a pathological system
    prompt containing the literal text cannot create a false link.
    """
    try:
        rows = (
            db.query(Run.id, Run.parameters)
            .filter(
                Run.id != run_id,
                sa_or(Run.retry_of == run_id,
                      sa_and(Run.retry_of.is_(None),
                             Run.parameters.like("%retry_of%"))),
            )
            .order_by(Run.id.desc())
            .all()
        )
    except Exception:  # pre-migration schema (no retry_of column)
        logger.debug("retry_of column unavailable — falling back to legacy probe", exc_info=True)
        rows = (
            db.query(Run.id, Run.parameters)
            .filter(Run.parameters.like("%retry_of%"), Run.id != run_id)
            .order_by(Run.id.desc())
            .all()
        )
    ids = [rid for rid, params in rows if _retry_of_from_params(params) == run_id]
    if limit is not None:
        ids = ids[:limit]
    return ids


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
        for row in db.query(Result.run_id, Result.task_id, Result.correct,
                            Result.scoring_details).filter(Result.run_id.in_(chain)).all():
            chain_rows.setdefault(row[0], []).append((row[1], row[2], row[3]))
    for chain_id in chain:  # root first, so the leaf (latest) result wins
        for task_id, correct, details_raw in chain_rows.get(chain_id, ()):
            if not task_id or task_id in AGGREGATE_TASK_IDS:
                continue
            try:
                details = details_raw if isinstance(details_raw, dict) else json.loads(details_raw or "{}")
                if details.get("skipped"):
                    continue  # skipped (no Docker) is not a graded result in any chain link
            except Exception:
                pass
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
    """
    if run is None:
        try:
            run = db.query(Run).filter(Run.id == run_id).first()
        except Exception:
            run = None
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
    """Terminal runs read the persisted aggregate; live runs compute it."""
    if getattr(run, "status", None) in ("COMPLETED", "FAILED", "HALTED"):
        return get_anti_loop(run.id, db=db, run=run)
    try:
        return compute_anti_loop_aggregate(run.id, db, run)
    except Exception:
        logger.debug("live anti-loop aggregate failed for run %s", run.id, exc_info=True)
        return {"rejected": 0, "tokens_saved": 0, "time_saved_s": 0.0}


def _run_has_retry_links(run_id: int, run, db) -> bool:
    """True when the run is a retry child/in-place retry, or has retry children.

    Cheap probe on the JSON ``Run.parameters`` column (no chain walk); the
    child-side LIKE pre-filter is the second leg.
    """
    params = run.get_parameters() or {}
    if params.get("retry_of") is not None or params.get("retry_count"):
        return True
    return bool(_find_retry_children(db, run_id, limit=1))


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


def build_poll_payload(result: dict):
    """Shape a ``poll()`` result dict into the ``GET /api/poll`` response.

    Single builder shared by ``GET /api/poll`` and ``GET /api/poll/stream``
    so the two payloads cannot drift (previously constructed inline twice).
    Kept here (not in api.py) so both router handlers share one shape;
    DataFrame conversion is inlined to avoid an apiâ†”operations import cycle.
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
    }

    def _apply_run(run, db) -> None:
        # Live rolling stats are fresher than the DB aggregate; only pay for
        # the SQL aggregate when the run has no live stats (legacy/terminal).
        stats = None
        try:
            from backend.ops.state import get_live_stats
            _ls = get_live_stats(run.id)
            if _ls is not None and _ls.get("total", 0) > 0:
                stats = live_stats_to_display(_ls)
        except Exception:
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
        })
        run_prog["anti_loop"] = _anti_loop_for_poll(run, db)
        # Mid-run Docker-loss wait: surface it in the structured payload and
        # in the status line the UI already renders, so the pause is visible.
        docker_wait = None
        try:
            from backend.ops.state import get_docker_wait
            docker_wait = get_docker_wait(run.id)
        except Exception:
            docker_wait = None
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
                    rows.append({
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
        # Resume-queue snapshot — queued resumes are intentionally invisible
        # in run history, so the poll payload is the one place the UI can
        # show them (with a cancel affordance) without a separate fetch.
        try:
            from backend.ops.lifecycle import list_queued_resumes
            resume_queue = list_queued_resumes()
        except Exception:
            logger.debug("resume-queue snapshot failed", exc_info=True)
            resume_queue = []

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


def get_run_telemetry(run_id: int, max_points: int = 600) -> dict:
    """Per-run hardware telemetry for the run-details view.

    Returns ``{"run_id", "enabled", "summary", "series"}``. ``series`` is
    column-oriented (``t`` plus one array per metric) and maps directly onto
    Recharts line charts.

    Rules:
      - ``max_points=0`` returns the raw rows (hard cap 20,000); otherwise it
        is clamped to 50-2000 (default 600).
      - Series are decimated: consecutive rows are bucketed into
        ``ceil(n / max_points)`` groups and **averaged** per bucket (temp
        averages only over non-null values). The summary always uses the raw
        rows, so peaks are never smoothed away.
      - Runs with no rows (pre-feature): ``enabled: True`` + empty series +
        zeroed summary. Not an error. Unknown run ids raise
        ``RunNotFoundError``.
      - ``gpu_name``/``vram_total_mb`` come from the current machine (local
        app — the benchmark runs on the host reporting these).
      - Derived metrics, documented as such (not official vendor numbers):
        ``tokens_per_gb_vram = tokens_total / (peak_vram_mb / 1024)`` and
        ``avg_tps_per_gb_vram`` = the run's average TPS over samples with
        tps > 0, divided by the same GB of peak VRAM. Both are ``None`` when
        no VRAM peak exists.
    """
    from backend.database import Run, Result, RunTelemetry
    from backend.ops.errors import RunNotFoundError

    try:
        max_points = int(max_points)
    except (TypeError, ValueError):
        max_points = 600
    if max_points != 0:
        max_points = min(max(max_points, 50), 2000)

    def _round1(v):
        try:
            return round(float(v), 1)
        except (TypeError, ValueError):
            return 0.0

    def _pct(v):
        # Older AMD telemetry rows can hold impossible values (>100) from the
        # unclamped PDH counter; keep them within the physical 0-100 range.
        return min(max(_round1(v), 0.0), 100.0)

    with get_db() as db:
        run = db.query(Run.id).filter(Run.id == run_id).first()
        if not run:
            raise RunNotFoundError(run_id)

        rows = (
            db.query(RunTelemetry)
            .filter(RunTelemetry.run_id == run_id)
            .order_by(RunTelemetry.t_offset.asc(), RunTelemetry.id.asc())
            .limit(20_000 if max_points == 0 else 1_000_000_000)
            .all()
        )
        tokens_total = (
            db.query(sa_func.sum(sa_func.coalesce(Result.prompt_tokens, 0)
                                 + sa_func.coalesce(Result.response_tokens, 0)
                                 + sa_func.coalesce(Result.thinking_tokens, 0)))
            .filter(Result.run_id == run_id)
            .scalar()
        ) or 0
        avg_tps = (
            db.query(sa_func.avg(sa_case((Result.tps > 0, Result.tps), else_=None)))
            .filter(Result.run_id == run_id)
            .scalar()
        )

    def _avg(vals, default=0.0):
        vals = [v for v in vals if v is not None]
        return sum(vals) / len(vals) if vals else default

    def _series_from(rs):
        return {
            "t": [_round1(r.t_offset) for r in rs],
            "cpu_percent": [_round1(r.cpu_percent) for r in rs],
            "ram_used_mb": [_round1(r.ram_used_mb) for r in rs],
            "ram_percent": [_round1(r.ram_percent) for r in rs],
            "gpu_load": [_pct(r.gpu_load) for r in rs],
            "gpu_temp_c": [None if r.gpu_temp_c is None else _round1(r.gpu_temp_c) for r in rs],
            "vram_used_mb": [_round1(r.vram_used_mb) for r in rs],
            "vram_percent": [_round1(r.vram_percent) for r in rs],
        }

    def _current_machine():
        try:
            from backend.telemetry.monitor import get_cached_system_metrics
            m = get_cached_system_metrics()
            return m.get("gpu_name"), (_round1(m.get("vram_total_mb")) if m.get("vram_total_mb") else None)
        except Exception:
            logger.debug("Telemetry read of current metrics failed", exc_info=True)
            return None, None

    if not rows:
        gpu_name, vram_total_mb = _current_machine()
        return {
            "run_id": run_id,
            "enabled": True,
            "summary": {
                "samples": 0, "duration_s": 0.0,
                "avg_cpu_percent": 0.0, "peak_cpu_percent": 0.0,
                "avg_ram_mb": 0.0, "peak_ram_mb": 0.0,
                "avg_gpu_load": 0.0, "peak_gpu_load": 0.0,
                "peak_gpu_temp_c": None, "peak_vram_mb": 0.0, "peak_vram_percent": 0.0,
                "vram_total_mb": vram_total_mb,
                "tokens_total": int(tokens_total),
                "tokens_per_gb_vram": None,
                "avg_tps_per_gb_vram": None,
                "gpu_name": gpu_name,
            },
            "series": {k: [] for k in ("t", "cpu_percent", "ram_used_mb", "ram_percent",
                                       "gpu_load", "gpu_temp_c", "vram_used_mb", "vram_percent")},
        }

    # Summary from raw rows (peaks must not be smoothed away by decimation).
    duration_s = _round1(max(r.t_offset for r in rows) - min(r.t_offset for r in rows)) if len(rows) > 1 else 0.0
    non_null_t = [r.gpu_temp_c for r in rows if r.gpu_temp_c is not None]
    peak_vram_mb = max((r.vram_used_mb or 0.0) for r in rows)
    summary = {
        "samples": len(rows),
        "duration_s": duration_s,
        "avg_cpu_percent": _round1(_avg([r.cpu_percent for r in rows])),
        "peak_cpu_percent": _round1(max((r.cpu_percent or 0.0) for r in rows)),
        "avg_ram_mb": _round1(_avg([r.ram_used_mb for r in rows])),
        "peak_ram_mb": _round1(max((r.ram_used_mb or 0.0) for r in rows)),
        "avg_gpu_load": _round1(_avg([_pct(r.gpu_load) for r in rows])),
        "peak_gpu_load": max(_pct(r.gpu_load) for r in rows),
        "peak_gpu_temp_c": _round1(max(non_null_t)) if non_null_t else None,
        "peak_vram_mb": _round1(peak_vram_mb),
        "peak_vram_percent": _round1(max((r.vram_percent or 0.0) for r in rows)),
        "vram_total_mb": None,
        "tokens_total": int(tokens_total),
        "tokens_per_gb_vram": None,
        "avg_tps_per_gb_vram": None,
        "gpu_name": None,
    }
    gpu_name, vram_total_mb = _current_machine()
    summary["vram_total_mb"] = vram_total_mb
    summary["gpu_name"] = gpu_name
    gb_peak = peak_vram_mb / 1024.0
    if gb_peak > 0:
        summary["tokens_per_gb_vram"] = round(tokens_total / gb_peak, 2)
        if avg_tps:
            summary["avg_tps_per_gb_vram"] = round(float(avg_tps) / gb_peak, 2)

    # Decimate the series for the charts; bucket-average each column.
    if max_points == 0 or len(rows) <= max_points:
        series = _series_from(rows)
    else:
        bucket_n = -(-len(rows) // max_points)  # ceil
        t_series, cpu_series, ram_mb_series, ram_pct_series = [], [], [], []
        gpu_series, temp_series, vram_mb_series, vram_pct_series = [], [], [], []
        for i in range(0, len(rows), bucket_n):
            bucket = rows[i:i + bucket_n]
            t_series.append(_round1(_avg([r.t_offset for r in bucket])))
            cpu_series.append(_round1(_avg([r.cpu_percent for r in bucket])))
            ram_mb_series.append(_round1(_avg([r.ram_used_mb for r in bucket])))
            ram_pct_series.append(_round1(_avg([r.ram_percent for r in bucket])))
            gpu_series.append(_pct(_avg([r.gpu_load for r in bucket])))
            ntb = [r.gpu_temp_c for r in bucket if r.gpu_temp_c is not None]
            temp_series.append(_round1(_avg(ntb)) if ntb else None)
            vram_mb_series.append(_round1(_avg([r.vram_used_mb for r in bucket])))
            vram_pct_series.append(_round1(_avg([r.vram_percent for r in bucket])))
        series = {
            "t": t_series, "cpu_percent": cpu_series, "ram_used_mb": ram_mb_series,
            "ram_percent": ram_pct_series, "gpu_load": gpu_series, "gpu_temp_c": temp_series,
            "vram_used_mb": vram_mb_series, "vram_percent": vram_pct_series,
        }

    return {"run_id": run_id, "enabled": True, "summary": summary, "series": series}
