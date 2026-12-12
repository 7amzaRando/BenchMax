"""Offline tests for HumanEval+ — no LM Studio, no Docker, no network.

Grading is delegated to the vendored official EvalPlus v0.1.10 grader; these
tests mock that grader and the parity suite (test_humaneval_plus_parity.py)
verifies it against upstream.
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.benchmarks.humaneval import HumanEvalBenchmark
from backend.benchmarks.humaneval_plus import HumanEvalPlusBenchmark
from backend.benchmarks.scoring import NO_ANSWER_ERROR
from backend.sandbox.safe_executor import SandboxUnavailableError


def _run_async(coro):
    return asyncio.run(coro)


def _mock_gen(response: str, *, answer_content: str | None = None,
              thinking_content: str = "") -> dict:
    """Build a generation result; answer_content defaults to a plain answer."""
    return {
        "raw_response": response,
        "answer_content": response if answer_content is None else answer_content,
        "thinking_content": thinking_content,
        "elapsed_time": 1.5,
        "tps": 42.0,
        "ttft": 0.2,
        "prompt_tokens": 100,
        "response_tokens": 20,
        "thinking_tokens": 0,
    }


def _make_bench(client_response: str, **kwargs) -> HumanEvalPlusBenchmark:
    client = MagicMock()
    client.generate_completion = AsyncMock(return_value=_mock_gen(client_response, **kwargs))
    return HumanEvalPlusBenchmark(MagicMock(), client, quick_test=False)


def _sample() -> dict:
    """Official v0.1.10 row with the fields the grader needs."""
    return {
        "task_id": "HumanEval/0",
        "prompt": "def double(x):\n",
        "entry_point": "double",
        "canonical_solution": "    return x * 2\n",
        "base_input": [[2], [3]],
        "plus_input": [[4]],
        "atol": 1e-6,
        "contract": "",
        "test": "def check(candidate):\n    assert candidate(2) == 4\n",
    }


def _verdict(**overrides) -> dict:
    v = {
        "correct": True, "error": None, "sanitized_code": "def double(x):\n    return x * 2",
        "base_status": "pass", "plus_status": "pass", "base_failed": 0,
        "plus_failed": 0, "base_inputs": 2, "plus_inputs": 1, "atol": 1e-6,
        "min_time_limit": 4.0, "gt_time_limit_factor": 4.0, "suite_timeout": 61,
        "dataset_hash": "abc123", "backend": "docker",
    }
    v.update(overrides)
    return v


class TestHumanEvalPlusDataset:
    def test_full_dataset_has_all_tasks(self):
        rows = HumanEvalPlusBenchmark(MagicMock(), MagicMock()).load_dataset()
        assert len(rows) == 164
        ids = [r["task_id"] for r in rows]
        assert len(set(ids)) == 164
        assert set(ids) == {f"HumanEval/{i}" for i in range(164)}
        for row in rows:
            # Official v0.1.10 shape: explicit inputs, no precomputed results.
            assert {"prompt", "entry_point", "canonical_solution", "base_input",
                    "plus_input", "atol", "contract"} <= set(row)
            assert "results" not in row

    def test_mini_dataset_has_five_tasks_and_excludes_32(self):
        bench = HumanEvalPlusBenchmark(MagicMock(), MagicMock(), quick_test=True)
        mini = bench.load_dataset()
        assert len(mini) == 5
        ids = [r["task_id"] for r in mini]
        assert len(set(ids)) == 5
        assert "HumanEval/32" not in ids
        full_ids = {r["task_id"] for r in HumanEvalPlusBenchmark(MagicMock(), MagicMock()).load_dataset()}
        assert set(ids) <= full_ids

    def test_task32_uses_official_find_zero_oracle(self):
        rows = HumanEvalPlusBenchmark(MagicMock(), MagicMock()).load_dataset()
        task32 = [r for r in rows if r["task_id"] == "HumanEval/32"]
        assert len(task32) == 1
        row = task32[0]
        assert row["atol"] == 1e-4
        assert len(row["base_input"]) + len(row["plus_input"]) == 888
        assert "results" not in row


class TestHumanEvalPlusConfig:
    def test_metadata_overrides(self):
        assert HumanEvalPlusBenchmark.DATASET_FILE == "humaneval_plus_full.json"
        assert HumanEvalPlusBenchmark.CATEGORY == "HumanEval+"
        assert HumanEvalPlusBenchmark.EVAL_TIMEOUT == 60.0
        assert HumanEvalPlusBenchmark.USE_CODE_SIZE_TIMEOUT is False

    def test_base_humaneval_keeps_its_timeout_heuristic(self):
        assert HumanEvalBenchmark.EVAL_TIMEOUT == 10.0
        assert HumanEvalBenchmark.USE_CODE_SIZE_TIMEOUT is True
        assert HumanEvalBenchmark(MagicMock(), MagicMock())._timeout_for(10) == 5.0
        assert HumanEvalBenchmark(MagicMock(), MagicMock())._timeout_for(10_000) == 10.0

    def test_plus_uses_flat_60s_timeout_for_metadata_only(self):
        # Official per-input limits live in the grader; this cap is display-only.
        assert HumanEvalPlusBenchmark(MagicMock(), MagicMock())._timeout_for(10) == 60.0
        assert HumanEvalPlusBenchmark(MagicMock(), MagicMock())._timeout_for(10_000) == 60.0


class TestHumanEvalPlusGrading:
    @pytest.mark.parametrize("correct,error,expected_error", [
        (True, None, None),
        (False, "EvalPlus: base=fail", "EvalPlus: base=fail"),
    ])
    def test_verdict_mapping(self, correct, error, expected_error):
        answer = "```python\ndef double(x):\n    return x * 2\n```"
        bench = _make_bench(answer)
        with patch("backend.benchmarks.humaneval_plus.grade",
                   return_value=_verdict(correct=correct, error=error)) as grader:
            result = _run_async(bench.evaluate_sample(_sample(), {"temperature": 0.0}, "test-model"))

        assert result["correct"] is correct
        assert result["error_message"] == expected_error
        assert result["scoring_details"]["category"] == "HumanEval+"
        assert result["scoring_details"]["official_protocol"] is True
        kwargs = grader.call_args.kwargs
        assert kwargs["use_docker"] is True
        assert kwargs["fast_check"] is True

    def test_temperature_marks_result_non_comparable(self):
        bench = _make_bench("```python\ndef double(x):\n    return x * 2\n```")
        with patch("backend.benchmarks.humaneval_plus.grade", return_value=_verdict()):
            result = _run_async(bench.evaluate_sample(_sample(), {"temperature": 0.7}, "test-model"))
        assert result["correct"] is True
        assert result["scoring_details"]["official_protocol"] is False
        assert "temperature" in result["scoring_details"]["official_protocol_reason"]

    def test_no_answer_fails_closed_without_grading(self):
        # A reasoning model that spent its whole budget thinking must not be
        # graded from raw output (the think-block bug class).
        bench = _make_bench(
            "<think>let me reason about doubling",
            answer_content="",
            thinking_content="let me reason about doubling",
        )
        with patch("backend.benchmarks.humaneval_plus.grade") as grader:
            result = _run_async(bench.evaluate_sample(_sample(), {}, "test-model"))

        assert result["correct"] is False
        assert result["error_message"] == NO_ANSWER_ERROR
        assert result["scoring_details"]["category"] == "HumanEval+"
        assert result["scoring_details"]["official_protocol"] is False
        grader.assert_not_called()

    def test_docker_unavailable_marks_sample_skipped_not_wrong(self):
        bench = _make_bench("```python\ndef double(x):\n    return x * 2\n```")
        with patch("backend.benchmarks.humaneval_plus.grade",
                   side_effect=SandboxUnavailableError("boom")):
            result = _run_async(bench.evaluate_sample(_sample(), {}, "test-model"))
        assert result["correct"] is False
        assert result["error_message"] == "Skipped: boom"
        assert result["scoring_details"]["skipped"] is True
        assert result["scoring_details"]["skip_reason"] == "docker_unavailable"
        assert result["scoring_details"]["official_protocol"] is False


class TestHumanEvalPlusSandbox:
    def test_numpy_is_allowed_for_humaneval_tests(self):
        from backend.sandbox import container_runner

        assert "numpy" in container_runner._HUMANEVAL_SAFE_MODULES
        assert "subprocess" not in container_runner._HUMANEVAL_SAFE_MODULES
        assert container_runner._safe_humaneval_import("numpy").__name__ == "numpy"
