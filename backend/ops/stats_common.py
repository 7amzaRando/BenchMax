"""Canonical aggregation rules for run statistics.

Four surfaces compute the same headline numbers from different data shapes and
must agree:

================  ===================================  ==========================
surface           implementation                       input shape
================  ===================================  ==========================
SQL aggregate     ``stats._compute_batch_stats_sql``   Result columns (SQLite)
in-memory rows    ``stats._compute_result_stats``      ORM rows / typed views
live counters     ``state.live_stats_to_display``      running sums (ops/state)
per-run wrapper   ``stats._compute_run_stats_sql``     delegates to the SQL path
================  ===================================  ==========================

The rules below are the single source of truth; every path adapts its input to
them instead of re-deriving them. When a path cannot honour a rule, the
divergence is listed in ``INTENTIONAL_DIVERGENCES`` instead of happening
silently.

R1  Sample eligibility (checked in this order):
      * skipped row (``scoring_details.skipped``) -> excluded from every
        aggregate, counted in ``skipped``;
      * aggregate pseudo-row (``task_id`` in ``AGGREGATE_TASK_IDS``) ->
        excluded from every aggregate, NOT counted in ``skipped`` (it is a
        rollup, not a sample);
      * everything else -> graded. A NULL task_id is graded: it is not one of
        the known aggregate ids.
R2  Averages (each rounds to 1 decimal, 0.0 when no row qualifies):
      * avg_tps = mean of tps over graded rows with tps > 0;
      * avg_ttft = mean of ttft over graded rows with ttft > 0;
      * avg_prompt_tps = mean of prompt_tokens / ttft over graded rows with
        ttft > 0 AND prompt_tokens > 0.
R3  Tokens: per-sample tokens = thinking_tokens + response_tokens (NULL -> 0);
    total/think/resp are sums over graded rows; avg_tokens = total_tk / graded
    count (1 decimal); median_tokens = median of per-sample tokens over graded
    rows (1 decimal, 0.0 when empty).
R4  Accuracy: correct / graded count * 100 at 2 decimals (0.0 when the count
    is 0). ``correct`` counts graded rows only.

INTENTIONAL_DIVERGENCES:
  * Live counters (``state.live_stats_to_display``) never see skipped rows:
    ``state.update_live_stats`` drops them before counting (they must not even
    create a live slot) and the running snapshot keeps no skip tally, so the
    live view reports ``skipped: 0``. The persisted aggregate is the source of
    truth for that count. Every other field follows R2-R4 exactly.
  * Live counters are a running fold. The batch-stats memo may serve an
    aggregate up to its TTL behind new samples: that is a cache property, not
    an aggregation rule.
"""

from __future__ import annotations

import statistics

from sqlalchemy import (
    Integer as sa_Integer,
    and_ as sa_and,
    cast as sa_cast,
    func as sa_func,
    not_ as sa_not,
    or_ as sa_or,
)

from backend.config import AGGREGATE_TASK_IDS
from backend.ops.json_fields import skipped_sql

# Rounding used by every surface. A benchmark score must keep the precision
# its correct/total ratio actually produced (67.69 must never display as 67.7).
ACCURACY_PRECISION = 2
AVG_PRECISION = 1
MEDIAN_PRECISION = 1
AVG_TOKENS_PRECISION = 1

# Row classes produced by classify_row().
GRADED = "graded"
SKIPPED = "skipped"
AGGREGATE = "aggregate"


# ── Rule application (shared by every adapter) ─────────────────────────────

def accuracy_pct(correct: int, total: int) -> float:
    """R4: accuracy percentage at the canonical 2-decimal precision."""
    return round(correct / total * 100, ACCURACY_PRECISION) if total else 0.0


def round_avg(value) -> float:
    """R2: round a precomputed mean (e.g. a SQL AVG) to the canonical precision."""
    return round(float(value), AVG_PRECISION) if value else 0.0


def average_from_sums(value_sum: float, count: int) -> float:
    """R2: 1-decimal mean from a running (sum, count) pair; 0.0 when empty."""
    return round(value_sum / count, AVG_PRECISION) if count else 0.0


def average_of_positive(values) -> float:
    """R2: mean over positive values only (None/0 are not samples)."""
    vals = [v for v in values if v and v > 0]
    return average_from_sums(sum(vals), len(vals))


def average_tokens(total_tokens: int, samples: int) -> float:
    """R3: tokens per graded sample at 1-decimal precision."""
    return round(total_tokens / samples, AVG_TOKENS_PRECISION) if samples else 0.0


def median_tokens(values) -> float:
    """R3: median of per-sample token counts, 1-decimal rounded."""
    vals = list(values)
    return round(float(statistics.median(vals)), MEDIAN_PRECISION) if vals else 0.0


def median_tokens_sorted(sorted_values) -> float:
    """R3 for already-sorted sequences (live counters keep ``tk_list`` sorted).

    Identical output to median_tokens(); O(1) instead of a re-sort per poll.
    """
    n = len(sorted_values)
    if not n:
        return 0.0
    mid = n // 2
    m = float(sorted_values[mid]) if n % 2 else (sorted_values[mid - 1] + sorted_values[mid]) / 2
    return round(m, MEDIAN_PRECISION)


# ── Adapters: in-memory rows ───────────────────────────────────────────────

def classify_row(task_id, *, skipped: bool) -> str:
    """R1 for in-memory rows: a skipped row wins over the aggregate check."""
    if skipped:
        return SKIPPED
    if task_id and task_id in AGGREGATE_TASK_IDS:
        return AGGREGATE
    return GRADED


# ── Adapters: SQL rows ─────────────────────────────────────────────────────

def sql_row_predicates(task_id_col, scoring_details_col):
    """R1 for SQL rows: ``(skipped, aggregate, graded)`` predicates.

    ``task_id_col.isnot(None)`` keeps NULL task ids graded, exactly like
    classify_row(): a bare ``IN`` is NULL (not false) for NULL and would drop
    the row from the graded set.
    """
    skipped = skipped_sql(scoring_details_col)
    aggregate = sa_and(task_id_col.isnot(None),
                       task_id_col.in_(tuple(AGGREGATE_TASK_IDS)))
    graded = sa_not(sa_or(skipped, aggregate))
    return skipped, aggregate, graded


def sql_sample_tokens(thinking_col, response_col):
    """R3 per-sample token expression (NULL token columns read as 0)."""
    return sa_func.coalesce(thinking_col, 0) + sa_func.coalesce(response_col, 0)


def sql_median_tokens(db, run_id_col, token_expr, run_ids, graded) -> dict[int, float]:
    """R3 over SQL rows: median per-sample tokens per run (window query).

    Returns only run ids with at least one graded row; callers default missing
    ids to 0.0. Values are already rounded per MEDIAN_PRECISION so a caller can
    persist them verbatim.
    """
    if not run_ids:
        return {}
    sub = (
        db.query(run_id_col.label("run_id"), token_expr.label("tk"))
        .filter(run_id_col.in_(run_ids), graded)
        .subquery()
    )
    rn = sa_func.row_number().over(partition_by=sub.c.run_id, order_by=sub.c.tk).label("rn")
    cnt = sa_func.count().over(partition_by=sub.c.run_id).label("cnt")
    ranked = db.query(sub.c.run_id, sub.c.tk, rn, cnt).subquery()
    # Cast back to INTEGER for floor semantics: odd counts collapse onto the
    # single middle row; even counts select the two middle rows.
    mid_lo = sa_cast((ranked.c.cnt + 1) / 2, sa_Integer)
    mid_hi = sa_cast(ranked.c.cnt / 2 + 1, sa_Integer)
    mid_rows: dict[int, list[int]] = {}
    for rid, tk in db.query(ranked.c.run_id, ranked.c.tk).filter(
        ranked.c.rn >= mid_lo, ranked.c.rn <= mid_hi
    ).all():
        mid_rows.setdefault(rid, []).append(int(tk))
    return {rid: round(float(statistics.fmean(vals)), MEDIAN_PRECISION)
            for rid, vals in mid_rows.items()}
