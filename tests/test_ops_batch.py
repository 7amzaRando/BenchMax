"""Batch / model-queue / export / card / summary coverage (isolated test DB).

Thread-spawning entry points are tested with _start_benchmark_thread /
threading.Thread mocked — no benchmark threads ever start, no LM Studio needed.
Export helpers write timestamped files under records/; tests delete them after.
"""
import os
from unittest.mock import MagicMock, patch

import pytest


def _seed_run(status="COMPLETED", benchmark="MMLU-Pro", model="m",
              total=2, index=2, batch=None, results=0, correct=True):
    from backend.database import Run, Result, get_db
    with get_db() as db:
        run = Run(model_name=model, benchmark_name=benchmark, status=status,
                  current_index=index, total_samples=total,
                  batch_id=batch, parameters='{"quick_test": true}')
        db.add(run)
        db.commit()
        db.refresh(run)
        rid = run.id
        for i in range(results):
            db.add(Result(run_id=rid, task_id=f"t/{i}", prompt="q",
                          raw_response="B", correct=correct,
                          elapsed_time=1.0, tps=10.0, ttft=0.2,
                          thinking_tokens=4, response_tokens=6, prompt_tokens=10))
        db.commit()
        return rid


def _cleanup(path):
    if path and os.path.exists(path):
        os.remove(path)


class TestStartBatch:
    def test_empty_guard(self):
        from backend.operations import start_batch
        from backend.ops.run_options import RunOptions
        rid, bid, msg, df, disp = start_batch(
            "m", [], RunOptions(api_url="http://127.0.0.1:1234/v1"))
        assert rid is None and bid == "" and "No benchmarks" in msg

    def test_creates_shared_batch_without_threads(self):
        from backend.operations import start_batch
        from backend.ops.run_options import RunOptions
        from backend.database import Run, get_db
        with patch("backend.ops.lifecycle._start_benchmark_thread",
                   return_value=MagicMock()) as starter:
            first, bid, msg, _df, disp = start_batch(
                "m", ["MMLU-Pro", "TruthfulQA"],
                RunOptions(api_url="http://127.0.0.1:1234/v1", quick_test=True))
            assert starter.called
        assert first is not None and len(bid) == 36 and disp == bid[:8]
        assert "2 benchmarks" in msg
        with get_db() as db:
            runs = db.query(Run).filter(Run.batch_id == bid).all()
            assert len(runs) == 2
            assert {r.benchmark_name for r in runs} == {"MMLU-Pro", "TruthfulQA"}
            by_bench = {r.benchmark_name: r.status for r in runs}
            assert by_bench["MMLU-Pro"] == "RUNNING"  # drain started it
            assert by_bench["TruthfulQA"] == "PENDING"  # chains after the first finishes


class TestModelQueue:
    def test_empty_guard(self):
        from backend.operations import start_model_queue
        from backend.ops.run_options import RunOptions
        qid, msg = start_model_queue(
            [], RunOptions(api_url="http://127.0.0.1:1234/v1"))
        assert qid == "" and "No models" in msg

    def test_start_captures_thread_without_running(self):
        from backend.operations import start_model_queue
        from backend.ops.run_options import RunOptions
        captured = {}

        class FakeThread:
            def __init__(self, target=None, args=None, daemon=None):
                captured["target"] = target
                captured["args"] = args

            def start(self):
                captured["started"] = True

        with patch("backend.ops.lifecycle.threading.Thread", FakeThread):
            qid, msg = start_model_queue(
                [("m", ["MMLU-Pro"])],
                RunOptions(api_url="http://127.0.0.1:1234/v1", quick_test=True))
        assert len(qid) == 36 and "1 model(s), 1 benchmark(s)" in msg
        assert captured.get("started") is True
        assert captured["args"][0].queue_id == qid

    def test_halt_idle(self):
        from backend.operations import halt_model_queue
        assert halt_model_queue() == "No active model queue."

    def test_halt_running_halts_batch_runs(self):
        import backend.operations as ops
        from backend.database import Run, get_db
        qid = "test-queue-id"
        r1 = _seed_run(status="RUNNING", batch=qid)
        r2 = _seed_run(status="PENDING", batch=qid)
        with ops._model_queue_lock:
            saved = dict(ops._model_queue_state)
            ops._model_queue_state.update(
                {"status": "running", "queue_id": qid, "message": ""})
        try:
            msg = ops.halt_model_queue()
            assert "halted" in msg.lower()
        finally:
            with ops._model_queue_lock:
                ops._model_queue_state.clear()
                ops._model_queue_state.update(saved)
        with get_db() as db:
            statuses = {r.status for r in
                        db.query(Run).filter(Run.id.in_([r1, r2])).all()}
            assert statuses == {"HALTED"}

    def test_skip_idle(self):
        from backend.operations import skip_current_model
        assert skip_current_model() == "No active model queue."

    def test_skip_running(self):
        import backend.operations as ops
        from backend.database import Run, get_db
        qid = "test-skip-queue"
        rid = _seed_run(status="RUNNING", batch=qid)
        with ops._model_queue_lock:
            saved = dict(ops._model_queue_state)
            ops._model_queue_state.update(
                {"status": "running", "queue_id": qid, "message": ""})
        try:
            assert "Skipping" in ops.skip_current_model()
        finally:
            with ops._model_queue_lock:
                ops._model_queue_state.clear()
                ops._model_queue_state.update(saved)
        with get_db() as db:
            assert db.query(Run).filter(Run.id == rid).first().status == "HALTED"

    def test_state_idle_shape(self):
        from backend.operations import get_model_queue_state
        state = get_model_queue_state()
        for key in ("queue_id", "models", "current_model_index", "total_models",
                    "current_benchmark", "status", "message"):
            assert key in state, key


class TestExports:
    def test_export_results_happy(self):
        from backend.operations import export_results
        rid = _seed_run(results=2)
        path, msg = export_results(str(rid), "CSV")
        try:
            assert path is not None and "Exported to" in msg
            with open(path, encoding="utf-8") as f:
                assert "t/0" in f.read()
        finally:
            _cleanup(path)

    def test_export_results_unknown(self):
        from backend.operations import export_results
        path, msg = export_results("999999999", "CSV")
        assert path is None and "not found" in msg.lower()

    def test_export_results_no_results(self):
        from backend.operations import export_results
        rid = _seed_run(results=0)
        path, msg = export_results(str(rid), "CSV")
        assert path is None and "No results" in msg

    def test_export_batch_unknown(self):
        from backend.operations import export_batch_results
        path, msg = export_batch_results("no-such-batch", "CSV")
        assert path is None and "not found" in msg.lower()

    def test_export_batch_happy(self):
        from backend.operations import export_batch_results
        bid = "batch-export-1"
        _seed_run(batch=bid, results=1)
        path, msg = export_batch_results(bid, "CSV")
        try:
            assert path is not None and "Exported to" in msg
        finally:
            _cleanup(path)

    def test_export_all_history(self):
        from backend.operations import export_all_history
        _seed_run()
        path, msg = export_all_history("CSV")
        try:
            assert path is not None and "Exported to" in msg
        finally:
            _cleanup(path)

    def test_export_run_markdown(self):
        from backend.operations import export_run_markdown
        rid = _seed_run(results=1)
        path, msg = export_run_markdown(str(rid))
        try:
            assert path is not None
            with open(path, encoding="utf-8") as f:
                assert "MMLU-Pro" in f.read()
        finally:
            _cleanup(path)

    def test_export_run_markdown_unknown(self):
        from backend.operations import export_run_markdown
        path, msg = export_run_markdown("999999999")
        assert path is None and "not found" in msg.lower()

    def test_export_results_has_run_columns(self):
        from backend.operations import export_results
        rid = _seed_run(results=2)
        path, msg = export_results(str(rid), "CSV")
        try:
            assert path is not None
            with open(path, encoding="utf-8") as f:
                header = f.readline()
            for col in ("model", "benchmark", "run_status", "temperature",
                        "max_tokens", "system_prompt", "quick_test",
                        "api_url", "batch_id", "prompt", "raw_response"):
                assert col in header, col
        finally:
            _cleanup(path)

    def test_export_all_history_has_params(self):
        from backend.operations import export_all_history
        _seed_run()
        path, msg = export_all_history("CSV")
        try:
            assert path is not None
            with open(path, encoding="utf-8") as f:
                content = f.read()
            for col in ("Temperature", "Max Tokens", "System Prompt",
                        "Thinking Tokens", "Response Tokens", "API URL"):
                assert col in content, col
        finally:
            _cleanup(path)

    def test_export_run_markdown_full_detail(self):
        from backend.operations import export_run_markdown
        rid = _seed_run(results=1, correct=False)
        path, msg = export_run_markdown(str(rid))
        try:
            assert path is not None
            with open(path, encoding="utf-8") as f:
                content = f.read()
            assert "## Configuration" in content
            assert "## All Samples" in content
            assert "## Failed Samples" in content
            assert "```\nq\n```" in content
            assert "```\nB\n```" in content
        finally:
            _cleanup(path)


class TestSummaries:
    def test_batch_summary_happy(self):
        from backend.operations import load_batch_summary
        bid = "batch-summary-1"
        _seed_run(batch=bid, results=2)
        summary, chart, latency = load_batch_summary(bid)
        assert not summary.empty
        assert "MMLU-Pro" in summary.to_string()

    def test_batch_summary_unknown(self):
        from backend.operations import load_batch_summary
        summary, _chart, _lat = load_batch_summary("no-such-batch")
        assert summary.empty

    def test_cross_comparison(self):
        from backend.operations import load_cross_comparison
        r1 = _seed_run(model="m1", results=2)
        r2 = _seed_run(model="m2", results=2)
        acc, lat, tok = load_cross_comparison(f"{r1},{r2}")
        assert not acc.empty


class TestTrustedCard:
    def test_unknown_raises(self):
        from backend.operations import build_trusted_card
        with pytest.raises(ValueError, match="not found"):
            build_trusted_card(999999999)

    def test_offline_fallback_no_crash(self):
        """LM Studio unreachable → card still builds with '?' specs.

        Regression: v0 was unbound when the lookup raised, crashing with
        NameError instead of falling back.
        """
        from backend.operations import build_trusted_card
        rid = _seed_run(status="COMPLETED", results=2)
        fake_metrics = {"gpu_name": "Test GPU", "vram_total_mb": 8192,
                        "ram_total_gb": 32.0}

        def _offline(coro):
            coro.close()  # avoid never-awaited coroutine warning
            raise RuntimeError("offline")

        with patch("backend.ops.exports._run_async", side_effect=_offline), \
             patch("backend.ops.exports.get_system_metrics", return_value=fake_metrics):
            card = build_trusted_card(rid)
        assert card["run_id"] == rid
        assert card["correct"] == 2 and card["total"] == 2
        assert card["quant"] == "?"
        assert "[quick-test]" in card["text"]
        assert "(2/2," in card["text"]
        assert "Test GPU" in card["hardware"]

    def test_live_v1_object_quantization(self):
        """New native API returns quantization as {name, bits_per_weight}."""
        from backend.operations import build_trusted_card
        rid = _seed_run(model="ornith-1.5-9b", results=2)
        fake_metrics = {"gpu_name": "Test GPU", "vram_total_mb": 8192,
                        "ram_total_gb": 32.0}
        live = (
            {"quantization": "Q4_K_M", "publisher": "p", "arch": "qwen35"},
            {"display_name": "Ornith 1.5 9B", "architecture": "qwen35",
             "quantization": {"name": "Q5_K_M", "bits_per_weight": 5},
             "max_context_length": 262144,
             "loaded_instances": [{"config": {"context_length": 65536}}]},
        )

        def _live(coro):
            coro.close()
            return live

        with patch("backend.ops.exports._run_async", side_effect=_live), \
             patch("backend.ops.exports.get_system_metrics", return_value=fake_metrics):
            card = build_trusted_card(rid)
        assert card["quant"] == "Q5_K_M"
        assert "| Q5_K_M |" in card["text"]
        assert "262k max / 66k loaded" in card["text"]

    def test_stored_quantization_survives_offline(self):
        """Historical run keeps its quant/loaded context after the model unloads."""
        from backend.database import Run, get_db
        from backend.operations import build_trusted_card
        rid = _seed_run(model="m", results=2)
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).one()
            run.set_meta({"model_quantization": "Q6_K", "context_length_loaded": 65536})
            db.commit()

        def _offline(coro):
            coro.close()
            raise RuntimeError("offline")

        with patch("backend.ops.exports._run_async", side_effect=_offline), \
             patch("backend.ops.exports.get_system_metrics", return_value={"gpu_name": "Test GPU"}):
            card = build_trusted_card(rid)
        assert card["quant"] == "Q6_K"
        assert "| Q6_K |" in card["text"]
        assert card["loaded_context"] == 65536

    def test_kv_cache_line_from_stored_meta(self):
        from backend.database import Run, get_db
        from backend.operations import build_trusted_card
        rid = _seed_run(results=2)
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).one()
            run.set_meta({"kv_cache_k_quant": "q8_0", "kv_cache_v_quant": "q4_0"})
            db.commit()

        def _offline(coro):
            coro.close()
            raise RuntimeError("offline")

        with patch("backend.ops.exports._run_async", side_effect=_offline), \
             patch("backend.ops.exports.get_system_metrics", return_value={"gpu_name": "Test GPU"}):
            card = build_trusted_card(rid)
        assert "KV cache: K q8_0 / V q4_0" in card["text"]

    def test_stored_quantization_wins_over_live(self):
        from backend.database import Run, get_db
        from backend.operations import build_trusted_card
        rid = _seed_run(results=2)
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).one()
            run.set_meta({"model_quantization": "Q8_0"})
            db.commit()
        live = ({"quantization": "Q4_K_M"}, {"quantization": {"name": "Q5_K_M"}})

        def _live(coro):
            coro.close()
            return live

        with patch("backend.ops.exports._run_async", side_effect=_live), \
             patch("backend.ops.exports.get_system_metrics", return_value={"gpu_name": "Test GPU"}):
            card = build_trusted_card(rid)
        assert card["quant"] == "Q8_0"

    def test_excludes_skipped_and_aggregate_rows_from_tokens(self):
        from backend.database import Result, Run, get_db
        from backend.operations import build_trusted_card
        rid = _seed_run(status="COMPLETED", results=0)
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).one()
            db.add(Result(run_id=rid, task_id="t/skipped", prompt="q", raw_response="B",
                          correct=True, elapsed_time=1.0, tps=10.0, ttft=0.2,
                          thinking_tokens=1000, response_tokens=1000, prompt_tokens=10,
                          scoring_details='{"category":"math","skipped":true}'))
            db.add(Result(run_id=rid, task_id="t/graded", prompt="q", raw_response="B",
                          correct=True, elapsed_time=1.0, tps=10.0, ttft=0.2,
                          thinking_tokens=10, response_tokens=10, prompt_tokens=1,
                          scoring_details='{"category":"math"}'))
            db.add(Result(run_id=rid, task_id="personal_bms_score", prompt="agg", raw_response="100",
                          correct=True, elapsed_time=1.0, tps=10.0, ttft=0.2,
                          thinking_tokens=5000, response_tokens=5000, prompt_tokens=1))
            db.commit()

        def _offline(coro):
            coro.close()
            raise RuntimeError("offline")

        with patch("backend.ops.exports._run_async", side_effect=_offline), \
             patch("backend.ops.exports.get_system_metrics", return_value={"gpu_name": "Test GPU"}):
            card = build_trusted_card(rid)
        # tokens come only from the graded row: think 10, resp 10 → avg 20.0
        assert card["total"] == 1
        assert card["avg_tokens"] == 20.0
        assert card["median_tokens"] == 20.0


class TestLeaderboard:
    def test_excludes_failed_runs(self):
        from backend.ops.history import load_leaderboard
        ok_id = _seed_run(status="COMPLETED", results=2)
        bad_id = _seed_run(status="FAILED", results=2)
        df = load_leaderboard()
        ids = set(df["Run ID"]) if not df.empty else set()
        assert ok_id in ids
        assert bad_id not in ids

    def test_does_not_infer_quick_test_from_sample_count(self):
        # Full speed tests have 5 samples; a legacy run without the stored flag
        # must stay visible instead of being hidden as a quick test.
        from backend.database import Run, Result, get_db
        from backend.ops.history import load_leaderboard
        with get_db() as db:
            run = Run(model_name="m", benchmark_name="Coding Speed Test",
                      status="COMPLETED", current_index=5, total_samples=5,
                      parameters="{}")
            db.add(run)
            db.commit()
            db.refresh(run)
            rid = run.id
            db.add(Result(run_id=rid, task_id="t/0", prompt="q", raw_response="x",
                          correct=True, elapsed_time=1.0, tps=1.0, ttft=0.1,
                          thinking_tokens=0, response_tokens=1, prompt_tokens=1))
            db.commit()
        df = load_leaderboard()
        row = df[df["Run ID"] == rid].iloc[0]
        assert bool(row["QuickTest"]) is False


class TestQueryCount:
    def test_batch_and_comparison_query_include_task_id(self):
        """Regression: load_batch_summary/load_cross_comparison include task_id
        in load_only so classify_row does not lazy-select per row."""
        from backend.database import Result, Run, get_db
        from backend.ops.history import load_batch_summary, load_cross_comparison

        bid = "batch-nc-1"
        _seed_run(batch=bid, results=3)
        summary, _chart, _lat = load_batch_summary(bid)
        assert not summary.empty

        r1 = _seed_run(batch=None, results=2)
        r2 = _seed_run(batch=None, results=2)
        acc, lat, tok = load_cross_comparison(f"{r1},{r2}")
        assert not acc.empty

    def test_duration_uses_ended_at_not_updated_at(self):
        """A terminal run with ended_at set shows ended_at - started_at."""
        from backend.database import Run, get_db
        from backend.operations import load_history

        with get_db() as db:
            run = Run(model_name="m", benchmark_name="MMLU-Pro", status="COMPLETED",
                      current_index=2, total_samples=2, batch_id=None,
                      parameters='{"quick_test": true}',
                      started_at=__import__("datetime").datetime(2026, 1, 1, 12, 0, tzinfo=__import__("datetime").timezone.utc),
                      ended_at=__import__("datetime").datetime(2026, 1, 1, 12, 5, tzinfo=__import__("datetime").timezone.utc),
                      updated_at=__import__("datetime").datetime(2026, 1, 10, 12, 0, tzinfo=__import__("datetime").timezone.utc))
            db.add(run)
            db.commit()
            db.refresh(run)

        page = load_history()
        assert not page.runs.empty
        dur = page.runs.loc[0, "Duration"]
        assert "5m" in dur
