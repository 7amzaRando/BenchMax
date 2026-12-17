"""Stats package facade: re-exports every name the old ops/stats.py exposed.

The implementation is split by concern under this package (SQL aggregates,
charts, retry chains, anti-loop, run telemetry, category index, run reads);
``stats_common`` (the shared stats spec) stays at backend/ops/stats_common.py.
Importers keep using ``from backend.ops.stats import X`` unchanged.
"""

import logging

from backend.telemetry.monitor import get_system_metrics  # noqa: F401

logger = logging.getLogger(__name__)

from .sql_aggregates import (  # noqa: E402,F401
    _BATCH_STATS_MEMO_MAX, _BATCH_STATS_MEMO_TTL, _UNSET, _accuracy_pct,
    _add_scoring_columns, _batch_stats_memo, _batch_stats_memo_lock,
    _compute_batch_stats_sql, _compute_result_stats, _compute_run_stats_sql,
    _is_aggregate_row, _is_skipped_row, _is_skipped_sql, _parse_json_safe,
    _parsed_scoring_details, _result_views, _rv, _runs_generation,
    _scoring_details_of,
)
from .category_index import (  # noqa: E402,F401
    _CATEGORY_INDEX_CACHE_MAX, _backfill_category_map, _category_index,
    _category_index_cache, _category_index_lock, _sample_category_for_benchmark,
    _stored_result_category,
)
from .charts import (  # noqa: E402,F401
    _batch_summary_row, _build_aggregated_token_chart, _build_batch_latency_chart,
    _build_batch_summary, _build_histogram, _build_per_category_chart,
    _build_tps_histogram, _build_ttft_histogram, _decimate_token_rows,
)
from .retry_chain import (  # noqa: E402,F401
    _coerce_retry_id, _find_retry_children, _legacy_retry_cache,
    _legacy_retry_children, _legacy_retry_lock, _retry_of_from_params,
    _run_has_retry_links, compute_effective_stats, get_failure_breakdown,
    get_retry_summary, load_retry_chain, resolve_retry_root,
)
from .anti_loop import (  # noqa: E402,F401
    _anti_loop_for_poll, _run_token_budget, compute_anti_loop_aggregate,
    get_anti_loop,
)
from .run_reads import (  # noqa: E402,F401
    _build_token_stats_str, _compute_run_progress, _format_eta,
    get_depth_results, get_run_meta, get_run_status,
)
from .telemetry import get_run_telemetry  # noqa: E402,F401


# poll()/build_poll_payload()/_update_telemetry_history() moved to
# backend/ops/poll.py, which imports this module one-way. Re-export them
# lazily so `from backend.ops.stats import poll` keeps working without an
# import cycle at module load.
_POLL_REEXPORTS = ("poll", "build_poll_payload", "_update_telemetry_history")


def __getattr__(name):
    if name in _POLL_REEXPORTS:
        from backend.ops import poll as _poll_module
        return getattr(_poll_module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
