"""Per-run hardware telemetry sampler.

Records a CPU/RAM/GPU/VRAM snapshot every ``BENCHMAX_TELEMETRY_INTERVAL``
seconds into the ``run_telemetry`` table while a benchmark run is active.

- One daemon thread per active run (max ``MAX_CONCURRENT_RUNS`` concurrent).
- Buffers samples and flushes to SQLite every ``FLUSH_EVERY`` rows (~30 s),
  so the sampler adds one commit per half minute at most.
- Self-stops after ``BENCHMAX_TELEMETRY_MAX_SECONDS`` (default 6 h) so a
  stuck run cannot fill the disk (~1.2 MB per 8 h run otherwise).
- Never raises into the caller: sampling is best-effort observability and
  must never break benchmark execution. A DB write failure (WAL contention
  under heavy commits is expected) is retried once after a short pause; if
  that also fails the rows are retained for the next flush, with a hard cap
  so a permanently broken DB cannot grow the buffer without limit.

Ownership: the run thread owns start/stop (see
``backend/ops/lifecycle.py::_start_benchmark_thread``); ``stop_run_sampler``
is idempotent and also safe to call from ``halt_run()`` or shutdown.
"""

import logging
import os
import threading
import time

from backend.config import RUN_TELEMETRY_ENABLED

logger = logging.getLogger(__name__)

def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    """Read a positive numeric env var without breaking import on bad input.

    A typo (or a GUI-set junk value) used to raise ValueError at import time
    and take down the whole app. Now it warns and falls back to the documented
    default; ``start_run_sampler`` additionally checks SAMPLER_INTERVAL > 0.
    """
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning("Invalid %s=%r — using default %s", name, raw, default)
        return default
    if value < minimum or value != value or value in (float("inf"), float("-inf")):
        logger.warning("Out-of-range %s=%r — using default %s", name, raw, default)
        return default
    return value


SAMPLER_INTERVAL = _env_float("BENCHMAX_TELEMETRY_INTERVAL", 5.0, minimum=0.0)
MAX_RUN_SECONDS = _env_float("BENCHMAX_TELEMETRY_MAX_SECONDS", 21600.0, minimum=0.0)  # 6 h
FLUSH_EVERY = 6  # one DB write per ~30 s at the default interval
# A failed flush keeps at most this many batches worth of rows for the next
# one — bounded so a permanently failing DB cannot grow the buffer forever.
MAX_RETAINED_BATCHES = 5


def _pct(v) -> float:
    """Persist only physically possible utilization percentages.

    AMD's PDH engine counter has been observed reporting values far above 100
    (and even ~1e15 once), so never let a bad probe reading reach the DB.
    """
    try:
        return min(max(float(v or 0.0), 0.0), 100.0)
    except (TypeError, ValueError):
        return 0.0


_samplers: dict[int, threading.Event] = {}
_sampler_threads: dict[int, threading.Thread] = {}
_lock = threading.Lock()


def start_run_sampler(run_id: int) -> bool:
    """Start a telemetry sampler for ``run_id`` (idempotent).

    Returns True when a sampler was started, False when one already exists
    (or the feature is disabled). A second start for the same run id does
    NOT create a second thread — resume after pause just calls start again.
    """
    if not RUN_TELEMETRY_ENABLED:
        logger.debug("Run telemetry disabled (RUN_TELEMETRY_ENABLED) — not starting sampler for run %s", run_id)
        return False
    if not isinstance(SAMPLER_INTERVAL, (int, float)) or SAMPLER_INTERVAL <= 0:
        logger.debug("Run telemetry disabled (BENCHMAX_TELEMETRY_INTERVAL=%s) — not starting sampler for run %s", SAMPLER_INTERVAL, run_id)
        return False
    with _lock:
        # A stale entry whose thread has exited (or never started) must not
        # block a fresh start — otherwise resume after a timed-out stop
        # silently gets no telemetry.
        existing_thread = _sampler_threads.get(run_id)
        if run_id in _samplers and (existing_thread is None or existing_thread.is_alive()):
            return False
        _samplers.pop(run_id, None)
        _sampler_threads.pop(run_id, None)
        stop_ev = threading.Event()
        _samplers[run_id] = stop_ev
    try:
        thread = threading.Thread(
            target=_run_sampler,
            args=(run_id, stop_ev),
            name=f"run-telemetry-{run_id}",
            daemon=True,
        )
        thread.start()
    except Exception:
        with _lock:
            _samplers.pop(run_id, None)
            _sampler_threads.pop(run_id, None)
        logger.debug("Failed to start telemetry sampler thread for run %s", run_id, exc_info=True)
        return False
    with _lock:
        _sampler_threads[run_id] = thread
    return True


def stop_run_sampler(run_id: int, wait_seconds: float = 2.0) -> None:
    """Signal the sampler for ``run_id`` to stop and flush its remaining rows.

    Idempotent — a no-op when the run has no sampler. Blocks at most
    ``wait_seconds`` for the thread to exit so rows are not lost when a run
    halts or the process shuts down; the sampler also flushes on its own
    exit path if it outlives the wait.
    """
    with _lock:
        stop_ev = _samplers.get(run_id)
    if stop_ev is None:
        return
    stop_ev.set()
    deadline = time.monotonic() + max(0.0, wait_seconds)
    while time.monotonic() < deadline:
        if is_sampling(run_id) is False:
            return
        time.sleep(0.05)
    # Timed out waiting for the thread to exit — unregister so a later
    # start (resume) is not blocked; the thread's own finally will no-op.
    with _lock:
        _samplers.pop(run_id, None)
        _sampler_threads.pop(run_id, None)

def is_sampling(run_id: int) -> bool:
    """True while a sampler thread for ``run_id`` is registered."""
    with _lock:
        return run_id in _samplers


def active_sampler_ids() -> list[int]:
    """Run ids currently having a registered sampler (for diagnostics/tests)."""
    with _lock:
        return sorted(_samplers)


def _run_sampler(run_id: int, stop_ev: threading.Event) -> None:
    from backend.database import RunTelemetry, get_db
    from backend.telemetry.monitor import get_system_metrics

    # A retried pass reopens the same run id with a new sampler thread: seed
    # the offset from the existing series so the second pass continues it
    # instead of interleaving 0..M with the first pass's 0..N.
    offset_base = 0.0
    try:
        from sqlalchemy import func as _sa_func
        with get_db() as db:
            last = db.query(_sa_func.max(RunTelemetry.t_offset)).filter(
                RunTelemetry.run_id == run_id).scalar()
        offset_base = float(last or 0.0)
    except Exception:
        logger.debug("Run telemetry offset seed failed for run %s", run_id, exc_info=True)
    t0 = time.monotonic()
    # Store plain row dicts, not ORM objects: a failed commit detaches the
    # instances from their session, so rebuilding them on retry avoids any
    # stale identity state leaking into the next attempt.
    buffer: list[dict] = []
    retained: list[dict] = []

    def flush() -> None:
        nonlocal retained
        if not buffer and not retained:
            return
        batch = retained + buffer
        buffer.clear()
        retained = []
        try:
            with get_db() as db:
                db.add_all([RunTelemetry(**row) for row in batch])
                db.commit()
            return
        except Exception:
            # Expected under WAL contention with the benchmark's commits.
            logger.debug("Run telemetry flush failed for run %s (%d rows) — retrying", run_id, len(batch), exc_info=True)
        # One short, stop-aware backoff: a commit window is usually all the
        # writer needs. Never block the sampler for a long time.
        stop_ev.wait(0.05)
        try:
            with get_db() as db:
                db.add_all([RunTelemetry(**row) for row in batch])
                db.commit()
            return
        except Exception:
            logger.debug("Run telemetry flush retry failed for run %s (%d rows) — retaining",
                         run_id, len(batch), exc_info=True)
        # Reserve room for one fresh batch so the next attempt stays within
        # MAX_RETAINED_BATCHES worth of rows in total.
        cap = FLUSH_EVERY * max(0, MAX_RETAINED_BATCHES - 1)
        retained = batch[-cap:] if cap > 0 else []

    while not stop_ev.is_set():
        if (time.monotonic() - t0) >= MAX_RUN_SECONDS:
            logger.info("Run telemetry sampler for run %s hit the %.0fs cap — stopping.", run_id, MAX_RUN_SECONDS)
            break
        try:
            m = get_system_metrics()
            buffer.append({
                "run_id": run_id,
                "t_offset": round(offset_base + (time.monotonic() - t0), 2),
                "cpu_percent": float(m.get("cpu_percent", 0.0) or 0.0),
                "ram_used_mb": round(float(m.get("ram_used_gb", 0.0) or 0.0) * 1024, 1),
                "ram_percent": float(m.get("ram_percent", 0.0) or 0.0),
                "gpu_load": _pct(m.get("gpu_load")),
                "gpu_temp_c": m.get("gpu_temp_c"),
                "vram_used_mb": float(m.get("vram_used_mb", 0.0) or 0.0),
                "vram_percent": float(m.get("vram_percent", 0.0) or 0.0),
            })
            if len(buffer) >= FLUSH_EVERY:
                flush()
        except Exception:
            logger.debug("Run telemetry sample failed for run %s", run_id, exc_info=True)
        stop_ev.wait(SAMPLER_INTERVAL)

    try:
        flush()
    except Exception:
        logger.debug("Final flush failed for run %s", run_id, exc_info=True)
    finally:
        with _lock:
            # Identity check: a stop that timed out may have unregistered us and
            # a resume may have registered a NEW sampler for the same run id.
            # Only the owner may remove the registry entry.
            if _samplers.get(run_id) is stop_ev:
                _samplers.pop(run_id, None)
                _sampler_threads.pop(run_id, None)
