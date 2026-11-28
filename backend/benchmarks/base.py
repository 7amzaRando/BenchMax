import html
import json
import difflib
import logging
import statistics
import sys
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Dict, Any, List, Tuple
from sqlalchemy.orm import Session
from backend.database import Run, Result
from backend.lm_studio.client import LMStudioClient
from backend.ops.observability import (SCORER_REV, classify_error,
                                       answer_shape, itl_stats,
                                       sanitize_messages)

logger = logging.getLogger(__name__)


def _retry_lineage(params: Dict[str, Any] | None, task_id: str) -> tuple[int, str | None]:
    """Attempt index + JSON retry-id set for a sample being re-scored."""
    params = params or {}
    retry_ids = params.get("retry_task_ids")
    if retry_ids and task_id in retry_ids:
        return int(params.get("retry_count") or 1), json.dumps(retry_ids)
    return 0, None


def _hash_args(value: Any) -> str | None:
    """Stable digest of tool-call arguments (dict or raw string)."""
    if value is None:
        return None
    try:
        text = json.dumps(value, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = str(value)
    import hashlib
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def _replace_retry_stale_rows(db, run_id: int, task_ids) -> None:
    """Delete stale Result rows for task_ids being re-scored in a
    retry-in-place pass — inside the same transaction as the new
    insert/flush, never before it.

    Merge-safe retry: the pass no longer discards old results at pass
    start. Each stale row is replaced only when its re-score is flushed,
    so a machine crash / halt / FAILED exit mid-pass leaves the
    not-yet-retried old rows intact (and the retried-but-flushed ones
    already superseded). Callers must only pass task_ids being replaced
    in THIS write — never a pre-decided batch. Does NOT commit.
    """
    tids = [t for t in {t for t in task_ids if t}]
    if not tids:
        return
    db.query(Result).filter(
        Result.run_id == run_id,
        Result.task_id.in_(tids),
    ).delete(synchronize_session=False)


def _restore_retry_pass(run, index_mode: str = "leave") -> None:
    """Undo the one-shot retry-in-place markers on the run row.

    A retry pass re-opens the SAME run for only its failed task_ids. At
    finalization (or open-time failure) the one-shot params keys are removed
    and ``total_samples`` restored to the pre-retry value, so a later plain
    resume re-runs the full dataset. Cumulative ``retry_count`` /
    ``last_retry_at`` are kept. Does NOT commit — caller owns the transaction.

    ``index_mode``: ``"complete"`` (pass finished — restore current_index to
    the original total, matching the fresh-run invariant rows == index),
    ``"original"`` (open-time failure — restore the pre-retry position
    verbatim), ``"leave"`` (FAILED/HALTED mid-pass — keep the pass position).
    """
    params = run.get_parameters() or {}
    orig_total = params.pop("original_total_samples", None)
    orig_index = params.pop("original_current_index", None)
    params.pop("retry_task_ids", None)
    params.pop("retry_in_place", None)
    params.pop("retry_failure_types", None)
    run.set_parameters(params)
    if orig_total is not None:
        run.total_samples = int(orig_total)
    if index_mode == "complete":
        if orig_total is not None:
            run.current_index = int(orig_total)
    elif index_mode == "original" and orig_index is not None:
        run.current_index = int(orig_index)

# In-memory per-sample progress (run_id -> completed samples). The DB-backed
# run.current_index only commits on batch flush (every 5, or 25 for huge
# suites), so poll() reads this for live per-sample freshness with zero
# extra DB writes. Cleared when the run ends (see run_evaluation finally).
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

# In-memory start stamp for the single-run ETA shown in poll()'s run_progress
# (the batch path has its own ETA off _batch_start_time). Records
# (monotonic_start, index_at_start) when the run flips to RUNNING so
# resume runs measure only the work done since the resume, not the whole
# dataset. Cleared in the run_evaluation finally block.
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

# In-memory rolling display stats (run_id -> aggregates). Updated on every
# sample next to set_live_progress() so poll() can show fresh accuracy /
# avg_tps / token totals without waiting for the batched DB flush (every 5,
# or 25 for huge suites) and without paying per-sample fsyncs. Display-only:
# the DB stays the source of truth; this is cleared when the run ends and
# poll falls back to DB stats. Seeded from existing Result rows in _open_run
# so resume keeps absolute totals.
_live_stats: Dict[int, Dict[str, Any]] = {}
_live_stats_lock = threading.Lock()


def _blank_live_stats() -> Dict[str, Any]:
    return {
        "total": 0, "correct": 0,
        "tps_sum": 0.0, "tps_n": 0,
        "ttft_sum": 0.0, "ttft_n": 0,
        "prompt_tps_sum": 0.0, "prompt_tps_n": 0,
        "think_tk": 0, "resp_tk": 0, "total_tk": 0,
        # Per-sample token totals (ints) so live display can show a median
        # like average is shown. Display-only, same as the rest of this dict.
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
        s["tk_list"].append(think + resp)


def get_live_stats(run_id: int) -> Dict[str, Any] | None:
    with _live_stats_lock:
        s = _live_stats.get(run_id)
        return dict(s) if s is not None else None


def clear_live_stats(run_id: int) -> None:
    with _live_stats_lock:
        _live_stats.pop(run_id, None)


def live_stats_to_display(s: Dict[str, Any]) -> Dict[str, Any]:
    """Shape a live-stats snapshot like the stats dicts poll() renders."""
    total = int(s["total"])
    correct = int(s["correct"])
    avg_tps = round(s["tps_sum"] / s["tps_n"], 1) if s["tps_n"] else 0.0
    avg_ttft = round(s["ttft_sum"] / s["ttft_n"], 1) if s["ttft_n"] else 0.0
    avg_prompt_tps = round(s["prompt_tps_sum"] / s["prompt_tps_n"], 1) if s["prompt_tps_n"] else 0.0
    tk_list = s.get("tk_list") or []
    return {
        "avg_tps": avg_tps,
        "avg_ttft": avg_ttft,
        "avg_prompt_tps": avg_prompt_tps,
        "accuracy": round(correct / total * 100, 1) if total else 0.0,
        "correct": correct,
        "total": total,
        "total_tk": int(s["total_tk"]),
        "think_tk": int(s["think_tk"]),
        "resp_tk": int(s["resp_tk"]),
        "avg_tokens": round(s["total_tk"] / total, 1) if total else 0,
        "median_tokens": round(statistics.median(tk_list), 1) if tk_list else 0.0,
        # Shape placeholders matching _compute_batch_stats_sql() (raw tps/ttft
        # values are not retained in rolling form) so mixed-shape consumers can't KeyError.
        "tps_vals": [],
        "ttft_vals": [],
        "prompt_tps_vals": [],
    }

# Batch commit size — flush results to DB every N samples to balance
# live-progress visibility against SQLite write amplification.
# Base value 5 keeps NIAHS (3 samples) and other small suites live; large
# suites (>500 samples like HellaSWAG/MMLU-Pro) use adaptive 25 to cut WAL pressure.
_BATCH_SIZE = 5
_BATCH_SIZE_LARGE = 25
_BATCH_SIZE_LARGE_THRESHOLD = 500
# Abort a run after this many consecutive sample failures (points at a
# systemic problem rather than isolated bad samples).
_MAX_CONSECUTIVE_FAILURES = 10
# DB status refresh cadence: every N samples (cheap for huge suites) ...
_STATUS_CHECK_INTERVAL = 50
# ... or when the last check is older than this (slow long-context samples
# where N iterations could take an hour — pause/halt UI feedback stays fresh).
_STATUS_STALE_SECS = 5.0


def resolve_data_file(caller_file: str, filename: str) -> str | None:
    """Find a data file, searching the standard path + exe fallback paths.

    In PyInstaller bundles, __file__ resolves to a temp directory that only
    contains bundled (mini) datasets. This also searches the exe parent dir,
    grandparent, and cwd for user-installed full datasets.
    """
    base = Path(caller_file).parents[2] / "data"
    p = base / filename
    if p.exists():
        return str(p)
    if getattr(sys, 'frozen', False):
        for candidate in [
            Path(sys.executable).parent / "data",
            Path(sys.executable).parent.parent / "data",
            Path.cwd() / "data",
        ]:
            p = candidate / filename
            if p.exists():
                return str(p)
    return None

class BaseBenchmark(ABC):
    _dataset_cache: Dict[str, Any] = {}
    _dataset_cache_max = 10  # Max cached datasets before LRU eviction
    _dataset_cache_lock = __import__("threading").Lock()

    def __init__(self, db: Session, client: LMStudioClient, quick_test: bool = False):
        self.db = db
        self.client = client
        self.quick_test = quick_test

    @abstractmethod
    def load_dataset(self) -> List[Dict[str, Any]]:
        """Loads and returns the dataset as a list of dict objects."""
        pass

    @abstractmethod
    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        """
        Runs the LLM generation and sandbox code execution for a single sample.
        Returns a dictionary mapping columns of the Result table.
        """
        pass

    def _load_json_cached(self, path: str) -> Any:
        """Load a JSON file with class-level caching (LRU eviction at 10 entries)."""
        key = f"{self.__class__.__name__}:{path}"
        with self._dataset_cache_lock:
            if key in self._dataset_cache:
                return self._dataset_cache[key]
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._dataset_cache[key] = data
            # LRU eviction: remove oldest entries when cache exceeds max
            if len(self._dataset_cache) > self._dataset_cache_max:
                oldest_keys = list(self._dataset_cache.keys())[:len(self._dataset_cache) - self._dataset_cache_max]
                for k in oldest_keys:
                    self._dataset_cache.pop(k, None)
            return data

    def _result(
        self,
        prompt: str,
        gen: dict,
        *,
        extracted_code: str = "",
        correct: bool = False,
        error_message: str | None = None,
        scoring_details: dict | None = None,
        **extra,
    ) -> dict:
        """Build the standard result dict from a generate_completion() output."""
        d = {
            "prompt": prompt,
            "raw_response": gen.get("raw_response", ""),
            "extracted_code": extracted_code,
            "correct": correct,
            "error_message": error_message,
            "elapsed_time": gen.get("elapsed_time", 0.0),
            "tps": gen.get("tps", 0.0),
            "ttft": gen.get("ttft", 0.0),
            "thinking_tokens": gen.get("thinking_tokens", 0),
            "response_tokens": gen.get("response_tokens", 0),
            "prompt_tokens": gen.get("prompt_tokens", 0),
        }
        if scoring_details is not None:
            d["scoring_details"] = scoring_details
        d.update(extra)

        # Expanded per-sample observability. Kept under one reserved key so it
        # surfaces in exports/API via sample_meta without polluting existing
        # scoring_details keys that tests and benchmarks depend on.
        raw = str(gen.get("raw_response") or "")
        answer = str(gen.get("answer_content") or "")
        messages, messages_truncated = sanitize_messages(gen.get("request_messages"))
        tool_summary = []
        for call in gen.get("tool_calls") or []:
            fn = call.get("function") or {} if isinstance(call, dict) else {}
            args = fn.get("arguments")
            tool_summary.append({
                "name": fn.get("name"),
                "arguments_sha256": _hash_args(args),
            })
        d["_sample_meta"] = {
            "stop_reason_raw": gen.get("stop_reason_raw"),
            "usage": gen.get("usage_raw"),
            "response_id": gen.get("response_id"),
            "response_model": gen.get("response_model"),
            "response_created": gen.get("response_created"),
            "itl": itl_stats(gen.get("itl_samples") or []),
            "tokens_by_phase": {
                "thinking": gen.get("thinking_tokens", 0),
                "answer": gen.get("response_tokens", 0),
                "prompt": gen.get("prompt_tokens", 0),
                "reasoning_source": "estimated_split",
            },
            "http_requests": gen.get("http_requests", 1),
            "stream_reconnects": gen.get("stream_reconnects", 0),
            "sse_lines": gen.get("sse_lines", 0),
            "bytes_received": gen.get("bytes_received", 0),
            "raw_sse_sha256": gen.get("raw_sse_sha256"),
            "tool_calls": tool_summary,
            "tool_stream_ms": gen.get("tool_stream_ms", 0.0),
            "answer_shape": answer_shape(answer, raw),
            "request_messages": messages,
            "request_messages_truncated": messages_truncated,
            "anti_loop": {
                "triggered": bool(getattr(self.client, "_repetition_detected", False)),
                "trigger": getattr(self.client, "_rep_trigger", None) or {},
            },
            "scorer_rev": SCORER_REV,
            "error_category": classify_error(error_message),
            "sample_config": {},
        }
        return d

    def _resolve_dataset(
        self,
        full_name: str,
        mini_name: str | None = None,
        fetch_hint: str = "",
    ) -> str:
        """Resolve dataset path with full→mini fallback. Returns the resolved path.
        Raises FileNotFoundError with a helpful message if neither exists."""
        if mini_name is None:
            mini_name = full_name.replace("_full.", "_mini.")
        resolved = resolve_data_file(__file__, full_name if not self.quick_test else mini_name)
        if not resolved:
            resolved = resolve_data_file(__file__, mini_name)
            if resolved:
                logger.warning(f"Full dataset {full_name} not found, falling back to mini")
        if not resolved:
            msg = f"Dataset {full_name} not found."
            if fetch_hint:
                msg += f" {fetch_hint}"
            raise FileNotFoundError(msg)
        return resolved

    async def _generate(
        self,
        prompt: str,
        params: dict,
        model_name: str,
        *,
        stop_tokens: list | None = None,
        images: list | None = None,
    ) -> dict:
        """Call generate_completion with standard param extraction from the run params dict."""
        kwargs = dict(
            prompt=prompt,
            system_prompt=params.get("system_prompt"),
            temperature=params.get("temperature", 0.0),
            max_completion_tokens=params.get("max_completion_tokens"),
            stop_tokens=stop_tokens if stop_tokens is not None else params.get("stop_tokens"),
            model_name=model_name,
            stream_timeout=params.get("stream_timeout"),
            stream_retries=params.get("stream_retries"),
        )
        if images:
            kwargs["images"] = images
        return await self.client.generate_completion(**kwargs)

    async def _generate_chat(
        self,
        messages: List[Dict[str, str]],
        params: dict,
        model_name: str,
        *,
        stop_tokens: list | None = None,
        images: list | None = None,
        tools: List[Dict[str, Any]] | None = None,
    ) -> dict:
        """Call generate_chat_completion with a pre-built messages array.

        This enables true multi-turn conversations by passing the full message
        history directly to the OpenAI-compatible messages API, rather than
        flattening into a single prompt string.

        Args:
            messages: Full message history [{"role": "user", "content": "..."}, ...].
            params: Run parameters dict (temperature, max_completion_tokens, etc.).
            model_name: Model ID to use.
            stop_tokens: Optional stop sequences (overrides params).
            images: Optional list of base64 PNG images (appended to last user message).

        Returns:
            Same dict as generate_completion().
        """
        kwargs = dict(
            messages=messages,
            temperature=params.get("temperature", 0.0),
            max_completion_tokens=params.get("max_completion_tokens"),
            stop_tokens=stop_tokens if stop_tokens is not None else params.get("stop_tokens"),
            model_name=model_name,
            stream_timeout=params.get("stream_timeout"),
            stream_retries=params.get("stream_retries"),
        )
        if images:
            kwargs["images"] = images
        if tools:
            kwargs["tools"] = tools
        return await self.client.generate_chat_completion(**kwargs)

    def cleanup(self) -> None:
        """Override to release resources after benchmark finishes."""
        pass

    def _open_run(self, run_id: int, params: Dict[str, Any]):
        """Load the Run row, mark RUNNING, load the dataset, purge stale resume results.

        Returns (run, dataset, start_index, model_name, run_logger) or None
        when the run row is missing or the dataset is empty (status is set
        to FAILED in the latter case).
        """
        run_logger = logging.LoggerAdapter(logger, {"run_id": run_id})
        run = self.db.query(Run).filter(Run.id == run_id).first()
        if not run:
            run_logger.error("Run ID not found in database.")
            return None

        # A control request may have arrived between queueing and thread start.
        # Never resurrect a PAUSED/HALTED run here: pause has no event fallback,
        # so overwriting the status would lose the user's command entirely.
        if run.status in ("PAUSED", "HALTED", "FAILED", "COMPLETED"):
            run_logger.warning("Run is %s at start — refusing to run.", run.status)
            return None
        if run.status != "RUNNING":
            run.status = "RUNNING"
            self.db.commit()

        dataset = self.load_dataset()

        # Retry-failed runs carry the exact task_ids to re-run; filter the
        # dataset down to them before total_samples is recorded.
        retry_ids = params.get("retry_task_ids")
        retry_in_place = bool(params.get("retry_in_place"))
        if retry_ids:
            wanted = set(retry_ids)
            filtered = [s for s in dataset if s.get("task_id") in wanted]
            if not filtered:
                run_logger.error(
                    "Retry failed: none of the %d requested task_ids exist in the current "
                    "dataset (dataset version changed?).",
                    len(wanted),
                )
                run.status = "FAILED"
                if retry_in_place:
                    _restore_retry_pass(run, index_mode="original")
                self.db.commit()
                return None
            run_logger.info("Retry run: %d of %d samples selected.", len(filtered), len(dataset))
            dataset = filtered

        run.total_samples = len(dataset)
        try:
            from backend.config import DATASETS, is_runtime_generated
            from backend.ops.observability import dataset_meta
            if is_runtime_generated(run.benchmark_name):
                run.set_meta({"dataset_file": "<runtime-generated>",
                              "dataset_sha256": None,
                              "dataset_samples": len(dataset)})
            else:
                entry = DATASETS.get(run.benchmark_name) or (None, None)
                raw_paths = entry[0]
                candidates = raw_paths if isinstance(raw_paths, (list, tuple)) else [raw_paths]
                quick = bool(params.get("quick_test"))
                chosen = next((p for p in candidates
                               if p and ("mini" in str(p).lower()) == quick), None)
                if chosen is None and quick and candidates:
                    # DATASETS lists full files only; derive the conventional
                    # mini path instead of misreporting the full dataset.
                    full = Path(str(candidates[0]))
                    mini = full.with_name(full.stem.replace("_full", "") + "_mini" + full.suffix)
                    chosen = str(mini) if mini.exists() else str(full)
                path = Path(chosen) if chosen else None
                if path is not None and not path.is_absolute():
                    path = Path(__file__).parents[2] / path
                run.set_meta(dataset_meta(path, len(dataset)))
        except Exception as exc:
            logger.debug("dataset metadata capture failed: %s", exc)
        self.db.commit()

        if not dataset:
            run_logger.error(f"Benchmark {run.benchmark_name} loaded empty dataset — marking FAILED.")
            run.status = "FAILED"
            if retry_in_place:
                _restore_retry_pass(run, index_mode="original")
            self.db.commit()
            return None

        start_index = run.current_index
        model_name = run.model_name
        # Expose run_id to evaluate_sample for live turn tracking (multi-turn)
        params["_run_id"] = run_id

        run_logger.info(
            "Starting %s | model=%s | samples=%d | index=%d/%d | temp=%.2f | max_tokens=%s | quick_test=%s",
            run.benchmark_name, model_name, len(dataset), start_index, len(dataset),
            params.get("temperature", 0.0), params.get("max_completion_tokens"),
            self.quick_test,
        )

        # When resuming from a midpoint, purge any partial/duplicate results at
        # or after the resume point (e.g. a FAILED sample at current_index that
        # would otherwise be re-scored twice).
        #
        # Merge-safe retry: a retry-in-place pass does NOT purge here. Its
        # stale rows are replaced atomically at flush time (_replace_retry_stale_rows),
        # so a crash/halt mid-pass can never delete an old failure before its
        # re-score exists. Only a plain resume purges; a retry pass never has
        # "stale tail" rows (its rows are exactly the ones being replaced).
        if start_index > 0 and not retry_in_place:
            resume_task_ids = {s.get("task_id") for s in dataset[start_index:] if s.get("task_id")}
            if resume_task_ids:
                stale_results = self.db.query(Result).filter(
                    Result.run_id == run_id,
                    Result.task_id.in_(resume_task_ids),
                ).all()
                if stale_results:
                    logger.info(
                        f"Run {run_id} resuming from index {start_index} — "
                        f"purging {len(stale_results)} stale result(s) at/after resume point."
                    )
                    for sr in stale_results:
                        self.db.delete(sr)
                    self.db.commit()

        logger.info(f"Starting benchmark {run.benchmark_name} for model {model_name} from index {start_index}/{len(dataset)}")
        set_live_start(run_id, start_index)

        # Seed the in-memory rolling display stats from already-committed
        # rows so resume keeps absolute totals (new samples increment it).
        # Single aggregate query (~1ms even at 10k rows); on failure poll
        # just falls back to DB stats.
        try:
            from sqlalchemy import func as _sa_func, case as _sa_case, cast as _sa_cast
            from sqlalchemy import Integer as _sa_Integer, Float as _sa_Float, or_ as _sa_or, not_ as _sa_not
            _sd = _sa_func.coalesce(Result.scoring_details, "")
            _skipped = _sa_or(_sd.like('%"skipped": true%'),
                              _sd.like('%"skipped":true%'))
            _not_skipped = _sa_not(_skipped)
            agg = self.db.query(
                _sa_func.count(Result.id).label("total"),
                _sa_func.sum(_sa_case((_not_skipped, _sa_cast(Result.correct, _sa_Integer)), else_=0)).label("correct"),
                _sa_func.sum(_sa_case((_not_skipped, 1), else_=0)).label("gradable"),
                _sa_func.sum(_sa_case((Result.tps > 0, Result.tps), else_=0.0)).label("tps_sum"),
                _sa_func.sum(_sa_case((Result.tps > 0, 1), else_=0)).label("tps_n"),
                _sa_func.sum(_sa_case((Result.ttft > 0, Result.ttft), else_=0.0)).label("ttft_sum"),
                _sa_func.sum(_sa_case((Result.ttft > 0, 1), else_=0)).label("ttft_n"),
                _sa_func.sum(_sa_case(
                    ((Result.ttft > 0) & (Result.prompt_tokens > 0),
                     _sa_cast(Result.prompt_tokens, _sa_Float) / Result.ttft),
                    else_=0.0)).label("pt_sum"),
                _sa_func.sum(_sa_case(
                    ((Result.ttft > 0) & (Result.prompt_tokens > 0), 1),
                    else_=0)).label("pt_n"),
                _sa_func.sum(_sa_case((_not_skipped, _sa_func.coalesce(Result.thinking_tokens, 0)), else_=0)).label("think"),
                _sa_func.sum(_sa_case((_not_skipped, _sa_func.coalesce(Result.response_tokens, 0)), else_=0)).label("resp"),
            ).filter(Result.run_id == run_id).first()
            if agg is not None:
                try:
                    tk_rows = self.db.query(
                        (_sa_func.coalesce(Result.thinking_tokens, 0) + _sa_func.coalesce(Result.response_tokens, 0)).label("tk")
                    ).filter(Result.run_id == run_id, _not_skipped).all()
                    tk_list = [int(r[0] or 0) for r in tk_rows]
                except Exception:
                    tk_list = []
                with _live_stats_lock:
                    _live_stats[run_id] = {
                        "total": int(agg.gradable or 0),
                        "correct": int(agg.correct or 0),
                        "tps_sum": float(agg.tps_sum or 0.0),
                        "tps_n": int(agg.tps_n or 0),
                        "ttft_sum": float(agg.ttft_sum or 0.0),
                        "ttft_n": int(agg.ttft_n or 0),
                        "prompt_tps_sum": float(agg.pt_sum or 0.0),
                        "prompt_tps_n": int(agg.pt_n or 0),
                        "think_tk": int(agg.think or 0),
                        "resp_tk": int(agg.resp or 0),
                        "total_tk": int((agg.think or 0) + (agg.resp or 0)),
                        "tk_list": tk_list,
                    }
        except Exception:
            logger.debug("Live stats seeding failed for run %s", run_id, exc_info=True)
        return run, dataset, start_index, model_name, run_logger

    def _poll_run_status(self, run, run_logger, i: int, total: int,
                         last_check: float, queue_paused: bool = False) -> tuple[str, float]:
        """Periodic pause/halt check (DB refresh, at most every 5s or 50 samples).

        Returns (action, new_last_check) where action is "ok", "paused",
        "halted", or "deleted". For model-queue runs (``queue_paused=True``)
        the PAUSED status is handled by the in-memory wait in run_evaluation,
        so the thread stays alive and the model stays loaded.
        """
        # Check for pause / abort periodically (not every iteration) to avoid
        # excessive DB round-trips for large datasets. Halt is checked via the
        # in-memory event in the caller; the DB refresh is only needed for PAUSED status.
        # Time-based arm covers slow long-context samples where 50 iterations
        # could take an hour — pause/halt UI feedback stays within ~5s.
        stale = (time.monotonic() - last_check) > _STATUS_STALE_SECS
        if not (i % _STATUS_CHECK_INTERVAL == 0 or i == total - 1 or stale):
            return "ok", last_check
        last_check = time.monotonic()
        try:
            self.db.refresh(run)
        except Exception:
            # Run row deleted mid-run (e.g. cleared history) — abort quietly.
            run_logger.warning("Deleted during execution — aborting loop.")
            return "deleted", last_check
        if run.status == "PAUSED":
            if queue_paused:
                return "ok", last_check
            run_logger.info("Paused at index %d.", i)
            run.current_index = i
            self.db.commit()
            return "paused", last_check
        if run.status in ("HALTED", "FAILED"):
            run_logger.info("Halted/aborted at index %d.", i)
            return "halted", last_check
        return "ok", last_check

    def _store_repetition(self, run_id: int, run, sample: Dict[str, Any],
                          i: int, result_data: Dict[str, Any], run_logger,
                          params: Dict[str, Any] | None = None) -> None:
        """Record a repetition-skipped sample and advance the index."""
        run_logger.warning("Repetition detected at index %d, skipping sample.", i)
        trigger = getattr(self.client, '_rep_trigger', None) or {}
        attempt, retry_ids_json = _retry_lineage(
            params, sample.get("task_id", f"sample_{i}"))
        scoring_details = json.dumps({"repetition": {
            "triggered_by": trigger.get("strategy"),
            "phase": trigger.get("phase"),
            "consecutive": trigger.get("consecutive"),
        }}) if trigger else None
        rep_result = Result(
            run_id=run_id,
            task_id=sample.get("task_id", f"sample_{i}"),
            prompt=result_data.get("prompt"),
            raw_response=result_data.get("raw_response", ""),
            extracted_code="",
            correct=False,
            error_message="Repetition detected — model output is looping (sample skipped)",
            elapsed_time=result_data.get("elapsed_time", 0.0),
            tps=result_data.get("tps", 0.0),
            ttft=result_data.get("ttft", 0.0),
            thinking_tokens=result_data.get("thinking_tokens", 0),
            response_tokens=result_data.get("response_tokens", 0),
            scoring_details=scoring_details,
            finish_reason="repetition",
            error_category="repetition",
            attempt_index=attempt,
            retried_task_ids=retry_ids_json,
            sample_meta_json=json.dumps(
                {**(result_data.get("_sample_meta") or {}),
                 "repetition": {"triggered_by": trigger.get("strategy"),
                                "phase": trigger.get("phase"),
                                "consecutive": trigger.get("consecutive")}},
                default=str),
        )
        if (run.get_parameters() or {}).get("retry_in_place"):
            _replace_retry_stale_rows(self.db, run_id, [rep_result.task_id])
        self.db.add(rep_result)
        run.current_index = i + 1
        self.db.commit()
        set_live_progress(run_id, i + 1)
        update_live_stats(run_id, result_data)

    @staticmethod
    def _result_to_record(run_id: int, sample: Dict[str, Any], i: int,
                          result_data: Dict[str, Any],
                          params: Dict[str, Any] | None = None) -> Result:
        """Build a Result row from a sample's result dict (incl. scoring_details)."""
        result_data = dict(result_data)
        if result_data.get("stream_timed_out"):
            if not result_data.get("error_message"):
                result_data["error_message"] = "Stream timed out — no tokens received for 60s (sample skipped)"
            result_data["correct"] = False

        sample_meta = result_data.pop("_sample_meta", None) or {}
        finish_reason = result_data.pop("finish_reason", None) or sample_meta.get("stop_reason_raw")
        error_category = result_data.pop("error_category", None) or sample_meta.get("error_category")
        params = params or {}
        if isinstance(sample_meta.get("sample_config"), dict):
            sample_meta["sample_config"].update({
                k: params.get(k) for k in (
                    "temperature", "max_completion_tokens", "system_prompt",
                    "quick_test", "stream_timeout", "stream_retries",
                    "disable_repetition_detection", "context_length")
            })
        task_id = sample.get("task_id", f"sample_{i}")
        retry_count, retried_ids_json = _retry_lineage(params, task_id)

        standard_keys = {"prompt", "raw_response", "extracted_code",
                         "correct", "error_message", "elapsed_time",
                         "tps", "ttft", "thinking_tokens", "response_tokens",
                         "thinking_content", "answer_content",
                         "prompt_tokens", "stream_timed_out"}
        extra = {k: v for k, v in result_data.items() if k not in standard_keys}
        if "scoring_details" in result_data:
            sd = result_data["scoring_details"]
            scoring_details = json.dumps(sd) if not isinstance(sd, str) else sd
        elif extra:
            scoring_details = json.dumps(extra)
        else:
            scoring_details = None
        return Result(
            run_id=run_id,
            task_id=sample.get("task_id", f"sample_{i}"),
            prompt=result_data.get("prompt"),
            raw_response=result_data.get("raw_response"),
            extracted_code=result_data.get("extracted_code"),
            correct=result_data.get("correct", False),
            error_message=result_data.get("error_message"),
            elapsed_time=result_data.get("elapsed_time", 0.0),
            tps=result_data.get("tps", 0.0),
            ttft=result_data.get("ttft", 0.0),
            thinking_tokens=result_data.get("thinking_tokens", 0),
            response_tokens=result_data.get("response_tokens", 0),
            prompt_tokens=result_data.get("prompt_tokens", 0),
            scoring_details=scoring_details,
            finish_reason=finish_reason,
            error_category=error_category,
            attempt_index=retry_count,
            retried_task_ids=retried_ids_json,
            sample_meta_json=json.dumps(sample_meta, default=str) if sample_meta else None,
        )

    def _store_sample_failure(self, run_id: int, run, sample: Dict[str, Any], i: int,
                              exc: Exception, run_logger, flush_fn,
                              params: Dict[str, Any] | None = None) -> str:
        """Record a failed sample; returns "aborted" when the loop must stop, else "continue".

        A single bad sample (transient HTTP error, parse failure, LM Studio
        hiccup) is recorded and skipped; the flushed batch + failure counter
        bookkeeping happens in the caller via consecutive_failures.
        """
        # A single bad sample (transient HTTP error, parse failure,
        # LM Studio hiccup) should NOT kill the whole run. Record a
        # failed result and keep going; only abort the run if many
        # samples fail in a row (pointing at a systemic problem).
        task_id = sample.get("task_id", f"sample_{i}")
        run_logger.error("Error evaluating sample %d (%s): %s", i, task_id, exc)
        try:
            flush_fn(i)
            fail_result = Result(
                run_id=run_id,
                task_id=sample.get("task_id", f"sample_{i}"),
                prompt=sample.get("prompt", ""),
                raw_response="",
                extracted_code="",
                correct=False,
                error_message=str(exc),
                elapsed_time=0.0, tps=0.0, ttft=0.0,
                thinking_tokens=0, response_tokens=0,
                finish_reason="error",
                error_category=classify_error(str(exc), exc),
                attempt_index=_retry_lineage(params, task_id)[0],
                retried_task_ids=_retry_lineage(params, task_id)[1],
                sample_meta_json=json.dumps(
                    {"error_class": type(exc).__name__,
                     "failed_at_index": i, "scorer_rev": SCORER_REV}, default=str),
            )
            if (run.get_parameters() or {}).get("retry_in_place"):
                _replace_retry_stale_rows(self.db, run_id, [fail_result.task_id])
            self.db.add(fail_result)
            run.current_index = i + 1
            self.db.commit()
        except Exception as commit_exc:
            # The Run row was deleted mid-run (e.g. user deleted it
            # from history while this thread was still writing).
            # The session is poisoned — roll back and abort quietly.
            run_logger.warning("Aborting loop — cannot record failure: %s", commit_exc)
            try:
                self.db.rollback()
            except Exception:
                pass
            return "aborted"
        set_live_progress(run_id, i + 1)
        update_live_stats(run_id, {"correct": False})
        return "continue"

    async def run_evaluation(self, run_id: int, params: Dict[str, Any]) -> None:
        """
        Main runner loop. Executes the benchmark sequentially, handles
        database state tracking, and listens for pause/halt commands.
        """
        halt_ev = params.get("_halt_event")
        # Model-queue runs pause in place (thread + loaded model stay alive);
        # normal runs exit the thread and resume via a fresh one.
        pause_ev = params.get("_pause_event")

        def _is_halted() -> bool:
            if halt_ev and halt_ev.is_set():
                return True
            return False

        opened = self._open_run(run_id, params)
        if opened is None:
            return
        run, dataset, start_index, model_name, run_logger = opened

        _batch_count = 0
        result_buffer = []
        consecutive_failures = 0
        _flush_failed = False
        # Time-based status refresh: the % 50 cadence below can lag for an
        # hour on slow long-context samples, so also refresh when >5s stale.
        _last_status_check = time.monotonic()

        def _flush_batch(final_index):
            nonlocal _batch_count, result_buffer, _flush_failed
            if _flush_failed:
                return
            try:
                if result_buffer:
                    if params.get("retry_in_place"):
                        _replace_retry_stale_rows(
                            self.db, run_id, [r.task_id for r in result_buffer])
                    self.db.add_all(result_buffer)
                    result_buffer = []
                run.current_index = final_index
                self.db.commit()
            except Exception:
                # The session is poisoned (e.g. the Run row was deleted
                # mid-flight — FK/integrity violation). Roll back, drop the
                # local buffer, and flag the run to abort at the next loop
                # check instead of spamming every subsequent flush.
                run_logger.error(
                    "Result flush failed at index %s — aborting run.",
                    final_index, exc_info=True,
                )
                try:
                    self.db.rollback()
                except Exception:
                    run_logger.debug("Rollback after flush failure also failed.", exc_info=True)
                result_buffer = []
                _flush_failed = True
            _batch_count = 0

        def _abort_if_flush_failed() -> bool:
            """Loop escape for a poisoned session — mirrors the _is_halted() pattern."""
            if not _flush_failed:
                return False
            run_logger.error("Aborting run %s — a result flush failed earlier; marking FAILED.", run_id)
            try:
                marker = "result flush failed — see server log"
                existing = (run.notes or "").strip()
                run.status = "FAILED"
                run.notes = f"{existing} | {marker}" if existing else marker
                self.db.commit()
            except Exception:
                run_logger.error("Could not mark run %s FAILED after flush failure.", run_id, exc_info=True)
                try:
                    self.db.rollback()
                except Exception:
                    pass
            return True

        try:
            for i in range(start_index, len(dataset)):
                if _is_halted():
                    run_logger.info("Halted via in-memory signal at index %d.", i)
                    _flush_batch(i)
                    if _abort_if_flush_failed():
                        return
                    run.status = "HALTED"
                    self.db.commit()
                    return
                if _abort_if_flush_failed():
                    return

                if pause_ev is not None and pause_ev.is_set() is True:
                    run_logger.info("Paused in model queue at index %d — waiting to resume.", i)
                    while pause_ev.is_set() is True and not _is_halted():
                        time.sleep(0.5)
                    if _is_halted():
                        continue
                    self.db.refresh(run)

                action, _last_status_check = self._poll_run_status(
                    run, run_logger, i, len(dataset), _last_status_check,
                    queue_paused=pause_ev is not None)
                if action != "ok":
                    # Don't lose buffered results on pause/halt/stop: flush
                    # whatever has been evaluated before returning.
                    _flush_batch(i)
                    _abort_if_flush_failed()
                    return

                sample = dataset[i]

                try:
                    result_data = await self.evaluate_sample(sample, params, model_name)

                    task_id = sample.get("task_id", f"sample_{i}")
                    run_logger.debug(
                        "[%d/%d] %s correct=%s tps=%.1f ttft=%.3f tokens=%d%s",
                        i + 1, len(dataset), task_id,
                        result_data.get("correct", False),
                        result_data.get("tps", 0.0),
                        result_data.get("ttft", 0.0),
                        result_data.get("response_tokens", 0),
                        f" error={result_data.get('error_message', '')[:80]}" if result_data.get("error_message") else "",
                    )

                    if _is_halted():
                        run_logger.info("Halted mid-sample at index %d — discarding result.", i)
                        _flush_batch(i)
                        if _abort_if_flush_failed():
                            return
                        run.status = "HALTED"
                        self.db.commit()
                        return

                    rep_detected = not getattr(self.client, '_rep_disabled', False) and getattr(self.client, '_repetition_detected', False)
                    if rep_detected:
                        self._store_repetition(run_id, run, sample, i, result_data,
                                               run_logger, params)
                        continue

                    result_record = self._result_to_record(run_id, sample, i, result_data, params)
                    result_buffer.append(result_record)
                    _batch_count += 1
                    consecutive_failures = 0
                    run.current_index = i + 1
                    set_live_progress(run_id, i + 1)
                    update_live_stats(run_id, result_data)

                    # Adaptive flush: NIAHS (3 samples) and other tiny suites need
                    # per-sample visibility (otherwise RUNNING stays 0/3 until the end).
                    if len(dataset) <= 10:
                        effective_bs = 1
                    else:
                        effective_bs = _BATCH_SIZE_LARGE if len(dataset) > _BATCH_SIZE_LARGE_THRESHOLD else _BATCH_SIZE
                    if _batch_count >= effective_bs:
                        _flush_batch(i + 1)
                        if _abort_if_flush_failed():
                            return

                except (SystemExit, KeyboardInterrupt):
                    raise
                except Exception as exc:
                    outcome = self._store_sample_failure(
                        run_id, run, sample, i, exc, run_logger, _flush_batch, params)
                    if outcome == "aborted":
                        return
                    consecutive_failures += 1
                    if consecutive_failures >= _MAX_CONSECUTIVE_FAILURES:
                        run_logger.error("Aborted — %d consecutive sample failures.", consecutive_failures)
                        _flush_batch(i + 1)
                        if _abort_if_flush_failed():
                            return
                        run.status = "FAILED"
                        params["_failure_class"] = "ConsecutiveSampleFailures"
                        params["_failed_at_index"] = i + 1
                        run.set_parameters({k: v for k, v in params.items()
                                            if k != "_halt_event"})
                        self.db.commit()
                        return
                    continue

            _flush_batch(len(dataset))
            if _abort_if_flush_failed():
                return
            run.status = "COMPLETED"
            self.db.commit()
            run_logger.info("Completed successfully — %d samples.", len(dataset))
        finally:
            # Retry-in-place restore runs BEFORE the webhook/clear block so the
            # terminal payload and poll() see the repaired row.
            if params.get("retry_in_place") and run.status in ("COMPLETED", "FAILED", "HALTED"):
                try:
                    _restore_retry_pass(
                        run, index_mode="complete" if run.status == "COMPLETED" else "leave")
                    self.db.commit()
                except Exception:
                    run_logger.error("retry-in-place finalization restore failed", exc_info=True)
                    try:
                        self.db.rollback()
                        failed_run = self.db.query(Run).filter(Run.id == run_id).first()
                        if failed_run is not None:
                            failed_run.status = "FAILED"
                            marker = "retry pass restore failed — see server log"
                            existing = (failed_run.notes or "").strip()
                            failed_run.notes = f"{existing} | {marker}" if existing else marker
                            self.db.commit()
                    except Exception:
                        # Session unrecoverable — defer to the lifecycle thread
                        # handler, which rolls back and marks the run FAILED.
                        run_logger.error(
                            "Could not mark run %s FAILED after restore failure — deferring to lifecycle handler",
                            run_id, exc_info=True)
                        raise
            try:
                if run.status in ("COMPLETED", "FAILED", "HALTED"):
                    from backend.ops.stats import compute_anti_loop_aggregate
                    _al = compute_anti_loop_aggregate(run_id, self.db, run)
                    _params = run.get_parameters() or {}
                    _params["anti_loop"] = _al
                    run.set_parameters(_params)
                    self.db.commit()
            except Exception:
                run_logger.debug("anti-loop aggregate persist skipped.", exc_info=True)
            try:
                if run.status in ("COMPLETED", "FAILED", "HALTED"):
                    from backend.ops.webhooks import fire_run_webhook
                    fire_run_webhook(run_id, run.status, model_name,
                                     run.benchmark_name, run.current_index,
                                     run.total_samples or len(dataset))
            except Exception:
                run_logger.debug("Completion webhook skipped (run row unreadable).", exc_info=True)
            clear_live_progress(run_id)
            clear_live_stats(run_id)
            clear_live_start(run_id)
            self.cleanup()

    @staticmethod
    def _question_text(sample: dict, result_data: dict) -> str:
        """Best-effort question text for diff fallback.

        Prefers the stored prompt (the exact text sent to the model, which
        covers dynamic prompts like NIAHS haystacks), then falls back to
        known sample keys across all benchmark schemas.
        """
        stored = (result_data.get("prompt") or "").strip()
        if stored:
            return stored
        for key in ("prompt", "question", "problem", "question_content",
                    "instruction", "context"):
            val = sample.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        # Tau3-Airline: user_scenario dict
        scenario = sample.get("user_scenario")
        if isinstance(scenario, dict) and scenario:
            try:
                return json.dumps(scenario, ensure_ascii=False, indent=2)
            except Exception:
                return str(scenario)
        # Multi-turn (GAIA/Tau3): first user turn
        turns = sample.get("turns")
        if isinstance(turns, list) and turns:
            for t in turns:
                if isinstance(t, dict) and t.get("content"):
                    return str(t["content"])
        # BFCL-style function prompt
        funcs = sample.get("function")
        if funcs:
            try:
                return json.dumps(funcs, ensure_ascii=False, indent=2)
            except Exception:
                return str(funcs)
        return ""

    @staticmethod
    def split_thinking(text: str) -> Tuple[str, str]:
        """Split a model output into (thinking, answer).

        Handles both `<think>...</think>` wrapping (raw_response) and plain
        answers (extracted_code after the fix). An opened but unclosed
        `<think>` means the model ran out of budget mid-reasoning, so the
        answer is empty.
        """
        text = (text or "").strip()
        if not text:
            return "", ""
        if "</think>" in text:
            thinking, answer = text.split("</think>", 1)
            return thinking, answer.strip()
        if "<think>" in text:
            return text, ""
        return "", text

    @classmethod
    def model_answer_text(cls, result_data: dict) -> str:
        """Best-effort final answer for display.

        Strips the reasoning block so the UI shows what the model actually
        answered (or nothing when thinking was cut off) instead of the first
        200 chars of the think block.
        """
        for text in ((result_data.get("extracted_code") or "").strip(),
                     (result_data.get("raw_response") or "").strip()):
            if not text:
                continue
            _, answer = cls.split_thinking(text)
            if answer:
                return answer
        return ""

    @staticmethod
    def _model_text(result_data: dict) -> str:
        """Best-effort model answer for diff fallback.

        Prefers the final answer (think block stripped). When the model was
        cut off mid-thinking, returns the raw text behind a marker so the
        panel still shows what the model produced.
        """
        ans = BaseBenchmark.model_answer_text(result_data)
        if ans:
            return ans
        raw = (result_data.get("raw_response") or result_data.get("extracted_code") or "").strip()
        if raw:
            return "(no final answer — thinking was cut off mid-generation)\n\n" + raw
        return ""

    @staticmethod
    def _extra_rules_html(sample: dict) -> str:
        """Optional scoring-rule hints (IFEval instructions, uncensor keywords)."""
        extras = []
        ids = sample.get("instruction_id_list")
        if isinstance(ids, list) and ids:
            extras.append("Rules: " + html.escape(", ".join(str(i) for i in ids)))
        kws = sample.get("expected_refusal_keywords")
        if isinstance(kws, list) and kws:
            extras.append("Expected keywords: " + html.escape(", ".join(str(k) for k in kws)))
        if not extras:
            return ""
        items = "".join(f'<div class="diff-rules">{e}</div>' for e in extras)
        return f'<div style="margin-bottom:12px">{items}</div>'

    def _generate_question_answer_diff(self, sample: dict, result_data: dict) -> str:
        """Fallback when there is no single expected answer (test/rule-based scoring).

        Always shows the question + model answer instead of a bare notice, so
        every benchmark diff is useful (IFEval, NIAHS, speed tests, uncensor,
        Aider Polyglot, Tau3-Airline, ...).
        """
        question = self._question_text(sample, result_data)
        model = self._model_text(result_data)
        if not model:
            model = "(no final answer — thinking was cut off mid-generation)"
        extras_html = self._extra_rules_html(sample)
        # Truncate very long prompts (NIAHS 64K haystacks, long-context) for display.
        q_display = (question[:3000] + "…") if len(question) > 3000 else question
        m_display = (model[:4000] + "…") if len(model) > 4000 else model
        return (
            '<div class="diff-panel">'
            '<div class="diff-caption">'
            'No single expected answer — this benchmark uses test-based or rule-based scoring.</div>'
            f'{extras_html}'
            '<div class="diff-label">Question</div>'
            f'<pre class="diff-code" style="margin-bottom:12px">{html.escape(q_display or "(no question stored)")}</pre>'
            '<div class="diff-label">Model Answer</div>'
            f'<pre class="diff-code">{html.escape(m_display or "(no model output)")}</pre>'
            '</div>'
        )

    def generate_diff(self, sample: dict, result_data: dict) -> str:
        """Generate a visual comparison. Override per benchmark for richer views."""
        expected = (
            sample.get("canonical_solution")
            or sample.get("answer")
            or sample.get("answers")
            or sample.get("ground_truth")
            or sample.get("best_answer")
            or ""
        )
        # Lists (BFCL answer arrays, exact_multi) render better as JSON than repr.
        if isinstance(expected, (list, dict)):
            try:
                expected = json.dumps(expected, ensure_ascii=False, indent=2)
            except Exception:
                expected = str(expected)
        extracted = result_data.get("extracted_code", "")
        raw = result_data.get("raw_response", "")
        answer = self.model_answer_text(result_data)
        cut_off = (
            ("<think>" in raw and "</think>" not in raw)
            or ("</think>" in raw and not answer)
        )

        if not expected or not str(expected).strip():
            return self._generate_question_answer_diff(sample, result_data)

        expected_str = str(expected).strip()
        extracted_str = answer or str(extracted).strip()
        raw_str = str(raw).strip()

        # Match check: extracted answer matches expected
        if extracted_str and extracted_str == expected_str:
            return (
                '<div class="diff-panel diff-panel-ok" style="padding:20px">'
                '<div class="diff-ok-text">&#10003; Answer matches expected</div>'
                f'<div class="diff-chip-ok">{html.escape(expected_str)}</div>'
                '</div>'
            )

        # Short answers (MCQ, exact numeric) — side-by-side comparison
        if len(expected_str) < 200:
            if answer:
                display_answer = answer
            elif cut_off:
                display_answer = "(no final answer — thinking was cut off mid-generation)"
            else:
                display_answer = raw_str[:300]
            return (
                '<div class="diff-panel diff-panel-bad">'
                '<div style="display:flex;gap:12px;margin-bottom:12px;flex-wrap:wrap">'
                '<div style="flex:1 1 200px;min-width:0">'
                '<div class="diff-label">Expected</div>'
                f'<div class="diff-expected">{html.escape(expected_str)}</div></div>'
                '<div class="diff-vs">&ne;</div>'
                '<div style="flex:1 1 200px;min-width:0">'
                '<div class="diff-label">Model Answer</div>'
                f'<div class="diff-model">{html.escape(display_answer[:200])}</div></div>'
                '</div>'
                f'<details class="diff-details"><summary>Full model response</summary>'
                f'<pre class="diff-raw">{html.escape(raw_str[:4000])}</pre></details>'
                '</div>'
            )

        # Longer content (code) — colored unified diff
        diff = list(difflib.unified_diff(
            expected_str.splitlines(), extracted_str.splitlines(),
            fromfile="expected", tofile="model output", n=1,
        ))
        if not diff:
            return (
                '<div class="diff-panel diff-panel-ok" style="padding:20px">'
                '<div class="diff-ok-text" style="margin-bottom:0">&#10003; Output matches expected</div></div>'
            )
        lines_html = []
        for line in diff:
            escaped = html.escape(line.rstrip())
            if line.startswith("+") and not line.startswith("+++"):
                lines_html.append(f'<div class="diff-line-add">{escaped}</div>')
            elif line.startswith("-") and not line.startswith("---"):
                lines_html.append(f'<div class="diff-line-sub">{escaped}</div>')
            elif line.startswith("@@"):
                lines_html.append(f'<div class="diff-line-hunk">{escaped}</div>')
            else:
                lines_html.append(f'<div class="diff-line-ctx">{escaped}</div>')
        return (
            '<div class="diff-block-mono">'
            '<div class="diff-block-head">Code Diff</div>'
            f'<div style="padding:4px 0">{"".join(lines_html)}</div></div>'
        )
