"""SQL aggregates, row views and the batch-stats memo (split from ops/stats.py)."""

import json
import logging
import threading
import time

from sqlalchemy import (
    Float as sa_Float, Integer as sa_Integer, case as sa_case,
    cast as sa_cast, func as sa_func, or_ as sa_or,
)

from backend.database import Result, Run
from backend.ops.json_fields import is_skipped_details, parse_json_dict, skipped_sql
from backend.ops.state import get_live_stats
from backend.ops.stats_common import (
    AGGREGATE, MEDIAN_PRECISION, SKIPPED,
    accuracy_pct, average_of_positive, average_tokens, classify_row,
    median_tokens, median_tokens_sorted, round_avg,
    sql_median_tokens, sql_row_predicates, sql_sample_tokens,
)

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
    precision its correct/total ratio actually produced. Delegates to the
    canonical rule (stats_common.accuracy_pct) so SQL, row and live paths
    share one rounding.
    """
    return accuracy_pct(correct, total)


def _parse_json_safe(value):
    """Parse a JSON string into a dict; tolerate None/legacy garbage.

    Thin alias over the canonical parser (backend/ops/json_fields.py) so every
    consumer shares one fallback policy: malformed -> {}.
    """
    return parse_json_dict(value)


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
    sd = parse_json_dict(raw)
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
        raw = row.get("scoring_details")
        # Same canonical parser (and fallback) as the ORM path below.
        return parse_json_dict(raw) if raw else None
    return _parsed_scoring_details(row)


def _result_views(results, include_sample_meta: bool = True) -> list[dict]:
    """Typed per-row view built once per load — ``scoring_details`` parsed once.

    Feeds the stats/histogram/chart/table builders in the run-details path so
    no builder re-parses JSON. Dict rows are accepted everywhere a Result row
    was (see ``_rv``), so the builders stay callable with plain ORM lists too.

    ``include_sample_meta=False`` leaves ``sample_meta`` empty WITHOUT touching
    the column: the run-details path does not eager-load ``sample_meta_json``
    (large per row), so reading it here would trigger one lazy SELECT per row.
    Callers that skipped it read it back only for the rows they actually show.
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
        sample_meta = {}
        if include_sample_meta:
            sample_meta = _parse_json_safe(_rv(r, "sample_meta_json")) or {}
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
            "sample_meta": sample_meta,
            "scoring_details": sd,
            "skipped": skipped,
            "category": category,
            # NOTE: the category chart reads raw sd (not this pre-filtered
            # "category") so its "unknown"-category output stays byte-identical
            # to the pre-refactor path.
        })
    return views


def _add_scoring_columns(row: dict, result) -> dict:
    row = dict(row)
    extra = _scoring_details_of(result)
    if isinstance(extra, dict):
        for k, v in extra.items():
            if k not in row:
                row[k] = v
    return row


def _compute_run_stats_sql(db, run_id: int) -> dict:
    """Compute aggregate result statistics for a single run via SQL."""
    batch = _compute_batch_stats_sql(db, [run_id])
    return batch.get(run_id, {
        "tps_vals": [], "ttft_vals": [], "prompt_tps_vals": [],
        "total_tk": 0, "think_tk": 0, "resp_tk": 0,
        "avg_tps": 0.0, "avg_ttft": 0.0, "avg_prompt_tps": 0.0,
        "avg_tokens": 0, "median_tokens": 0.0, "accuracy": 0.0, "correct": 0, "total": 0, "skipped": 0,
        "no_answer": 0,
    })


def _is_skipped_sql():
    """Rows skipped because Docker was unavailable (CRUXEval/LiveBench code slices).

    Delegates to the canonical SQL predicate in backend/ops/json_fields.py
    (kept next to the Python predicate it mirrors).
    Excluded from correctness and token totals — they are not graded samples at all.
    """
    return skipped_sql(Result.scoring_details)


def _is_skipped_row(r) -> bool:
    if isinstance(r, dict):
        return bool(r.get("skipped"))
    return is_skipped_details(_parsed_scoring_details(r))


# Short-TTL memo for _compute_batch_stats_sql. poll() is called every ~3s
# (and History/leaderboard reads more often than a run's results change);
# each call otherwise re-runs the full aggregate incl. the SQLite
# window-function median.
#
# Correctness: the memo can NEVER serve rows from a logically different
# state. It is keyed by the sorted run-id set and validated by a cheap
# run-table generation (COUNT/MAX(id)/MAX(created_at) over just those runs,
# plus a run-status digest so a run finishing invalidates the entry at once):
# a wiped or reseeded database always produces new run rows with a new
# created_at, so a stale entry can never leak across it. The expensive
# results fingerprint (COUNT/MAX(id)/MAX(created_at) over Result rows) is only
# computed once the TTL has expired, and it still refreshes the TTL without
# recomputing when nothing changed. Within the TTL the memo is served blindly
# by design: a live run's aggregate may lag new samples by up to the TTL.
# Single-process only (like all ops state); bounded to 128 keys; nested dicts
# are treated as read-only and shallow-copied at the boundary.
_BATCH_STATS_MEMO_TTL = 10.0
_BATCH_STATS_MEMO_MAX = 128
# ids -> (computed_at, run_generation, results_fingerprint, result)
_batch_stats_memo: dict[tuple, tuple[float, tuple, tuple, dict]] = {}
_batch_stats_memo_lock = threading.Lock()


def _runs_generation(db, ids_sorted: tuple | None = None) -> tuple:
    """Cheap identity of run rows (milliseconds), used as a cache generation.

    Unlike the Result fingerprint this never scans result rows, so it can be
    checked on every call. It changes whenever the database is wiped/reseeded
    (fresh run rows carry a fresh created_at), which is exactly when cached
    aggregates must not be reused. ``ids_sorted=None`` fingerprints the whole
    runs table (legacy retry-link discovery); an empty id tuple is empty by
    definition.
    """
    if ids_sorted is not None and not ids_sorted:
        return (0, 0, "")
    query = db.query(
        sa_func.count(Run.id),
        sa_func.coalesce(sa_func.max(Run.id), 0),
        sa_func.max(Run.created_at),
    )
    if ids_sorted is not None:
        query = query.filter(Run.id.in_(ids_sorted))
    row = query.first()
    ts = row[2].isoformat() if row and row[2] else ""
    if ids_sorted is None:
        return (int(row[0] or 0), int(row[1] or 0), ts)
    # Status digest: a run flipping to COMPLETED/FAILED/HALTED must invalidate
    # the memo immediately, otherwise a snapshot taken while the run had few
    # (or no) committed results could be served for the whole TTL after it
    # finished. current_index is deliberately NOT included - it changes on
    # every batch commit and would defeat the memo during a live run.
    statuses = tuple(
        (int(rid), str(st or ""))
        for rid, st in db.query(Run.id, Run.status)
        .filter(Run.id.in_(ids_sorted)).order_by(Run.id)
    )
    return (int(row[0] or 0), int(row[1] or 0), ts, statuses)


def _compute_batch_stats_sql(db, run_ids: list[int]) -> dict[int, dict]:
    """Compute aggregate stats for multiple runs in a single SQL query (avoids N+1)."""
    if not run_ids:
        return {}
    ids_sorted = tuple(sorted(set(run_ids)))
    generation = _runs_generation(db, ids_sorted)
    with _batch_stats_memo_lock:
        hit = _batch_stats_memo.get(ids_sorted)
        if hit and hit[1] == generation and (time.monotonic() - hit[0]) < _BATCH_STATS_MEMO_TTL:
            return dict(hit[3])  # shallow copy; nested dicts shared read-only
    # TTL expired (or no entry): only now pay for the results fingerprint.
    fp_row = db.query(
        sa_func.count(Result.id),
        sa_func.coalesce(sa_func.max(Result.id), 0),
        sa_func.max(Result.created_at),
    ).filter(Result.run_id.in_(ids_sorted)).first()
    fp_ts = fp_row[2].isoformat() if fp_row and fp_row[2] else ""
    fingerprint = (int(fp_row[0] or 0), int(fp_row[1] or 0), fp_ts)
    with _batch_stats_memo_lock:
        hit = _batch_stats_memo.get(ids_sorted)
        if hit and hit[1] == generation and hit[2] == fingerprint:
            # Same rows as the last computation: refresh the TTL, skip the work.
            _batch_stats_memo[ids_sorted] = (time.monotonic(), generation, fingerprint, hit[3])
            return dict(hit[3])
    # R1 (stats_common): skipped rows are excluded and counted; aggregate
    # pseudo-rows are excluded but are NOT skips. The same predicates drive the
    # median window query below so every aggregate sees one row set.
    skipped_pred, _aggregate_pred, graded = sql_row_predicates(
        Result.task_id, Result.scoring_details)
    token_expr = sql_sample_tokens(Result.thinking_tokens, Result.response_tokens)
    rows = db.query(
        Result.run_id,
        sa_func.count(Result.id).label("total"),
        sa_func.sum(sa_case((graded, 1), else_=0)).label("gradable"),
        sa_func.sum(sa_case((skipped_pred, 1), else_=0)).label("skipped"),
        sa_func.sum(sa_case((graded, sa_cast(Result.correct, sa_Integer)), else_=0)).label("correct"),
        sa_func.avg(sa_case((graded & (Result.tps > 0), Result.tps), else_=None)).label("avg_tps"),
        sa_func.avg(sa_case((graded & (Result.ttft > 0), Result.ttft), else_=None)).label("avg_ttft"),
        sa_func.avg(sa_case(
            (graded & (Result.ttft > 0) & (Result.prompt_tokens > 0),
             sa_cast(Result.prompt_tokens, sa_Float) / Result.ttft),
            else_=None
        )).label("avg_prompt_tps"),
        sa_func.sum(sa_case((graded, token_expr), else_=0)).label("total_tk"),
        sa_func.sum(sa_case((graded, sa_func.coalesce(Result.thinking_tokens, 0)), else_=0)).label("think_tk"),
        sa_func.sum(sa_case((graded, sa_func.coalesce(Result.response_tokens, 0)), else_=0)).label("resp_tk"),
        # Mirrors is_no_answer_result() (ops/state.py): cut-off-mid-thinking
        # error text or the explicit scoring_details flag. The live stats keep
        # this in memory; the SQL fallback must not silently report 0.
        sa_func.sum(sa_case((graded & sa_or(
            Result.error_message.like("%cut off mid-thinking%"),
            Result.scoring_details.like('%"no_answer": true%'),
            Result.scoring_details.like('%"no_answer":true%')), 1), else_=0)).label("no_answer"),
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
            median_tk[rid] = (
                median_tokens_sorted(live["tk_list"])
                if live is not None and live.get("tk_list") else 0.0
            )
    if needs_window:
        # R3 over SQL rows: the same median definition the row/live paths use.
        median_tk.update(sql_median_tokens(
            db, Result.run_id, token_expr, needs_window, graded))
        # Lazy backfill: persist the computed median once so a legacy terminal
        # run never re-runs the window sort on a later aggregate. Only a
        # missing value is written; a run whose meta already carries one (e.g.
        # finalization won a race) is left untouched.
        backfilled = False
        for rid in needs_window:
            try:
                run_row = db.query(Run).filter(Run.id == rid).first()
                if run_row is None:
                    continue
                meta = run_row.get_meta()
                if isinstance(meta.get("median_tokens"), (int, float)):
                    continue
                meta["median_tokens"] = round(float(median_tk.get(rid, 0.0)), 1)
                run_row.run_meta_json = json.dumps(meta, default=str)
                backfilled = True
            except Exception:
                logger.debug("median_tokens backfill failed for run %s", rid, exc_info=True)
        if backfilled:
            # Commit without expiring the caller's loaded objects: this runs
            # inside read paths (history/leaderboard/poll) whose Run rows are
            # still being iterated after we return, and an expiry here would
            # turn that loop into an N+1 reload.
            expire = db.expire_on_commit
            db.expire_on_commit = False
            try:
                db.commit()
            except Exception:
                logger.debug("median_tokens backfill commit failed", exc_info=True)
                db.rollback()
            finally:
                db.expire_on_commit = expire
    result = {}
    for row in rows:
        total = int(row.gradable or 0)
        correct = int(row.correct or 0)
        result[row.run_id] = {
            "tps_vals": [], "ttft_vals": [], "prompt_tps_vals": [],
            "total_tk": int(row.total_tk or 0), "think_tk": int(row.think_tk or 0), "resp_tk": int(row.resp_tk or 0),
            "avg_tps": round_avg(row.avg_tps),
            "avg_ttft": round_avg(row.avg_ttft),
            "avg_prompt_tps": round_avg(row.avg_prompt_tps),
            "avg_tokens": average_tokens(int(row.total_tk or 0), total),
            "median_tokens": round(float(median_tk.get(row.run_id, 0.0)), MEDIAN_PRECISION),
            "accuracy": _accuracy_pct(correct, total),
            "correct": correct, "total": total, "skipped": int(row.skipped or 0),
            "no_answer": int(row.no_answer or 0),
        }
    # Fill in missing run_ids (no results yet) with empty stats
    for rid in run_ids:
        if rid not in result:
            result[rid] = {
                "tps_vals": [], "ttft_vals": [], "prompt_tps_vals": [],
                "total_tk": 0, "think_tk": 0, "resp_tk": 0,
                "avg_tps": 0.0, "avg_ttft": 0.0, "avg_prompt_tps": 0.0,
                "avg_tokens": 0, "median_tokens": 0.0, "accuracy": 0.0, "correct": 0, "total": 0, "skipped": 0,
                "no_answer": 0,
            }
    with _batch_stats_memo_lock:
        if len(_batch_stats_memo) >= _BATCH_STATS_MEMO_MAX:
            _batch_stats_memo.clear()
        _batch_stats_memo[ids_sorted] = (time.monotonic(), generation, fingerprint, dict(result))
    return result


def _is_aggregate_row(r) -> bool:
    """The BenchMax Personal/Lite/Tectonic BMS rollup pseudo-rows are not
    graded samples (R1 in stats_common) — exclude them from correctness and
    token totals."""
    return classify_row(_rv(r, "task_id"), skipped=False) == AGGREGATE


def _compute_result_stats(results):
    """Compute aggregate statistics from a list of Result objects.

    Applies the canonical rules in backend/ops/stats_common.py (R1-R4): skipped
    rows are excluded and counted, aggregate pseudo-rows are excluded, and every
    headline number uses the same rounding as the SQL and live paths.
    Single-pass over results for O(N).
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
        kind = classify_row(_rv(r, "task_id"), skipped=_is_skipped_row(r))
        if kind == SKIPPED:
            skipped += 1
            continue
        if kind == AGGREGATE:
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
        "avg_tps": average_of_positive(tps_vals),
        "avg_ttft": average_of_positive(ttft_vals),
        "avg_prompt_tps": average_of_positive(prompt_tps_vals),
        "avg_tokens": average_tokens(total_tk, total),
        "median_tokens": median_tokens(token_vals),
        "accuracy": accuracy_pct(correct, total),
        "correct": correct,
        "total": total,
        "skipped": skipped,
    }
