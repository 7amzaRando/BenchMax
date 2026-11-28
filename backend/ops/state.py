"""Shared mutable state for operations — single source of truth.

Extracted from backend/operations.py:27-63 to break the 2307L god-file.
All queue/batch/telemetry globals live here; other ops modules import from here
to avoid circular `from backend.operations import X` cycles.
"""
import threading

MAX_HISTORY_LEN = 300
telemetry_history: list[dict] = []
_active_batch_id: str | None = None
_batch_start_time: float | None = None

def _docker_daemon_running() -> bool:
    """Check if Docker daemon is available and running."""
    try:
        from backend.sandbox.docker_executor import is_docker_available
        return is_docker_available()
    except Exception:
        return False

_halt_events: dict[int, threading.Event] = {}
# Unlike halt, a pause inside a model queue must keep the benchmark thread
# alive (and the model loaded) so resume continues on the same model. The
# standard pause path exits the thread and uses a fresh thread on resume,
# which would score against whatever model is loaded at that moment.
_pause_events: dict[int, threading.Event] = {}
_pause_events_lock = threading.Lock()
_EMA_ALPHA = 0.15
_LB_SUPABASE_KEY = ""
_LB_API_URL = "https://bcbrrsghpynsvsxdsrjn.supabase.co/rest/v1/leaderboard"
_batch_lock = threading.Lock()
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
