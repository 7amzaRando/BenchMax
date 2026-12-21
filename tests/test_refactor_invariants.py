"""Invariants for the internal-request/helper refactors.

Pins the observable contracts that the refactors must not change: public
signatures, positional worker entry points, queue-entry shape, and the
per-turn ``scoring_details.turns`` records (including subclass overrides).
"""
import asyncio
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from backend.benchmarks.multi_turn_base import (
    MultiTurnBenchmark,
    _NO_TOOL_CALLS,
    _TurnRunState,
)
from backend.ops import lifecycle, modelqueue
from backend.ops.run_options import RunOptions


class TestModelQueueInvariants:
    def test_public_start_model_queue_signature_unchanged(self):
        assert list(inspect.signature(modelqueue.start_model_queue).parameters) == [
            "model_benchmarks", "options",
        ]

    def test_positional_worker_entry_builds_config(self):
        seen = {}
        options = RunOptions(
            api_url="url", api_key="key", temperature=0.5, max_tokens=99,
            system_prompt="sp", quick_test=True, disable_repetition_detection=True,
            context_length=4096, stream_timeout=30, stream_retries=2,
        )
        with patch.object(modelqueue, "_run_model_queue_worker",
                          side_effect=lambda cfg: seen.setdefault("cfg", cfg)):
            modelqueue._run_model_queue_in_thread(
                "q", [("m", ["MMLU-Pro"])], options,
            )
        cfg = seen["cfg"]
        assert isinstance(cfg, modelqueue._QueueConfig)
        assert cfg.options is options
        assert (cfg.queue_id, cfg.options.api_url, cfg.options.api_key,
                cfg.options.temperature, cfg.options.max_tokens,
                cfg.options.system_prompt, cfg.options.quick_test,
                cfg.options.disable_repetition_detection,
                cfg.options.context_length, cfg.options.stream_timeout,
                cfg.options.stream_retries) == (
            "q", "url", "key", 0.5, 99, "sp", True, True, 4096, 30, 2,
        )
        assert cfg.model_benchmarks == [("m", ["MMLU-Pro"])]

    def test_worker_helpers_exist(self):
        for name in ("_queue_wait_for_idle", "_queue_load_model", "_stage_model_runs",
                     "_queue_wait_unpaused", "_execute_queued_benchmark",
                     "_cleanup_queue", "_run_model_queue_worker"):
            assert callable(getattr(modelqueue, name))

    def test_start_model_queue_passes_config_to_worker(self):
        with patch.object(modelqueue, "benchmark_exists", return_value=True), \
             patch.object(modelqueue._state, "model_queue_is_live", return_value=False), \
             patch.object(modelqueue.threading, "Thread") as fake_thread:
            qid, _msg = modelqueue.start_model_queue(
                [("m", ["MMLU-Pro"])], RunOptions(api_url="url", quick_test=True))
        assert qid
        kwargs = fake_thread.call_args.kwargs
        # The worker now takes one config snapshot (persisted before start).
        assert kwargs["target"] is modelqueue._run_model_queue_worker
        cfg = kwargs["args"][0]
        assert isinstance(cfg, modelqueue._QueueConfig)
        assert cfg.queue_id == qid and cfg.options.quick_test is True
        assert cfg.model_benchmarks == [("m", ["MMLU-Pro"])]


class _FakeMT(MultiTurnBenchmark):
    def load_dataset(self):
        return []

    async def evaluate_turn(self, turn_idx, conversation, sample, params, model_name):
        self.calls.append(turn_idx)
        return {"response": f"answer-{turn_idx}", "done": True,
                "gen": {"tps": 12.0, "ttft": 0.2, "response_tokens": 3}}

    def score(self, sample, conversation, final_response):
        return {"correct": True, "score": 1.0, "details": {}}


class TestMultiTurnInvariants:
    def test_evaluate_sample_signature_unchanged(self):
        assert list(inspect.signature(MultiTurnBenchmark.evaluate_sample).parameters) == [
            "self", "sample", "params", "model_name",
        ]

    def test_subclass_overrides_are_dispatched_and_turn_shape_preserved(self):
        bench = _FakeMT(MagicMock(), MagicMock())
        bench.calls = []
        bench._get_model_context_limit = AsyncMock(return_value=32768)
        sample = {"task_id": "t", "turns": [{"role": "user", "content": "hi"}],
                  "max_turns": 3}
        result = asyncio.run(bench.evaluate_sample(sample, {}, "m"))

        assert bench.calls == [0]  # overridden evaluate_turn, done=True stops the loop
        assert result["correct"] is True
        turns = result["scoring_details"]["turns"]
        assert turns[0] == {"turn": -1, "role": "user", "content": "hi"}
        assert set(turns[1]) == {
            "turn", "role", "content", "tps", "ttft", "thinking_tokens",
            "response_tokens", "prompt_tokens", "elapsed_time", "stop_reason",
            "tool_calls",
        }
        assert turns[1]["response_tokens"] == 3
        assert result["scoring_details"]["max_turns"] == 3

    def test_turn_detail_tool_calls_sentinel_and_stop_reason_override(self):
        base = MultiTurnBenchmark._turn_detail(1, "assistant", "x", None)
        assert "tool_calls" not in base
        assert base["tps"] == 0.0 and base["stop_reason"] == ""
        with_calls = MultiTurnBenchmark._turn_detail(
            1, "assistant", "x", None, tool_calls=None,
            stop_reason="repetition", repetition=True,
        )
        assert with_calls["tool_calls"] is None
        assert with_calls["stop_reason"] == "repetition"
        assert with_calls["repetition"] is True
        assert _NO_TOOL_CALLS is not None

    def test_state_stats_and_failure_result_shape(self):
        state = _TurnRunState({"thinking": 0, "response": 0, "prompt": 0})
        state.add_gen({"tps": 5.0, "response_tokens": 2, "elapsed_time": 1.5})
        assert state.stats() == {
            "elapsed_time": 1.5, "tps": 5.0, "ttft": 0.0,
            "thinking_tokens": 0, "response_tokens": 2, "prompt_tokens": 0,
        }
        state.add_gen({"response_tokens": 9}, keep_last=True)
        assert state.last_tps == 5.0  # closing turn keeps previous tps on omission

        bench = _FakeMT(MagicMock(), MagicMock())
        failed = bench._failure_result("p", [], state, "Halted", halted=True)
        assert failed["correct"] is False
        assert failed["error_message"] == "Halted"
        assert failed["scoring_details"] == {"turns": [], "halted": True}
        assert failed["tps"] == 5.0


class TestLifecycleInvariants:
    def test_public_signatures_unchanged(self):
        expected = {
            # The ~10-field option block is now one RunOptions carrier
            # (trigger_run also accepts the legacy keyword spellings until its
            # in-tree callers migrate).
            "trigger_run": ["selected_model", "benchmark_name", "options",
                            "legacy_options"],
            "start_batch": ["selected_model", "selected_benchmarks", "options"],
            "resume_run": ["run_id", "options"],
        }
        for name, params in expected.items():
            assert list(inspect.signature(getattr(lifecycle, name)).parameters) == params

    def test_request_entry_shape_unchanged(self):
        request = lifecycle._RunRequest(
            RunOptions(api_url="url", api_key="key", temperature=0.0,
                       max_tokens=10, system_prompt="sp", quick_test=False,
                       context_length=4096),
            benchmark_name="MMLU-Pro", remaining_ids=[2],
            marker_batch_id="batch", previous_status="PAUSED",
        )
        assert request.to_entry(7) == {
            "run_id": 7, "api_url": "url", "api_key": "key", "temperature": 0.0,
            "max_tokens": 10, "sys_prompt": "sp", "quick_test": False,
            "context_length": 4096, "remaining_ids": [2],
            "marker_batch_id": "batch", "benchmark_name": "MMLU-Pro",
            "previous_status": "PAUSED",
        }
        # Notes / pause flag survive a queue round-trip; defaults stay out of
        # the entry so older queue rows keep their exact shape.
        with_notes = lifecycle._RunRequest(
            RunOptions(notes="KV cache: Q8_0", pause_on_no_answer=True)).to_entry(8)
        assert with_notes["notes"] == "KV cache: Q8_0"
        assert with_notes["pause_on_no_answer"] is True
        assert "notes" not in lifecycle._RunRequest(RunOptions()).to_entry(9)

    def test_enqueue_request_delegates_to_resume_queue(self):
        request = lifecycle._RunRequest(
            RunOptions(api_url="url", api_key="key", temperature=0.0,
                       max_tokens=10, system_prompt="sp", quick_test=False))
        with patch.object(lifecycle, "_enqueue_resume", return_value=3) as enqueue:
            assert lifecycle._enqueue_request(request, 7) == 3
        assert enqueue.call_args.args[0]["run_id"] == 7

    def test_create_run_row_contract(self):
        db = MagicMock()
        row = lifecycle._create_run_row(db, "m", "MMLU-Pro", {"a": 1}, "batch")
        assert (row.model_name, row.benchmark_name, row.status, row.batch_id) == (
            "m", "MMLU-Pro", "PENDING", "batch",
        )
        assert row.parameters == '{"a": 1}'
        db.add.assert_called_once_with(row)
        db.commit.assert_called_once()
        db.refresh.assert_called_once_with(row)

    def test_trigger_and_resume_use_request_dataclass(self):
        with patch.object(lifecycle, "benchmark_exists", return_value=True), \
             patch.object(lifecycle, "get_db", return_value=MagicMock()), \
             patch.object(lifecycle, "_build_run_params", return_value={"a": 1}), \
             patch.object(lifecycle, "_create_run_row",
                          return_value=SimpleNamespace(id=42)), \
             patch.object(lifecycle, "_enqueue_request", return_value=0) as trigger_enq, \
             patch.object(lifecycle, "_drain_resume_queue", return_value=[42]), \
             patch.object(lifecycle._state, "get_active_batch", return_value=(None, None)):
            run_id, msg = lifecycle.trigger_run(
                "m", "MMLU-Pro", RunOptions(api_url="url", quick_test=True))
        assert run_id == 42 and "started" in msg
        assert isinstance(trigger_enq.call_args.args[0], lifecycle._RunRequest)

        run = MagicMock()
        run.status = "PAUSED"
        run.batch_id = None
        run.benchmark_name = "MMLU-Pro"
        run.get_parameters.return_value = {"api_url": "stored"}
        with patch.object(lifecycle, "get_db", return_value=MagicMock()), \
             patch.object(lifecycle, "_halt_events", {}), \
             patch.object(lifecycle._state, "_model_queue_state", {"status": "running"}), \
             patch.object(lifecycle, "_enqueue_request", return_value=0) as resume_enq, \
             patch.object(lifecycle, "_drain_resume_queue", return_value=[]):
            lifecycle.resume_run(7, RunOptions(api_url="url"))
        assert isinstance(resume_enq.call_args.args[0], lifecycle._RunRequest)
