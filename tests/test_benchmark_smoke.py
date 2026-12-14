"""Smoke coverage for ALL registered benchmarks (registration + mini dataset shape).

Fast and hermetic: instantiation + load_dataset only. No LLM calls, no Docker.
Docker-backed evaluate_sample paths are covered by test_safe_executor.py
(INTEGRATION, Docker-gated) and test_benchmarks.py (mocked client).
"""
import inspect

import pytest
from unittest.mock import MagicMock


def _all_names():
    from backend.config import BENCHMARKS
    return [name for _, name in BENCHMARKS]


class TestRegistration:
    def test_registered_benchmark_count_is_exact(self):
        names = _all_names()
        # Exact count: a benchmark accidentally dropped from the registry
        # fails here instead of passing a ">= 35" floor. Update this number
        # when intentionally adding/removing one.
        assert len(names) == 36
        assert len(names) == len(set(names)), "duplicate benchmark names"
        assert "HumanEval+" in names
        assert "Tau2-Telecom" not in names  # removed: cannot be leaderboard-comparable locally

    def test_registry_sources_agree(self):
        """The benchmark registry is duplicated across four sources; drift is
        otherwise silent until a run starts."""
        from backend.config import BENCHMARKS, BENCHMARK_META, DATASETS
        from backend.ops.bench import BENCHMARK_CLASSES

        names = {name for _, name in BENCHMARKS}
        assert names == set(BENCHMARK_META), names ^ set(BENCHMARK_META)
        assert names == set(BENCHMARK_CLASSES), names ^ set(BENCHMARK_CLASSES)
        assert names == set(DATASETS), names ^ set(DATASETS)

    def test_unknown_raises(self):
        from backend.operations import _instantiate_benchmark
        with pytest.raises(ValueError, match="Unknown benchmark"):
            _instantiate_benchmark("NopeBench", MagicMock(), MagicMock(), quick_test=True)

    @pytest.mark.parametrize("name", _all_names())
    def test_instantiates(self, name):
        from backend.operations import _instantiate_benchmark
        bench = _instantiate_benchmark(name, MagicMock(), MagicMock(), quick_test=True)
        assert bench is not None
        assert inspect.iscoroutinefunction(bench.evaluate_sample)
        assert callable(bench.load_dataset)


class TestMiniDatasets:
    @pytest.mark.parametrize("name", _all_names())
    def test_mini_loads_nonempty_with_ids(self, name):
        from backend.operations import _instantiate_benchmark
        if name == "Aider Polyglot (Native)":
            from backend.sandbox.aider_native_runner import POLYGLOT_DIR
            if not POLYGLOT_DIR.is_dir():
                pytest.skip("Aider Polyglot (Native) exercises are not installed")
        bench = _instantiate_benchmark(name, MagicMock(), MagicMock(), quick_test=True)
        ds = bench.load_dataset()
        assert isinstance(ds, list) and len(ds) > 0
        first = ds[0]
        assert isinstance(first, dict)
        # Every sample must carry some task identifier
        assert any(k in first for k in (
            "task_id", "question_id", "key", "id", "problem_id", "name")), first.keys()


class TestRealDbConstruction:
    def test_aime_constructs_with_real_session(self):
        """Prove a benchmark builds against a real DB session (not just MagicMock)."""
        from backend.benchmarks.aime import AIMEBenchmark
        from backend.database import get_db
        with get_db() as db:
            bench = AIMEBenchmark(db, MagicMock(), quick_test=True)
            ds = bench.load_dataset()
            assert isinstance(ds, list) and len(ds) > 0
