"""Shared mutable state for operations — single source of truth.

Extracted from backend/operations.py:27-63 to break the 2307L god-file.
All queue/batch/telemetry globals live here; other ops modules import from here
to avoid circular `from backend.operations import X` cycles.
"""
import bisect
import threading
import time
from typing import Any, Dict

from backend.ops.json_fields import is_skipped_details
from backend.ops.stats_common import (
    GRADED, accuracy_pct, average_from_sums, average_tokens, classify_row,
    median_tokens_sorted,
)

MAX_HISTORY_LEN = 300
telemetry_history: list[dict] = []
_active_batch_id: str | None = None
_batch_start_time: float | None = None

def _docker_daemon_running() -> bool:
    """Patchable Docker-daemon seam for dataset readiness (see ops/datasets).

    Delegates to the sandbox layer's public probe, which already reports
    "unavailable" for a missing CLI, a wedged daemon or an OS error instead
    of raising. Kept as a named function so tests can replace this seam
    without touching the sandbox layer.
    """
    from backend.sandbox.docker_executor import is_docker_available
    return bool(is_docker_available())

_halt_events: dict[int, threading.Event] = {}
# Unlike halt, a pause inside a model queue must keep the benchmark thread
# alive (and the model loaded) so resume continues on the same model. The
# standard pause path exits the thread and uses a fresh thread on resume,
# which would score against whatever model is loaded at that moment.
_pause_events: dict[int, threading.Event] = {}
_pause_events_lock = threading.Lock()
_EMA_ALPHA = 0.15
_batch_lock = threading.RLock()  # re-entrant: helpers may be called inside `with _batch_lock`
_halt_events_lock = threading.Lock()
_telemetry_lock = threading.Lock()
_active_threads: dict[int, threading.Thread] = {}
_active_threads_lock = threading.Lock()

# --- Resume queue -----------------------------------------------------------
# Resumed runs are queued FIFO and started one at a time. A resumed run is
# only allowed to spawn its benchmark thread when no other benchmark thread is
# registered (running or just registered); otherwise it stays PENDING in this
# queue and ``_drain_resume_queue()`` starts it when a thread finishes. This
# keeps two resumed runs from hammering a single local model server at once.
# ``_resume_drain_lock`` makes the busy-check + pop + start atomic so two
# threads finishing at the same instant can't both start a queued run, and a
# thread registering is never half-visible to a drain.
_resume_queue: list[dict] = []
_resume_queue_lock = threading.Lock()
_resume_drain_lock = threading.RLock()
_ema_state: dict = {"cpu": 0.0, "gpu": 0.0}

_model_queue_state: dict = {
    "queue_id": None,
    "models": [],
    "current_model_index": 0,
    "total_models": 0,
    "benchmarks_per_model": {},
    "current_benchmark": "",
    "status": "idle",
    "message": "",
    "skip_model": False,
}
_model_queue_lock = threading.RLock()

# --- Concurrency cap -------------------------------------------------------
# BenchMax is a single-process local app: every run spawns a daemon thread.
# The semaphore bounds that growth so a batch/model-queue accident can't
# spawn unbounded threads. Callers treat a refused acquire as "server busy".
MAX_CONCURRENT_RUNS = 4
_run_slots = threading.Semaphore(MAX_CONCURRENT_RUNS)

# --- Single-source mutation helpers --------------------------------------
# Scalar/list rebinds MUST go through these (or direct ``_state.X = ...``
# attribute writes). Bare ``from ... import X`` + ``X = ...`` in another
# module would fork a second binding and silently split the state.


def set_active_batch(batch_id: str | None, start_time: float | None = None) -> None:
    """Set the active batch marker (thread-safe)."""
    global _active_batch_id, _batch_start_time
    with _batch_lock:
        _active_batch_id = batch_id
        _batch_start_time = start_time


def clear_active_batch() -> None:
    """Clear the active batch marker (thread-safe)."""
    set_active_batch(None, None)


def get_active_batch() -> tuple[str | None, float | None]:
    """Consistent (batch_id, start_time) snapshot under one lock acquisition."""
    with _batch_lock:
        return _active_batch_id, _batch_start_time


def batch_is_active(batch_id: str) -> bool:
    """True only when ``batch_id`` is the currently marked batch."""
    with _batch_lock:
        return _active_batch_id == batch_id


# --- Live per-run progress / ETA -------------------------------------------
# Moved here from benchmarks/base.py so reads (ops.stats) no longer have to
# import the benchmark layer just to display progress. base.py re-exports all
# of these names, so existing imports keep working.
_live_progress: Dict[int, int] = {}
_live_progress_lock = threading.Lock()


def set_live_progress(run_id: int, completed: int) -> None:
    with _live_progress_lock:
        _live_progress[run_id] = completed


def get_live_progress(run_id: int) -> int | None:
    with _live_progress_lock:
        return _live_progress.get(run_id)


def clear_live_progress(run_id: int) -> None:
    with _live_progress_lock:
        _live_progress.pop(run_id, None)


def clear_all_live_progress() -> None:
    with _live_progress_lock:
        _live_progress.clear()


# (monotonic start, index at start) recorded when the run flips to RUNNING.
_live_started: Dict[int, tuple] = {}
_live_started_lock = threading.Lock()


def set_live_start(run_id: int, index_at_start: int) -> None:
    with _live_started_lock:
        _live_started[run_id] = (time.monotonic(), index_at_start)


def get_live_start(run_id: int):
    with _live_started_lock:
        return _live_started.get(run_id)


def clear_live_start(run_id: int) -> None:
    with _live_started_lock:
        _live_started.pop(run_id, None)


# --- Docker-loss wait (mid-run recovery) -----------------------------------
# Set while a run is waiting for the Docker daemon to restart; poll() reads
# it so the UI explains the pause instead of looking hung.
_docker_wait: Dict[int, dict] = {}
_docker_wait_lock = threading.Lock()


def set_docker_wait(run_id: int, retry: int, max_retries: int, next_in_s: float) -> None:
    with _docker_wait_lock:
        _docker_wait[run_id] = {
            "retry": int(retry),
            "max_retries": int(max_retries),
            "next_in_s": int(next_in_s),
            "message": (f"Waiting for Docker to restart "
                        f"(retry {int(retry)}/{int(max_retries)}, "
                        f"next check in {int(next_in_s)}s)"),
        }


def get_docker_wait(run_id: int) -> dict | None:
    with _docker_wait_lock:
        entry = _docker_wait.get(run_id)
        return dict(entry) if entry is not None else None


def clear_docker_wait(run_id: int) -> None:
    with _docker_wait_lock:
        _docker_wait.pop(run_id, None)


# Rolling display stats; display-only, DB stays the source of truth.
_live_stats: Dict[int, Dict[str, Any]] = {}
_live_stats_lock = threading.Lock()


def _blank_live_stats() -> Dict[str, Any]:
    return {
        "total": 0, "correct": 0,
        "tps_sum": 0.0, "tps_n": 0,
        "ttft_sum": 0.0, "ttft_n": 0,
        "prompt_tps_sum": 0.0, "prompt_tps_n": 0,
        "think_tk": 0, "resp_tk": 0, "total_tk": 0,
        "tk_list": [],
        # Anti-loop tally, folded in as samples land so /api/poll never has
        # to re-scan Result rows every tick. "aborted_tokens" is the generated
        # token count of aborted samples; tokens saved is derived against the
        # run's token budget at read time (see ops/stats._anti_loop_for_poll).
        "rejected": 0, "aborted_tokens": 0,
        # Reasoning-budget signal: samples with no final answer (cut off
        # mid-thinking). Drives the mid-run warning / optional auto-pause.
        "no_answer": 0,
    }


def _anti_loop_triggered(result_data: Dict[str, Any]) -> bool:
    """True when this sample's result came from an anti-loop abort."""
    sd = result_data.get("scoring_details")
    if isinstance(sd, dict) and sd.get("repetition"):
        return True
    meta = result_data.get("_sample_meta")
    if isinstance(meta, dict):
        anti = meta.get("anti_loop")
        if isinstance(anti, dict) and anti.get("triggered"):
            return True
    return str(result_data.get("error_message") or "").startswith("Repetition detected")


def is_no_answer_result(result_data: Dict[str, Any]) -> bool:
    """True when the sample produced no final answer (budget spent thinking)."""
    sd = result_data.get("scoring_details")
    if isinstance(sd, dict) and sd.get("no_answer"):
        return True
    return "cut off mid-thinking" in str(result_data.get("error_message") or "")


def update_live_stats(run_id: int, result_data: Dict[str, Any]) -> None:
    """Fold one sample's result into the in-memory rolling stats."""
    sd = result_data.get("scoring_details") or {}
    # R1 (stats_common): skipped (no Docker) is not a graded sample and the
    # composite rollup pseudo-rows are not samples either. Neither may enter
    # the live counters (a skipped row must not even create a live slot).
    if classify_row(result_data.get("task_id"),
                    skipped=is_skipped_details(sd)) != GRADED:
        return
    tps = float(result_data.get("tps", 0.0) or 0.0)
    ttft = float(result_data.get("ttft", 0.0) or 0.0)
    prompt_tokens = int(result_data.get("prompt_tokens", 0) or 0)
    think = int(result_data.get("thinking_tokens", 0) or 0)
    resp = int(result_data.get("response_tokens", 0) or 0)
    aborted = _anti_loop_triggered(result_data)
    with _live_stats_lock:
        s = _live_stats.get(run_id)
        if s is None:
            s = _blank_live_stats()
            _live_stats[run_id] = s
        s["total"] += 1
        if result_data.get("correct"):
            s["correct"] += 1
        if tps > 0:
            s["tps_sum"] += tps
            s["tps_n"] += 1
        if ttft > 0:
            s["ttft_sum"] += ttft
            s["ttft_n"] += 1
            if prompt_tokens > 0:
                s["prompt_tps_sum"] += prompt_tokens / ttft
                s["prompt_tps_n"] += 1
        if is_no_answer_result(result_data):
            s["no_answer"] = int(s.get("no_answer", 0)) + 1
        s["think_tk"] += think
        s["resp_tk"] += resp
        s["total_tk"] += think + resp
        if aborted:
            s["rejected"] = int(s.get("rejected", 0)) + 1
            s["aborted_tokens"] = int(s.get("aborted_tokens", 0)) + think + resp
        # Sorted insert keeps the median O(1) on every poll instead of
        # re-sorting the whole list each time (bisect.insort is O(n) memmove
        # but no comparison sort; n is the run's sample count).
        bisect.insort(s["tk_list"], think + resp)


def seed_live_anti_loop(run_id: int, rejected: int, tokens_saved: int, max_tokens: int) -> bool:
    """Seed the live anti-loop tally once from the SQL aggregate.

    Resume/legacy snapshots are seeded from committed Result rows and do not
    carry the tally. Deriving ``aborted_tokens = rejected*max_tokens -
    tokens_saved`` makes the next derived tokens-saved equal to the aggregate
    just computed, then new aborts accumulate on top. No-op when the tally is
    already tracked (never double-seed).
    """
    with _live_stats_lock:
        s = _live_stats.get(run_id)
        if s is None or "rejected" in s:
            return False
        s["rejected"] = int(rejected)
        s["aborted_tokens"] = max(0, int(rejected) * int(max_tokens) - int(tokens_saved))
        return True


def set_live_stats(run_id: int, snapshot: Dict[str, Any]) -> None:
    """Replace the rolling snapshot (used by resume seeding from committed rows)."""
    snapshot = dict(snapshot)
    if snapshot.get("tk_list"):
        # Keep the sorted invariant record_live_result maintains.
        snapshot["tk_list"] = sorted(snapshot["tk_list"])
    with _live_stats_lock:
        _live_stats[run_id] = snapshot


def get_live_stats(run_id: int) -> Dict[str, Any] | None:
    with _live_stats_lock:
        s = _live_stats.get(run_id)
        return dict(s) if s is not None else None


def clear_live_stats(run_id: int) -> None:
    with _live_stats_lock:
        _live_stats.pop(run_id, None)


def clear_all_live_stats() -> None:
    with _live_stats_lock:
        _live_stats.clear()


def live_stats_to_display(s: Dict[str, Any]) -> Dict[str, Any]:
    """Shape a live-stats snapshot like the stats dicts poll() renders.

    Applies the canonical aggregation rules (backend/ops/stats_common.py) so the
    live view rounds exactly like the final SQL/row aggregates.
    """
    total = int(s["total"])
    correct = int(s["correct"])
    return {
        "avg_tps": average_from_sums(s["tps_sum"], s["tps_n"]),
        "avg_ttft": average_from_sums(s["ttft_sum"], s["ttft_n"]),
        "avg_prompt_tps": average_from_sums(s["prompt_tps_sum"], s["prompt_tps_n"]),
        "accuracy": accuracy_pct(correct, total),
        "correct": correct,
        "total": total,
        "no_answer": int(s.get("no_answer", 0)),
        "total_tk": int(s["total_tk"]),
        "think_tk": int(s["think_tk"]),
        "resp_tk": int(s["resp_tk"]),
        "avg_tokens": average_tokens(int(s["total_tk"]), total),
        # tk_list is kept sorted by update_live_stats/set_live_stats → O(1) median.
        "median_tokens": median_tokens_sorted(s.get("tk_list") or []),
        # Skipped rows never enter the live fold, so the live view cannot
        # report them (see INTENTIONAL_DIVERGENCES in stats_common).
        "skipped": 0,
        # Shape placeholders matching _compute_batch_stats_sql() so mixed-shape
        # consumers can't KeyError (raw values are not retained in rolling form).
        "tps_vals": [], "ttft_vals": [], "prompt_tps_vals": [],
    }

def _queue_skip_model_requested() -> bool:
    with _model_queue_lock:
        return _model_queue_state.get("skip_model", False)

def _clear_skip_model_flag() -> None:
    with _model_queue_lock:
        _model_queue_state["skip_model"] = False

def _queue_halted() -> bool:
    with _model_queue_lock:
        return _model_queue_state.get("status") == "halted"

# A model queue is "live" from the moment it is started until its worker
# thread finishes its final cleanup (state resets to "idle").  "halted" and
# "failed" are transient in-flight states, NOT idle: the worker may still be
# finishing a sample or unloading a model.  Treating them as idle lets a second
# queue or a resumed run race the GPU during that window.
_MODEL_QUEUE_LIVE_STATUSES = frozenset(
    {"running", "pending", "loading", "paused", "halted", "failed"})


def model_queue_is_live() -> bool:
    """True while a model-queue worker owns the GPU (including halt cleanup)."""
    with _model_queue_lock:
        return _model_queue_state.get("status") in _MODEL_QUEUE_LIVE_STATUSES


def active_model_queue_id() -> str | None:
    """Return the live queue id, or None when no queue worker is active."""
    with _model_queue_lock:
        if _model_queue_state.get("status") in _MODEL_QUEUE_LIVE_STATUSES:
            return _model_queue_state.get("queue_id")
    return None


# --- Dataset install jobs (BM-AUD-020b) -------------------------------------
# In-memory only, matching the single-process architecture: one install job
# at a time (the installer serializes), each with its own cancel event.
_install_jobs: Dict[str, Dict[str, Any]] = {}
_install_jobs_lock = threading.Lock()
_install_cancel_events: Dict[str, threading.Event] = {}

INSTALL_JOB_ACTIVE_STATUSES = frozenset({"queued", "running"})


def install_job_put(job: Dict[str, Any]) -> None:
    with _install_jobs_lock:
        _install_jobs[job["job_id"]] = dict(job)


def install_job_try_claim(job: Dict[str, Any]) -> bool:
    """Store ``job`` only when no install is currently active (one at a time)."""
    with _install_jobs_lock:
        if any(j.get("status") in INSTALL_JOB_ACTIVE_STATUSES
               for j in _install_jobs.values()):
            return False
        _install_jobs[job["job_id"]] = dict(job)
        return True


def install_job_get(job_id: str) -> Dict[str, Any] | None:
    with _install_jobs_lock:
        job = _install_jobs.get(job_id)
        return dict(job) if job is not None else None


def install_jobs_snapshot(limit: int = 10) -> list[Dict[str, Any]]:
    """Newest-first copies of recent install jobs."""
    with _install_jobs_lock:
        jobs = [dict(j) for j in _install_jobs.values()]
    jobs.sort(key=lambda j: j.get("created_at", 0), reverse=True)
    return jobs[:limit]


def install_job_update(job_id: str, **fields: Any) -> Dict[str, Any] | None:
    with _install_jobs_lock:
        job = _install_jobs.get(job_id)
        if job is None:
            return None
        job.update(fields)
        return dict(job)


def active_install_job() -> Dict[str, Any] | None:
    """The currently queued/running install job, if any."""
    with _install_jobs_lock:
        for job in _install_jobs.values():
            if job.get("status") in INSTALL_JOB_ACTIVE_STATUSES:
                return dict(job)
    return None


def active_install_benchmarks() -> set[str]:
    """Benchmark names with an install in flight (readiness gate)."""
    job = active_install_job()
    return set(job.get("benchmarks") or []) if job else set()


def install_cancel_event(job_id: str, create: bool = False) -> threading.Event | None:
    with _install_jobs_lock:
        if create:
            return _install_cancel_events.setdefault(job_id, threading.Event())
        return _install_cancel_events.get(job_id)


def clear_install_jobs() -> None:
    """Test/reset helper: drop all job state and cancel events."""
    with _install_jobs_lock:
        _install_jobs.clear()
        _install_cancel_events.clear()
