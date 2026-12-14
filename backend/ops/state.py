"""Shared mutable state for operations — single source of truth.

Extracted from backend/operations.py:27-63 to break the 2307L god-file.
All queue/batch/telemetry globals live here; other ops modules import from here
to avoid circular `from backend.operations import X` cycles.
"""
import bisect
import threading
import time
from typing import Any, Dict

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
    }


def update_live_stats(run_id: int, result_data: Dict[str, Any]) -> None:
    """Fold one sample's result into the in-memory rolling stats."""
    sd = result_data.get("scoring_details") or {}
    if isinstance(sd, dict) and sd.get("skipped"):
        return  # skipped (no Docker) is not a graded sample
    tps = float(result_data.get("tps", 0.0) or 0.0)
    ttft = float(result_data.get("ttft", 0.0) or 0.0)
    prompt_tokens = int(result_data.get("prompt_tokens", 0) or 0)
    think = int(result_data.get("thinking_tokens", 0) or 0)
    resp = int(result_data.get("response_tokens", 0) or 0)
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
        s["think_tk"] += think
        s["resp_tk"] += resp
        s["total_tk"] += think + resp
        # Sorted insert keeps the median O(1) on every poll instead of
        # re-sorting the whole list each time (bisect.insort is O(n) memmove
        # but no comparison sort; n is the run's sample count).
        bisect.insort(s["tk_list"], think + resp)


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
    """Shape a live-stats snapshot like the stats dicts poll() renders."""
    total = int(s["total"])
    correct = int(s["correct"])
    avg_tps = round(s["tps_sum"] / s["tps_n"], 1) if s["tps_n"] else 0.0
    avg_ttft = round(s["ttft_sum"] / s["ttft_n"], 1) if s["ttft_n"] else 0.0
    avg_prompt_tps = round(s["prompt_tps_sum"] / s["prompt_tps_n"], 1) if s["prompt_tps_n"] else 0.0
    tk_list = s.get("tk_list") or []
    # tk_list is kept sorted by record_live_result/set_live_stats → median O(1).
    if tk_list:
        n = len(tk_list)
        mid = n // 2
        median = float(tk_list[mid]) if n % 2 else (tk_list[mid - 1] + tk_list[mid]) / 2
    else:
        median = 0.0
    return {
        "avg_tps": avg_tps,
        "avg_ttft": avg_ttft,
        "avg_prompt_tps": avg_prompt_tps,
        # 2 decimals: a score of 67.69 must not display as 67.7.
        "accuracy": round(correct / total * 100, 2) if total else 0.0,
        "correct": correct,
        "total": total,
        "total_tk": int(s["total_tk"]),
        "think_tk": int(s["think_tk"]),
        "resp_tk": int(s["resp_tk"]),
        "avg_tokens": round(s["total_tk"] / total, 1) if total else 0,
        "median_tokens": round(median, 1),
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
