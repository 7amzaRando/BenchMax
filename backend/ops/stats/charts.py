"""Chart and table shaping for run details and batch summaries (split from ops/stats.py)."""

from typing import Optional

import pandas as pd
from sqlalchemy.orm import joinedload

from backend.database import Result, Run, get_db
from .sql_aggregates import _compute_result_stats, _rv, _scoring_details_of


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


def _batch_summary_row(run, stats: dict) -> dict:
    """One row of the batch-summary table.

    Single source for the shape built by both the poll payload (ops/poll.py)
    and ``_build_batch_summary`` below, so the live and details views can
    never drift.
    """
    return {
        "Run ID": run.id,
        "Benchmark": run.benchmark_name,
        "Status": run.status,
        "Correct": stats["correct"],
        "Total": stats["total"],
        "Accuracy": f"{stats['accuracy']}%" if stats["total"] else "0%",
        "Avg TPS": stats["avg_tps"],
        "Avg TTFT": f"{stats['avg_ttft']}s" if stats["avg_ttft"] else "0s",
        "Total Tokens": stats["total_tk"],
    }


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
            rows.append(_batch_summary_row(r, stats))
        return pd.DataFrame(rows) if rows else pd.DataFrame()
