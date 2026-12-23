"""Backfill HumanEval+ scores for historical HumanEval runs.

Runs recorded before paired execution have no HumanEval+ companion. Their
stored completions are enough to produce one without calling the model: this
worker creates the companion Run once, replays each stored generation through
the official EvalPlus grader, and lets the normal runner bookkeeping finalize
it. No model is loaded or prompted.

The job is idempotent and resumable: a companion is recognised by its
``_he_backfill_of``/``_he_pair_primary_id`` markers, an interrupted companion
continues from its ``current_index`` (its generations are rebuilt from the
source run), and a completed one is never touched again. It is started once
per process from the app lifespan (``BENCHMAX_PAIR_BACKFILL=false`` disables
it) and only when Docker can actually grade, so a Docker-less startup does
not "complete" a plus run full of skipped samples.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from typing import Optional

from backend.database import Result, Run, get_db

logger = logging.getLogger(__name__)

BACKFILL_ENV = "BENCHMAX_PAIR_BACKFILL"
_MODEL_META_KEYS = ("model_instance_id", "model_quantization",
                    "kv_cache_k_quant", "kv_cache_v_quant",
                    "context_length_actual", "context_length_loaded")

_thread: Optional[threading.Thread] = None
_thread_lock = threading.Lock()


def backfill_enabled() -> bool:
    """Kill switch read at call time so tests/servers can opt out."""
    return os.environ.get(BACKFILL_ENV, "true").strip().lower() not in (
        "0", "false", "no", "off")


def start_pair_backfill() -> Optional[threading.Thread]:
    """Start the background worker once per process; returns the thread."""
    global _thread
    with _thread_lock:
        if _thread is not None and _thread.is_alive():
            return _thread
        if not backfill_enabled():
            logger.debug("HumanEval+ backfill disabled via %s", BACKFILL_ENV)
            return None
        _thread = threading.Thread(target=_worker, name="humaneval-plus-backfill",
                                   daemon=True)
        _thread.start()
        return _thread


# Sentinel key in ops.state._active_threads while the backfill worker runs.
# It makes the "nothing is running" gate block user runs, exactly like a real
# benchmark thread: TPS/TTFT numbers must not be measured while a full
# HumanEval+ pass competes for CPU/Docker.
_BACKFILL_THREAD_ID = -1


def _worker() -> None:
    from backend.ops import state as _state

    current = threading.current_thread()
    with _state._active_threads_lock:
        _state._active_threads[_BACKFILL_THREAD_ID] = current
    try:
        jobs = find_backfill_jobs()
        if not jobs:
            return
        from backend.sandbox.docker_executor import is_sandbox_usable
        if not is_sandbox_usable():
            logger.warning(
                "HumanEval+ backfill: Docker sandbox not usable now — %d run(s) "
                "will be scored on a later start.", len(jobs))
            return
        logger.info("HumanEval+ backfill: scoring %d historical HumanEval run(s).",
                    len(jobs))
        done = 0
        for source_id, companion_id in jobs:
            with _state._active_threads_lock:
                busy = any(rid != _BACKFILL_THREAD_ID for rid in _state._active_threads)
            if busy:
                # A restored queue entry may have started first; stop rather
                # than distort its measurements. Next start resumes the rest.
                logger.info(
                    "HumanEval+ backfill: a benchmark run is active — stopping; "
                    "%d/%d run(s) scored, the rest resumes on a later start.",
                    done, len(jobs))
                return
            if _backfill_one(source_id, companion_id):
                done += 1
        logger.info("HumanEval+ backfill finished: %d/%d run(s) scored.", done,
                    len(jobs))
    except Exception:  # never let a maintenance job break the app
        logger.error("HumanEval+ backfill worker failed.", exc_info=True)
    finally:
        with _state._active_threads_lock:
            if _state._active_threads.get(_BACKFILL_THREAD_ID) is current:
                _state._active_threads.pop(_BACKFILL_THREAD_ID, None)


def find_backfill_jobs(db=None) -> list[tuple[int, Optional[int]]]:
    """Return ``(source_run_id, companion_run_id|None)`` pairs still to score.

    A source is a completed HumanEval run that is not itself a companion. A
    companion left unfinished by a previous backfill pass is returned so the
    worker resumes that row instead of creating a duplicate; a deliberately
    halted one stays halted, and companions from live paired runs are never
    retried here (users retry those from History).
    """
    if db is not None:
        return _find_jobs(db)
    with get_db() as session:
        return _find_jobs(session)


def _find_jobs(db) -> list[tuple[int, Optional[int]]]:
    sources = db.query(Run).filter(Run.benchmark_name == "HumanEval",
                                   Run.status == "COMPLETED").order_by(Run.id).all()
    companions: dict[int, list[Run]] = {}
    for run in db.query(Run).filter(Run.benchmark_name == "HumanEval+").all():
        params = run.get_parameters() or {}
        for key in ("_he_pair_primary_id", "_he_backfill_of"):
            source_id = params.get(key)
            if source_id:
                companions.setdefault(int(source_id), []).append(run)
    jobs: list[tuple[int, Optional[int]]] = []
    for source in sources:
        params = source.get_parameters() or {}
        if params.get("_he_pair_role") == "secondary" or params.get("_he_backfill_of"):
            continue
        existing = companions.get(source.id, [])
        if any(c.status == "COMPLETED" for c in existing):
            continue
        ours = [c for c in existing
                if (c.get_parameters() or {}).get("_he_backfill_of") == source.id]
        if ours:
            if ours[0].status != "HALTED":
                jobs.append((source.id, ours[0].id))
        elif not existing:
            jobs.append((source.id, None))
    return jobs


def _companion_params(source: Run, token: str) -> dict:
    params = dict(source.get_parameters() or {})
    for key in ("_halt_event", "_pause_event", "_run_meta", "model_queue"):
        params.pop(key, None)
    params["_he_pair_token"] = token
    params["_he_pair_role"] = "secondary"
    params["_he_pair_primary_id"] = source.id
    params["_he_backfill_of"] = source.id
    return params


def _source_rows(db, source_id: int) -> dict[str, Result]:
    rows = db.query(Result).filter(Result.run_id == source_id).all()
    return {r.task_id: r for r in rows if r.task_id}


def _preload_generations(db, source_id: int, companion: Run) -> int:
    """Seed the shared cache with the source run's stored completions.

    Keyed exactly like the live pair (task id + the entry point the companion
    will look up + generation config). Tasks whose question genuinely differs
    between the two dataset variants (the hand-written quick-test minis) are
    left out, so they fail with a clear message instead of being graded
    against the wrong question.
    """
    from backend.benchmarks import humaneval_shared
    from backend.benchmarks.humaneval import HumanEvalBenchmark
    from backend.benchmarks.humaneval_plus import HumanEvalPlusBenchmark

    params = companion.get_parameters() or {}
    token = humaneval_shared.pair_token(params)
    if not token:
        return 0
    digest = humaneval_shared.config_digest(params)
    quick = bool(params.get("quick_test"))
    plus_samples = {s.get("task_id"): s
                    for s in HumanEvalPlusBenchmark(db, None, quick_test=quick).load_dataset()}
    classic_points = {s.get("task_id"): s.get("entry_point")
                      for s in HumanEvalBenchmark(db, None, quick_test=quick).load_dataset()}
    rows = _source_rows(db, source_id)
    stored = 0
    for task_id, row in rows.items():
        sample = plus_samples.get(task_id)
        if sample is None:
            continue
        if classic_points.get(task_id) != sample.get("entry_point"):
            continue  # a different question in this dataset variant
        details = _details(row)
        repetition = details.get("repetition")
        generation = {
            "raw_response": row.raw_response or "",
            "elapsed_time": row.elapsed_time or 0.0,
            "tps": row.tps or 0.0,
            "ttft": row.ttft or 0.0,
            "thinking_tokens": row.thinking_tokens or 0,
            "response_tokens": row.response_tokens or 0,
            "prompt_tokens": row.prompt_tokens or 0,
        }
        humaneval_shared.store(
            token,
            humaneval_shared.entry_key(task_id, sample.get("entry_point", ""), digest),
            {
                "generation": generation,
                "repetition": bool(repetition),
                # _store_repetition persists {triggered_by, phase, consecutive};
                # the detector trigger shape is {strategy, phase, consecutive}.
                "rep_trigger": {
                    "strategy": (repetition or {}).get("triggered_by"),
                    "phase": (repetition or {}).get("phase"),
                    "consecutive": (repetition or {}).get("consecutive"),
                } if repetition else None,
            },
        )
        stored += 1
    return stored


def _details(row: Result) -> dict:
    try:
        parsed = json.loads(row.scoring_details or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


class _ReplayOnlyClient:
    """Client stub for backfill runs: replay cache or fail, never prompt."""

    _repetition_detected = False
    _rep_trigger = None
    _rep_disabled = False

    async def generate_completion(self, *args, **kwargs):
        raise RuntimeError(
            "Backfill: no stored generation for this task in the source run")


def _backfill_one(source_id: int, companion_id: Optional[int]) -> bool:
    """Score one historical run; returns True when its companion completed."""
    from backend.benchmarks.humaneval_plus import HumanEvalPlusBenchmark
    from backend.ops.bench import _run_async
    from backend.ops.lifecycle import _finalize_run_observability
    from backend.observability import utcnow

    with get_db() as db:
        source = db.query(Run).filter(Run.id == source_id).first()
        if source is None or source.status != "COMPLETED":
            return False
        if not _source_rows(db, source_id):
            logger.info("HumanEval+ backfill: run %s has no stored results — skipped.",
                        source_id)
            return False
        companion = (db.query(Run).filter(Run.id == companion_id).first()
                     if companion_id is not None else None)
        if companion is not None and companion.status == "COMPLETED":
            return True
        if companion is None:
            token = str(uuid.uuid4())
            companion = Run(
                model_name=source.model_name,
                benchmark_name="HumanEval+",
                status="PENDING",
                batch_id=token,
                parameters=json.dumps(_companion_params(source, token)),
            )
            db.add(companion)
            db.commit()
            db.refresh(companion)
            meta = {k: v for k, v in (source.get_meta() or {}).items()
                    if k in _MODEL_META_KEYS}
            if meta:
                companion.set_meta(meta)

        params = companion.get_parameters() or {}
        if not params.get("_he_pair_token"):
            params["_he_pair_token"] = str(uuid.uuid4())
            companion.set_parameters(params)
        companion.status = "PENDING"
        companion.detection_off = bool(source.detection_off)
        companion.queued_at = companion.queued_at or utcnow()
        companion.started_at = utcnow()
        companion.ended_at = None
        companion.termination_reason = None
        companion.error_class = None
        companion.failed_at_index = None
        db.commit()

        companion_id = companion.id
        stored = _preload_generations(db, source_id, companion)
        logger.info("HumanEval+ backfill: run %s -> run %s (%d stored generation(s)).",
                    source_id, companion_id, stored)

        bench = HumanEvalPlusBenchmark(db, _ReplayOnlyClient(),
                                       quick_test=bool(params.get("quick_test")))
        _run_async(bench.run_evaluation(companion_id, dict(params)))

    _finalize_run_observability(companion_id)
    with get_db() as db:
        final = db.query(Run).filter(Run.id == companion_id).first()
        return bool(final is not None and final.status == "COMPLETED")
