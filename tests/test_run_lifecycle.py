"""Tests for run lifecycle operations (trigger, pause, halt, resume)."""
import pytest
from unittest.mock import MagicMock, patch


class TestCheckBenchmarkReadiness:
    def test_ready_benchmark(self):
        from backend.operations import check_benchmark_readiness
        issues = check_benchmark_readiness("HumanEval", quick_test=True)
        assert isinstance(issues, list)
        # Quick test skips dataset check, so should be empty or runtime-only
        for issue in issues:
            assert "kind" in issue
            assert "action" in issue

    def test_unknown_benchmark(self):
        from backend.operations import check_benchmark_readiness
        issues = check_benchmark_readiness("Nonexistent Benchmark")
        # Unknown names have no dataset/runtime entries, so no known
        # blockers — rejection happens later at trigger time (ValueError).
        assert issues == []


class TestInstantiateBenchmark:
    def test_known_benchmarks(self):
        from backend.operations import _instantiate_benchmark
        db = MagicMock()
        client = MagicMock()
        for name in ["HumanEval", "MMLU-Pro", "TruthfulQA"]:
            bench = _instantiate_benchmark(name, db, client, quick_test=True)
            assert bench is not None

    def test_unknown_raises(self):
        from backend.operations import _instantiate_benchmark
        db = MagicMock()
        client = MagicMock()
        with pytest.raises(ValueError, match="Unknown benchmark"):
            _instantiate_benchmark("FakeBenchmark", db, client)


class TestBuildRunParams:
    def test_basic_params(self):
        from backend.operations import _build_run_params
        from backend.ops.run_options import RunOptions
        params = _build_run_params(RunOptions(
            api_url="http://127.0.0.1:1234/v1",
            max_tokens=4096,
            system_prompt="You are helpful.",
            temperature=0.7,
            quick_test=True,
            disable_repetition_detection=False,
        ))
        assert params["api_url"] == "http://127.0.0.1:1234/v1"
        assert params["max_completion_tokens"] == 4096
        assert params["system_prompt"] == "You are helpful."
        assert params["temperature"] == 0.7
        assert params["quick_test"] is True

    def test_none_temp(self):
        from backend.operations import _build_run_params
        from backend.ops.run_options import RunOptions
        params = _build_run_params(RunOptions(
            api_url="http://127.0.0.1:1234/v1",
            max_tokens=2048,
            system_prompt="",
            temperature=None,
            quick_test=False,
            disable_repetition_detection=False,
        ))
        assert "temperature" not in params

    def test_stream_opts_default(self):
        from backend.operations import _build_run_params
        from backend.ops.run_options import RunOptions
        params = _build_run_params(RunOptions(
            api_url="http://x/v1", max_tokens=2048, system_prompt="",
            temperature=0.0, quick_test=False, disable_repetition_detection=False,
        ))
        assert params["stream_timeout"] == 300.0
        assert params["stream_retries"] == 1

    def test_stream_opts_passthrough_and_clamp(self):
        from backend.operations import _build_run_params
        from backend.ops.run_options import RunOptions
        params = _build_run_params(RunOptions(
            api_url="http://x/v1", max_tokens=2048, system_prompt="",
            temperature=0.0, quick_test=False, disable_repetition_detection=False,
            stream_timeout=120.0, stream_retries=3,
        ))
        assert params["stream_timeout"] == 120.0
        assert params["stream_retries"] == 3
        # Out-of-range and garbage clamp to bounds/defaults, never crash.
        params = _build_run_params(RunOptions(
            api_url="http://x/v1", max_tokens=2048, system_prompt="",
            temperature=0.0, quick_test=False, disable_repetition_detection=False,
            stream_timeout=99999, stream_retries=99,
        ))
        assert params["stream_timeout"] == 3600.0
        assert params["stream_retries"] == 5
        params = _build_run_params(RunOptions(
            api_url="http://x/v1", max_tokens=2048, system_prompt="",
            temperature=0.0, quick_test=False, disable_repetition_detection=False,
            stream_timeout="garbage", stream_retries=-2,
        ))
        assert params["stream_timeout"] == 300.0
        assert params["stream_retries"] == 0

    def test_notes_included_when_set(self):
        from backend.operations import _build_run_params
        from backend.ops.run_options import RunOptions
        params = _build_run_params(RunOptions(notes="  KV cache: Q8_0 · Batch size: 512  "))
        assert params["notes"] == "KV cache: Q8_0 · Batch size: 512"
        assert params["_run_meta"]["effective_config"]["notes"] == params["notes"]

    def test_notes_absent_when_empty_and_capped(self):
        from backend.operations import _build_run_params
        from backend.ops.run_options import RunOptions
        assert "notes" not in _build_run_params(RunOptions(notes="   "))
        long_params = _build_run_params(RunOptions(notes="x" * 5000))
        assert len(long_params["notes"]) == 2000

    def test_aider_native_knobs_stored_when_specified(self):
        from backend.operations import _build_run_params
        from backend.ops.run_options import RunOptions
        # Default None -> omitted (runner applies upstream defaults).
        params = _build_run_params(RunOptions(api_url="http://x/v1", max_tokens=2048,
                                               system_prompt="", temperature=0.0,
                                               quick_test=False, disable_repetition_detection=False))
        assert "aider_max_chat_history_tokens" not in params
        assert "aider_auto_lint" not in params
        # Specified values stored verbatim (including explicit False).
        params = _build_run_params(RunOptions(api_url="http://x/v1", max_tokens=2048,
                                               system_prompt="", temperature=0.0,
                                               quick_test=False, disable_repetition_detection=False,
                                               aider_max_chat_history_tokens=16384,
                                               aider_auto_lint=False))
        assert params["aider_max_chat_history_tokens"] == 16384
        assert params["aider_auto_lint"] is False

    def test_create_run_row_carries_notes(self):
        from unittest.mock import MagicMock
        from backend.ops.lifecycle_common import _create_run_row
        db = MagicMock()
        row = _create_run_row(db, "m", "MMLU-Pro", {"notes": "KV cache: F16"}, "batch")
        assert row.notes == "KV cache: F16"
        row2 = _create_run_row(db, "m", "MMLU-Pro", {"a": 1}, "batch")
        assert row2.notes is None


class TestUpdateRunNotes:
    def test_notes_update_keeps_parameters_in_sync(self, monkeypatch):
        from contextlib import contextmanager
        from backend.database import Run
        from backend.ops import lifecycle_run

        run = Run(model_name="m", benchmark_name="b", status="COMPLETED",
                  parameters='{"temperature": 0.5, "notes": "old"}')

        class _Query:
            def filter(self, *_a):
                return self

            def first(self):
                return run

        class _DB:
            def query(self, *_a):
                return _Query()

            def commit(self):
                pass

        @contextmanager
        def _fake_get_db():
            yield _DB()

        monkeypatch.setattr(lifecycle_run, "get_db", _fake_get_db)
        assert lifecycle_run.update_run_notes(1, "KV cache: Q8_0") == "KV cache: Q8_0"
        assert run.notes == "KV cache: Q8_0"
        assert run.get_parameters()["notes"] == "KV cache: Q8_0"
        assert run.get_parameters()["temperature"] == 0.5  # other params intact
        lifecycle_run.update_run_notes(1, "")
        assert run.notes == ""
        assert "notes" not in run.get_parameters()


class TestPollStructure:
    def test_poll_returns_expected_keys(self):
        from backend.operations import poll
        fake_metrics = {
            "cpu_percent": 12.5, "ram_used_gb": 4.0, "ram_total_gb": 16.0,
            "ram_percent": 25.0, "gpu_available": False, "gpu_name": "none",
            "gpu_load": 0.0, "vram_total_mb": 0, "vram_used_mb": 0, "vram_percent": 0.0,
        }
        with patch("backend.ops.stats.get_system_metrics", return_value=fake_metrics):
            result = poll(active_run_id=None)
        # operations.poll returns the FLAT internal dict (api_poll nests it
        # into telemetry/run_progress/batch_progress for the REST response).
        assert isinstance(result, dict)
        for key in ("metrics", "prog_val", "status_md", "avg_tps",
                    "avg_ttft", "accuracy", "batch_prog_val", "batch_done", "batch_total",
                    "active_runs"):
            assert key in result, key
        assert result["metrics"]["cpu_percent"] == 12.5
        assert isinstance(result["active_runs"], list)

    def test_batch_running_run_with_live_stats_does_not_crash(self):
        """Regression: poll() died with KeyError('ttft_vals') when a RUNNING
        run in the active batch had in-memory live stats merged over the
        SQL batch dict (which only ships placeholder *_vals keys)."""
        from backend.database import Run, Result, get_db
        from backend.operations import poll
        import backend.ops.state as _state
        from backend.benchmarks.base import update_live_stats

        with get_db() as db:
            run = Run(model_name="m", benchmark_name="MMLU-Pro", status="RUNNING",
                      current_index=1, total_samples=5, batch_id="batch-reg-1",
                      parameters='{"quick_test": true}')
            db.add(run)
            db.commit()
            db.refresh(run)
            run_id = run.id
            db.add(Result(run_id=run_id, task_id="mmlu_pro/0", prompt="p",
                          raw_response="A", correct=True, tps=50.0, ttft=0.5,
                          thinking_tokens=10, response_tokens=20, prompt_tokens=100))
            db.commit()

        _state.set_active_batch("batch-reg-1", 1234567890.0)
        try:
            update_live_stats(run_id, {"correct": True, "tps": 50.0, "ttft": 0.5,
                                       "prompt_tokens": 100, "thinking_tokens": 10,
                                       "response_tokens": 20})
            fake_metrics = {
                "cpu_percent": 12.5, "ram_used_gb": 4.0, "ram_total_gb": 16.0,
                "ram_percent": 25.0, "gpu_available": False, "gpu_name": "none",
                "gpu_load": 0.0, "vram_total_mb": 0, "vram_used_mb": 0, "vram_percent": 0.0,
            }
            with patch("backend.ops.stats.get_system_metrics", return_value=fake_metrics):
                result = poll(active_run_id=None)
        finally:
            _state.clear_active_batch()

        df = result["batch_summary_df"]
        assert not df.empty
        row = df.iloc[0]
        assert row["Avg TTFT"] == "0.5s"
        assert row["Avg TPS"] == 50.0
        assert row["Total Tokens"] == 30

    def test_live_stats_display_shape_matches_sql_stats(self):
        """live_stats_to_display must carry every key consumers read from the
        SQL batch dict (avg_tokens + placeholder *_vals lists)."""
        from backend.benchmarks.base import live_stats_to_display
        display = live_stats_to_display({
            "total": 2, "correct": 1, "tps_sum": 100.0, "tps_n": 2,
            "ttft_sum": 1.0, "ttft_n": 2,
            "prompt_tps_sum": 200.0, "prompt_tps_n": 2,
            "think_tk": 30, "resp_tk": 40, "total_tk": 70,
        })
        for key in ("avg_tps", "avg_ttft", "avg_prompt_tps", "accuracy", "correct",
                    "total", "total_tk", "think_tk", "resp_tk", "avg_tokens",
                    "median_tokens",
                    "tps_vals", "ttft_vals", "prompt_tps_vals"):
            assert key in display, key
        assert display["avg_tokens"] == 35.0
        assert display["ttft_vals"] == []


class TestLiveProgress:
    def test_counter_roundtrip(self, uuid_run_ids):
        from backend.benchmarks.base import (
            set_live_progress, get_live_progress, clear_live_progress)
        rid = uuid_run_ids[0]
        assert get_live_progress(rid) is None
        set_live_progress(rid, 7)
        assert get_live_progress(rid) == 7
        clear_live_progress(rid)
        assert get_live_progress(rid) is None

    def test_run_progress_prefers_live_counter(self, uuid_run_ids):
        from backend.benchmarks.base import set_live_progress, clear_live_progress
        from backend.operations import _compute_run_progress
        rid = uuid_run_ids[1]
        run = MagicMock()
        run.id = rid
        run.benchmark_name = "HumanEval"
        run.status = "RUNNING"
        run.total_samples = 100
        run.current_index = 5  # last committed flush
        stats = {"avg_tps": 10.0, "avg_ttft": 0.5, "avg_prompt_tps": 20.0,
                 "accuracy": "50.0%", "think_tk": 10, "resp_tk": 10, "total_tk": 20}
        try:
            set_live_progress(rid, 9)  # 4 more samples done since flush
            rp = _compute_run_progress(run, stats=stats)
            assert rp["prog_val"] == 0.09
            assert "(9/100)" in rp["status_md"]
            # status_md is rendered as a plain text node by the React UI.
            assert "**" not in rp["status_md"]
            assert rp["status"] == "RUNNING"
            assert (rp["current"], rp["total"]) == (9, 100)
        finally:
            clear_live_progress(rid)
        rp = _compute_run_progress(run, stats=stats)
        assert rp["prog_val"] == 0.05
        assert "(5/100)" in rp["status_md"]

    def test_run_progress_eta_while_running(self, uuid_run_ids):

        from backend.benchmarks import base as bench_base
        from backend.operations import _compute_run_progress
        rid = uuid_run_ids[2]
        run = MagicMock()
        run.id = rid
        run.benchmark_name = "HumanEval"
        run.status = "RUNNING"
        run.total_samples = 100
        run.current_index = 0
        stats = {"avg_tps": 10.0, "avg_ttft": 0.5, "avg_prompt_tps": 20.0,
                 "accuracy": "50.0%", "think_tk": 10, "resp_tk": 10, "total_tk": 20}
        try:
            with patch("time.monotonic", side_effect=[1000.0, 1030.0]):
                bench_base.set_live_start(rid, 0)  # t=1000
                bench_base.set_live_progress(rid, 10)  # 10 done in 30s
                rp = _compute_run_progress(run, stats=stats)  # t=1030
            # 10 samples / 30s -> 90 remaining at 1/3 sample per s = 270s
            assert rp["eta_seconds"] == 270
            assert rp["eta"] == "~4m30s"
            # Not running (paused/finished) -> no ETA
            run.status = "PAUSED"
            rp = _compute_run_progress(run, stats=stats)
            assert rp["eta"] == "" and rp["eta_seconds"] is None
        finally:
            bench_base.clear_live_start(rid)
            bench_base.clear_live_progress(rid)
        # No live start stamp (e.g. fresh process) -> no ETA
        run.status = "RUNNING"
        rp = _compute_run_progress(run, stats=stats)
        assert rp["eta"] == "" and rp["eta_seconds"] is None
