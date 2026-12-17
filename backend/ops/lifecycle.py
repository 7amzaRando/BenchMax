"""Run/batch/model-queue lifecycle: start, pause, resume, halt, threads.

Compatibility facade over the focused ``lifecycle_*`` modules:

- ``lifecycle_common``  — shared helpers (facade lookup, webhooks, run rows)
- ``lifecycle_run``     — benchmark thread, trigger/pause/resume/halt, notes
- ``lifecycle_batch``   — batch start + chaining
- ``lifecycle_queue``   — FIFO resume queue (enqueue/drain/list/cancel/move)
- ``lifecycle_retry``   — retry-failed bookkeeping

Every name this module exposed before the split is still importable here.
Tests and callers patch attributes on THIS module; the moved code resolves
those names through :func:`backend.ops.lifecycle_common.facade`, so the
patches keep working exactly as when everything lived in one file.
"""

# ruff: noqa: F401  (this module is a re-export facade; imports are its API)

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Optional

import pandas as pd

from backend.config import AGGREGATE_TASK_IDS
from backend.database import Run, get_db

import backend.ops.state as _state  # noqa: E402
from backend.ops.state import (  # noqa: E402
    _halt_events,
    _batch_lock,
    _halt_events_lock,
    _active_threads,
    _active_threads_lock,
    MAX_CONCURRENT_RUNS,
    _run_slots,
    _resume_queue,
    _resume_queue_lock,
    _resume_drain_lock,
    active_model_queue_id,
    clear_active_batch, set_active_batch,
)

from backend.ops.bench import (
    _build_run_params,
    clamp_stream_opts,
    _instantiate_benchmark,
    _make_client,
    _run_async,
    benchmark_exists,
    expand_paired_benchmarks,
    paired_role_map,
    HUMANEVAL_PAIR,
)
from backend.ops.stats import (
    _build_batch_summary,
)
from backend.ops.run_options import RunOptions, resolve_run_options

from backend.ops.lifecycle_common import (
    _fire_progress,
    _fire_terminal_progress,
    _RunRequest,
    _create_run_row,
    _paired_runs,
    _finalize_run_observability,
)
from backend.ops.lifecycle_queue import (
    _enqueue_request,
    _enqueue_resume,
    _any_benchmark_thread_active,
    _is_local_api_url,
    _drain_resume_queue,
    list_queued_resumes,
    drop_queued_entry,
    cancel_queued_resume,
    move_queued_resume,
)
from backend.ops.lifecycle_batch import (
    _chain_batch,
    start_batch,
)
from backend.ops.lifecycle_run import (
    _start_benchmark_thread,
    trigger_run,
    pause_run,
    resume_run,
    halt_run,
    update_run_notes,
)
from backend.ops.lifecycle_retry import (
    RETRY_AGGREGATE_TASK_IDS,
    _RETRY_CHAIN_MAX,
    retry_failed_samples,
)

logger = logging.getLogger(__name__)
