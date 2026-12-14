"""Tests for CRUXEvalBenchmark (code execution reasoning).

Unit tests mock the sandbox; Docker-gated integration tests skip when the
benchmax-sandbox image is absent/stale.
"""
import asyncio
import json
import subprocess
from pathlib import Path

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.benchmarks.cruxeval import CRUXEvalBenchmark
from tests.conftest import GEN_SHAPES, make_gen

DATA_DIR = Path(__file__).resolve().parents[1] / "data"


def _mock_gen(response="", shape="plain"):
    """Legacy plain shape by default; shape='think' exercises the reasoning path."""
    return make_gen(response, shape=shape)


def _run(sample, response, docker_usable=None, check_result=None, shape="plain"):
    db, client = MagicMock(), MagicMock()
    client.generate_completion = AsyncMock(return_value=_mock_gen(response, shape=shape))
    bench = CRUXEvalBenchmark(db, client, quick_test=True)
    if docker_usable is not None:
        bench._docker_usable_cache = docker_usable
    if check_result is not None:
        with patch("backend.sandbox.safe_executor.check_correctness_cruxeval", return_value=check_result) as m:
            result = asyncio.run(bench.evaluate_sample(sample, {"temperature": 0.0}, "test-model"))
            result["_mock"] = m
            return result
    return asyncio.run(bench.evaluate_sample(sample, {"temperature": 0.0}, "test-model"))


SAMPLE_OUTPUT = {
    "task_id": "cruxeval/output/sample_0",
    "task": "output",
    "category": "output",
    "sample_id": "sample_0",
    "code": "def f(nums):\n    return nums",
    "input": "[1, 2, 3]",
    "output": "[1, 2, 3]",
    "prompt": "prompt",
}

SAMPLE_INPUT = {
    "task_id": "cruxeval/input/sample_0",
    "task": "input",
    "category": "input",
    "sample_id": "sample_0",
    "code": "def f(nums):\n    return nums",
    "input": "[1, 2, 3]",
    "output": "[1, 2, 3]",
    "prompt": "prompt",
}


class TestOutputPrediction:
    @pytest.mark.parametrize("shape", GEN_SHAPES)
    def test_correct_literal_list(self, shape):
        result = _run(SAMPLE_OUTPUT, 'assert f([1, 2, 3]) == [1, 2, 3]', shape=shape)
        assert result["correct"] is True

    def test_int_vs_float_equality(self):
        sample = dict(SAMPLE_OUTPUT, output="2")
        result = _run(sample, "assert f(x) == 2.0")
        assert result["correct"] is True

    def test_string_literal(self):
        sample = dict(SAMPLE_OUTPUT, output="'hbtofdeiequ'")
        result = _run(sample, 'assert f(x) == "hbtofdeiequ"')
        assert result["correct"] is True

    def test_tuple_answer(self):
        sample = dict(SAMPLE_OUTPUT, output="(1, 2)")
        result = _run(sample, "assert f(x) == (1, 2)")
        assert result["correct"] is True

    def test_function_call_in_answer_rejected(self):
        result = _run(SAMPLE_OUTPUT, "assert f([1, 2, 3]) == f([1, 2, 3])")
        assert result["correct"] is False
        assert result["error_message"] == "non-literal answer"

    def test_arithmetic_expression_rejected(self):
        result = _run(SAMPLE_OUTPUT, "assert f([1, 2, 3]) == [1] + [2, 3]")
        assert result["correct"] is False

    def test_wrong_value(self):
        result = _run(SAMPLE_OUTPUT, "assert f([1, 2, 3]) == [3, 2, 1]")
        assert result["correct"] is False

    def test_empty_answer(self):
        result = _run(SAMPLE_OUTPUT, "")
        assert result["correct"] is False
        assert result["error_message"] == "Empty response"

    def test_answer_tags_preferred_over_prose(self):
        response = "Let me think...\n[ANSWER]\nassert f([1, 2, 3]) == [1, 2, 3]\n[/ANSWER]\nTrailing note."
        result = _run(SAMPLE_OUTPUT, response)
        assert result["correct"] is True

    def test_answer_tag_extraction(self):
        from backend.benchmarks.cruxeval import CRUXEvalBenchmark as B
        assert B._extract_answer("junk\n[ANSWER]\n1 + 1\n[/ANSWER]\njunk") == "1 + 1"
        assert B._extract_answer("no tags here\nlast line") == "last line"


class TestInputGeneration:
    def test_docker_skip_when_unusable(self):
        result = _run(SAMPLE_INPUT, 'assert f([1, 2, 3]) == [1, 2, 3]', docker_usable=False)
        assert result["correct"] is False
        assert result["scoring_details"]["skipped"] is True
        assert result["scoring_details"]["skip_reason"] == "docker_unavailable"

    def test_correct_args(self):
        result = _run(
            SAMPLE_INPUT,
            'assert f([1, 2, 3]) == [1, 2, 3]',
            docker_usable=True,
            check_result={"passed": True, "result": "passed"},
        )
        assert result["correct"] is True
        assert result["_mock"].call_args[0][1] == "[1, 2, 3]"

    def test_wrong_args(self):
        result = _run(
            SAMPLE_INPUT,
            'assert f([9, 9]) == [1, 2, 3]',
            docker_usable=True,
            check_result={"passed": False, "result": "failed: f(...) returned [9, 9], expected [1, 2, 3]"},
        )
        assert result["correct"] is False
        assert "failed" in (result["error_message"] or "")

    def test_args_extraction_multi_positional(self):
        from backend.benchmarks.cruxeval import CRUXEvalBenchmark as B
        assert B._extract_input_args('assert f("ba", "nana") == "banana"') == '"ba", "nana"'
        assert B._extract_input_args('assert f([1, 2], 3) == 4') == '[1, 2], 3'
        assert B._extract_input_args('[1, 2], "x, y"') == '[1, 2], "x, y"'


class TestDatasets:
    def test_full_dataset_1600_rows_split(self):
        with open(DATA_DIR / "cruxeval_full.json", encoding="utf-8") as f:
            data = json.load(f)
        assert len(data) == 1600
        outputs = [s for s in data if s["task"] == "output"]
        inputs = [s for s in data if s["task"] == "input"]
        assert len(outputs) == 800 and len(inputs) == 800
        for s in data:
            assert s["prompt"] and s["code"] and s["sample_id"]

    def test_mini_dataset_5_with_mix(self):
        with open(DATA_DIR / "cruxeval_mini.json", encoding="utf-8") as f:
            mini = json.load(f)
        assert len(mini) == 5
        outputs = [s for s in mini if s["task"] == "output"]
        inputs = [s for s in mini if s["task"] == "input"]
        assert len(outputs) >= 2 and len(inputs) >= 2
        # At least one string-valued answer for the literal parser path
        assert any(s["output"].startswith(("'", '"')) for s in outputs)

    def test_ground_truth_outputs_sort(self):
        """Score every output-task sample using its own ground truth."""
        from backend.benchmarks.cruxeval import CRUXEvalBenchmark as B
        with open(DATA_DIR / "cruxeval_full.json", encoding="utf-8") as f:
            data = json.load(f)
        for s in [s for s in data if s["task"] == "output"]:
            correct, err = B._score_output(f"assert f({s['input']}) == {s['output']}", s["output"])
            assert correct is True, (s["sample_id"], err)


def _docker_image_ok():
    try:
        r = subprocess.run(
            ["docker", "image", "inspect", "benchmax-sandbox:latest"],
            capture_output=True, timeout=10,
        )
        return r.returncode == 0
    except Exception:
        return False


@pytest.mark.docker
class TestDockerPath:
    def test_ground_truth_input_passes(self):
        if not _docker_image_ok():
            pytest.skip("benchmax-sandbox image not built")
        from backend.sandbox.safe_executor import check_correctness_cruxeval
        res = check_correctness_cruxeval(
            "def f(nums):\n    return nums", "[1, 2, 3]", "[1, 2, 3]", timeout=3.0,
        )
        assert "unknown executor" not in res["result"], "benchmax-sandbox image predates the cruxeval executor — rebuild the image"
        assert res["passed"] is True

    def test_wrong_input_fails(self):
        if not _docker_image_ok():
            pytest.skip("benchmax-sandbox image not built")
        from backend.sandbox.safe_executor import check_correctness_cruxeval
        res = check_correctness_cruxeval(
            "def f(nums):\n    return nums", "[9, 9]", "[1, 2, 3]", timeout=3.0,
        )
        assert "unknown executor" not in res["result"], "benchmax-sandbox image predates the cruxeval executor — rebuild the image"
        assert res["passed"] is False
