"""task_id -> category index for backfilling old runs (split from ops/stats.py)."""

import logging
import threading

from backend.ops.bench import _instantiate_benchmark
from .sql_aggregates import _scoring_details_of

logger = logging.getLogger(__name__)


def _stored_result_category(result) -> str | None:
    """Category recorded in a result's scoring_details (None if absent)."""
    extra = _scoring_details_of(result)
    if isinstance(extra, dict):
        cat = extra.get("category")
        if cat and cat != "unknown":
            return str(cat)
    return None


def _sample_category_for_benchmark(sample: dict, benchmark_name: str) -> str | None:
    """Derive a sample's category the same way current benchmark code does,
    so backfilled old runs match what new runs record in scoring_details."""
    if benchmark_name == "LiveCodeBench":
        return sample.get("difficulty") or None
    if benchmark_name == "Aider Polyglot":
        return sample.get("language") or None
    if benchmark_name in ("BigCodeBench", "BigCodeBench-Hard"):
        return benchmark_name
    for key in ("category", "topic", "domain", "subject"):
        val = sample.get(key)
        if isinstance(val, str) and val and val != "unknown":
            return val
    return None


# Compact task_id -> category index, built once per benchmark. The old path
# re-instantiated the benchmark and loaded the whole dataset (LiveCodeBench is
# ~587 MB on disk) on every History click. Only these small string maps are
# cached, never the dataset itself. The cap is deliberately small: each map can
# hold thousands of ids and there is no benefit in pinning one per benchmark,
# so a handful of recently viewed benchmarks is enough.
_CATEGORY_INDEX_CACHE_MAX = 8
_category_index_cache: dict[str, dict[str, str]] = {}
_category_index_lock = threading.Lock()


def _category_index(benchmark_name: str, db) -> dict[str, str]:
    with _category_index_lock:
        hit = _category_index_cache.get(benchmark_name)
        if hit is not None:
            return hit
    try:
        bench = _instantiate_benchmark(benchmark_name, db, None)
        dataset = bench.load_dataset()
    except Exception:
        logger.debug("Category backfill skipped for %s (dataset unavailable)", benchmark_name, exc_info=True)
        return {}
    index: dict[str, str] = {}
    for s in dataset:
        if not isinstance(s, dict):
            continue
        cat = _sample_category_for_benchmark(s, benchmark_name)
        if not cat:
            continue
        for key in (s.get("task_id"), s.get("question_id"), s.get("key")):
            if isinstance(key, str) and key:
                index[key] = cat
    with _category_index_lock:
        if len(_category_index_cache) >= _CATEGORY_INDEX_CACHE_MAX:
            _category_index_cache.pop(next(iter(_category_index_cache)))
        _category_index_cache[benchmark_name] = index
    return index


def _backfill_category_map(benchmark_name: str, db, task_ids: list[str]) -> dict[str, str]:
    """Map task_id → category from a cached compact index (old runs only).
    Returns {} on any failure (dataset removed, redesigned, or genuinely
    single-category like HumanEval)."""
    index = _category_index(benchmark_name, db)
    return {tid: index[tid] for tid in task_ids if tid in index}
