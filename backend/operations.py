"""Legacy-compatibility re-export layer over backend/ops/* (a subset, not a complete facade).

Why: operations.py grew into a ~3,300-line god module holding every domain
(run lifecycle, stats, reads, exports, datasets). The implementation now lives
in focused modules under backend/ops/. This file keeps the long-standing
``from backend.operations import X`` imports working for the names that
historical callers (api.py, tests, scripts) actually use, plus the shared
mutable state objects. It deliberately does NOT mirror every public name in
backend/ops/*: many newer ops functions are only available from their domain
module. New code should import from ``backend.ops.<domain>`` directly.
"""

import logging
import threading  # noqa: F401  (re-exported so ops.threading patch paths keep working)


# Shared mutable state — single source of truth lives in backend/ops/state.py.
# This module re-exports the names so existing imports
# (``from backend.operations import telemetry_history`` etc.) keep working.
# IMPORTANT: scalar/list rebinds must go through ``_state`` attribute writes
# or the helpers in state.py — never bare ``X = ...`` (that would fork the
# binding and split the state again).
import backend.ops.state as _state  # noqa: E402,F401
from backend.ops.state import (  # noqa: E402,F401
    MAX_HISTORY_LEN,
    telemetry_history,
    _docker_daemon_running,
    _halt_events,
    _EMA_ALPHA,
    _batch_lock,
    _halt_events_lock,
    _telemetry_lock,
    _active_threads,
    _active_threads_lock,
    _model_queue_state,
    _model_queue_lock,
    MAX_CONCURRENT_RUNS,
    _run_slots,
)
from backend.ops.bench import (  # noqa: E402,F401
    BENCHMARK_CLASSES,
    _build_run_params,
    _make_client,
    _run_async,
    _instantiate_benchmark,
)
from backend.ops.stats import (  # noqa: E402,F401
    _add_scoring_columns,
    _stored_result_category,
    _sample_category_for_benchmark,
    _backfill_category_map,
    _compute_run_stats_sql,
    _compute_batch_stats_sql,
    _compute_run_progress,
    _build_token_stats_str,
    _compute_result_stats,
    _build_histogram,
    _build_tps_histogram,
    _build_ttft_histogram,
    _build_aggregated_token_chart,
    _build_per_category_chart,
    _build_batch_latency_chart,
    _build_batch_summary,
    get_run_status,
    get_run_meta,
    get_depth_results,
    load_retry_chain,
    resolve_retry_root,
    compute_effective_stats,
    get_retry_summary,
    get_run_telemetry,
    compute_anti_loop_aggregate,
    get_anti_loop,
)
from backend.ops.poll import (  # noqa: E402,F401
    _update_telemetry_history,
    build_poll_payload,
    poll,
)
from backend.ops.lifecycle import (  # noqa: E402,F401
    _start_benchmark_thread,
    _chain_batch,
    trigger_run,
    start_batch,
    pause_run,
    resume_run,
    halt_run,
    update_run_notes,
    retry_failed_samples,
    list_queued_resumes,
    cancel_queued_resume,
    move_queued_resume,
)
from backend.ops.modelqueue import (  # noqa: E402,F401
    _queue_skip_model_requested,
    _clear_skip_model_flag,
    _queue_halted,
    _run_model_queue_in_thread,
    start_model_queue,
    get_model_queue_state,
    halt_model_queue,
    skip_current_model,
    resume_model_queue,
    restore_interrupted_model_queues,
)
from backend.ops.reads import (  # noqa: E402,F401
    load_history,
    load_run_details,
    load_batch_summary,
    load_leaderboard,
    delete_leaderboard_entry,
    delete_runs,
    clear_all_history,
    load_cross_comparison,
)
from backend.ops.exports import (  # noqa: E402,F401
    CARD_VERSION,
    _run_params_for_export,
    _result_to_export_dict,
    _export_dataframe,
    export_results,
    export_batch_results,
    export_all_history,
    export_selected_runs,
    export_leaderboard,
    export_comparison,
    export_run_markdown,
    export_all_history_markdown,
    _fmt_ctx_k,
    _query_card_model_info,
    build_trusted_card,
    generate_diff,
)
from backend.ops.update import (  # noqa: E402,F401
    get_version_info,
    clear_version_cache,
    is_newer,
    get_mcp_info,
    install_mcp_configs,
    MCP_CLIENTS,
)
from backend.ops.webhooks import (  # noqa: E402,F401
    register_webhook,
    list_webhooks,
    delete_webhook,
    fire_run_webhook,
)
from backend.ops.datasets import (  # noqa: E402,F401
    _dataset_scan_cache,
    _dataset_scan_cache_time,
    _DATASET_SCAN_CACHE_TTL,
    HF_TOKEN_FILE,
    normalize_provider_url,
    get_default_provider,
    set_default_provider,
    resolve_api_url,
    check_provider_health,
    list_provider_models,
    _dataset_files,
    _docker_runtime_issues,
    check_benchmark_readiness,
    _scan_datasets,
    connect_lm_studio,
    install_dataset,
    install_all_missing,
    start_install_job,
    start_install_all_job,
    get_install_status,
    cancel_install_job,
    build_docker_image,
    get_docker_status,
    _load_hf_token,
    _harden_secret_file,
    _save_hf_token,
)

logger = logging.getLogger(__name__)

__all__ = [
    "BENCHMARK_CLASSES",
    "_build_run_params", "_make_client", "_run_async", "_instantiate_benchmark",
    "telemetry_history", "MAX_HISTORY_LEN", "_EMA_ALPHA",
    "poll", "trigger_run", "start_batch", "pause_run", "resume_run", "halt_run",
    "list_queued_resumes", "cancel_queued_resume", "move_queued_resume",
    "start_model_queue", "get_model_queue_state", "halt_model_queue", "skip_current_model",
    "resume_model_queue", "restore_interrupted_model_queues",
    "connect_lm_studio", "check_benchmark_readiness",
    "load_history", "load_run_details", "load_batch_summary", "load_leaderboard",
    "load_cross_comparison", "generate_diff", "build_trusted_card",
    "export_results", "export_batch_results", "export_all_history", "export_selected_runs",
    "export_leaderboard", "export_comparison", "export_run_markdown", "export_all_history_markdown",
    "delete_runs", "delete_leaderboard_entry", "clear_all_history",
    "install_dataset", "install_all_missing", "start_install_job",
    "start_install_all_job", "get_install_status", "cancel_install_job",
    "build_docker_image", "get_docker_status",
    "normalize_provider_url", "get_default_provider", "set_default_provider",
    "resolve_api_url", "check_provider_health", "list_provider_models",
    "register_webhook", "list_webhooks", "delete_webhook", "fire_run_webhook",
    "get_run_status", "get_run_meta", "update_run_notes", "get_depth_results", "build_poll_payload",
    "retry_failed_samples", "load_retry_chain", "resolve_retry_root",
    "compute_effective_stats", "get_retry_summary", "get_run_telemetry",
    "get_version_info", "clear_version_cache", "is_newer", "get_mcp_info",
    "install_mcp_configs", "MCP_CLIENTS",
]
