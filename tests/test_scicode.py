"""Tests for SciCodeBenchmark (multi-step scientific coding).

Unit tests mock generation and the sandbox; Docker-gated integration tests
skip when the image is absent/stale.
"""
import asyncio
import json
import subprocess

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.benchmarks.scicode import SciCodeBenchmark, _extract_python_block, MULTISTEP_TEMPLATE


def _mock_gen(response="", tps=50.0, ttft=0.3, elapsed=1.5, thinking=10, response_tokens=40, prompt_tokens=200):
    return {
        "model_name": "test",
        "raw_response": response,
        "thinking_content": "",
        "answer_content": response,
        "elapsed_time": elapsed,
        "ttft": ttft,
        "tps": tps,
        "prompt_tokens": prompt_tokens,
        "response_tokens": response_tokens,
        "thinking_tokens": thinking,
        "stream_timed_out": False,
    }


SAMPLE_PROBLEM = {
    "task_id": "scicode/99",
    "problem_id": "99",
    "problem_name": "Test Problem",
    "description": "Do the thing.",
    "background": "Background info.",
    "io": "Inputs and outputs.",
    "dependencies": "import numpy as np\nimport math",
    "category": "Numerical",
    "sub_steps": [
        {
            "step_number": "99.1",
            "description": "Step one: add two vectors.",
            "background": "",
            "function_header": "def add(a, b):\n    '''Add two vectors.'''",
            "test_cases": ["assert list(add([1], [2])) == [3]"],
            "return_line": "    return out",
            "ground_truth": "",
        },
        {
            "step_number": "99.2",
            "description": "Step two: scale the result.",
            "background": "",
            "function_header": "def scale(a, s):\n    '''Scale a vector.'''",
            "test_cases": ["assert list(scale([3], 2)) == [6]"],
            "return_line": "    return out",
            "ground_truth": "",
        },
    ],
}


def _run(sample, responses, check_result=None):
    db, client = MagicMock(), MagicMock()
    gens = [_mock_gen(r) for r in responses]
    client.generate_completion = AsyncMock(side_effect=gens)
    bench = SciCodeBenchmark(db, client, quick_test=True)
    # Grading is mocked below; the H5/Docker pre-flight would otherwise skip
    # the sample on a Docker-less host (CI) before generation is exercised.
    with patch.object(SciCodeBenchmark, "_preflight_skip", return_value=None):
        if check_result is not None:
            with patch("backend.sandbox.safe_executor.check_correctness_scicode", return_value=check_result):
                return asyncio.run(bench.evaluate_sample(sample, {"temperature": 0.0}, "test-model"))
        return asyncio.run(bench.evaluate_sample(sample, {"temperature": 0.0}, "test-model"))


class TestPromptBuilder:
    def test_step1_has_no_previous_code(self):
        prompt = SciCodeBenchmark._build_prompt(SAMPLE_PROBLEM, 1, [])
        assert "PROBLEM DESCRIPTION:" in prompt
        assert "Step one: add two vectors." in prompt
        assert "def add(a, b):" in prompt
        assert "    return out" in prompt
        assert "import numpy as np" in prompt  # dependencies block

    def test_step2_includes_step1_code(self):
        code1 = "def add(a, b):\n    return [x + y for x, y in zip(a, b)]"
        prompt = SciCodeBenchmark._build_prompt(SAMPLE_PROBLEM, 2, [code1])
        assert "Step two: scale the result." in prompt
        assert code1 in prompt

    def test_separator_appears_between_previous_steps(self):
        problem = dict(SAMPLE_PROBLEM)
        problem["sub_steps"] = SAMPLE_PROBLEM["sub_steps"] + [
            {
                "step_number": "99.3",
                "description": "Step three: combine.",
                "background": "",
                "function_header": "def combine(a, b):",
                "test_cases": [],
                "return_line": "    return out",
                "ground_truth": "",
            },
        ]
        prompt = SciCodeBenchmark._build_prompt(problem, 3, ["def add(a, b):\n    return []", "def scale(a, s):\n    return []"])
        assert "------" in prompt

    def test_template_is_multistep(self):
        assert "{problem_steps_str}" in MULTISTEP_TEMPLATE
        assert "{next_step_str}" in MULTISTEP_TEMPLATE


class TestExtractor:
    def test_fenced_python_block(self):
        assert _extract_python_block("Here:\n```python\ndef f():\n    return 1\n```") == "def f():\n    return 1"

    def test_fenced_plain_block(self):
        assert _extract_python_block("```\ndef f():\n    return 1\n```") == "def f():\n    return 1"

    def test_bare_def(self):
        assert _extract_python_block("def f():\n    return 1") == "def f():\n    return 1"

    def test_prose_with_code(self):
        assert _extract_python_block("Let me write it.\nclass Foo:\n    pass").startswith("class Foo")

    def test_no_code(self):
        assert _extract_python_block("no code here") == ""


class TestAggregation:
    def test_tokens_summed_and_first_ttft(self):
        db, client = MagicMock(), MagicMock()
        gens = [_mock_gen("```python\ndef add(a,b):\n    return [1]\n```", ttft=0.1, elapsed=1.0, thinking=5, response_tokens=10, prompt_tokens=100),
                _mock_gen("```python\ndef scale(a,s):\n    return [2]\n```", ttft=9.9, elapsed=3.0, thinking=15, response_tokens=20, prompt_tokens=150)]
        client.generate_completion = AsyncMock(side_effect=gens)
        bench = SciCodeBenchmark(db, client, quick_test=True)
        with patch.object(SciCodeBenchmark, "_preflight_skip", return_value=None), \
             patch("backend.sandbox.safe_executor.check_correctness_scicode",
                   return_value={"steps": [{"step_id": "99.1", "passed": True, "error": None},
                                           {"step_id": "99.2", "passed": True, "error": None}]}):
            result = asyncio.run(bench.evaluate_sample(SAMPLE_PROBLEM, {"temperature": 0.0}, "m"))
        assert result["thinking_tokens"] == 20
        assert result["response_tokens"] == 30
        assert result["prompt_tokens"] == 250
        assert result["elapsed_time"] == 4.0
        assert result["ttft"] == 0.1
        assert result["tps"] == pytest.approx(12.5)  # 50 tokens / 4s


class TestGrading:
    def test_partial_pass(self):
        result = _run(
            SAMPLE_PROBLEM,
            ["```python\ndef add(a,b):\n    return [1]\n```", "```python\ndef scale(a,s):\n    return [2]\n```"],
            check_result={"steps": [{"step_id": "99.1", "passed": True, "error": None},
                                    {"step_id": "99.2", "passed": False, "error": "AssertionError"}]},
        )
        assert result["correct"] is False
        assert result["scoring_details"]["steps_passed"] == 1
        assert result["scoring_details"]["steps_total"] == 2
        assert "1/2 steps failed" == result["error_message"]

    def test_all_pass(self):
        result = _run(
            SAMPLE_PROBLEM,
            ["```python\ndef add(a,b):\n    return [1]\n```", "```python\ndef scale(a,s):\n    return [2]\n```"],
            check_result={"steps": [{"step_id": "99.1", "passed": True, "error": None},
                                    {"step_id": "99.2", "passed": True, "error": None}]},
        )
        assert result["correct"] is True
        assert result["error_message"] is None
        assert result["scoring_details"]["steps_skipped"] == 0

    def test_skipped_steps_excluded_from_totals(self):
        # The official harness skips steps without test cases entirely
        result = _run(
            SAMPLE_PROBLEM,
            ["```python\ndef add(a,b):\n    return [1]\n```", "garbage"],
            check_result={"steps": [{"step_id": "99.1", "passed": True, "error": None},
                                    {"step_id": "99.2", "passed": None, "error": "skipped (no test cases)"}]},
        )
        assert result["correct"] is True
        assert result["scoring_details"]["steps_skipped"] == 1
        assert result["scoring_details"]["steps_total"] == 1

    def test_no_gradeable_steps(self):
        result = _run(
            SAMPLE_PROBLEM,
            ["garbage", "garbage"],
            check_result={"steps": [{"step_id": "99.1", "passed": None},
                                    {"step_id": "99.2", "passed": None}]},
        )
        assert result["correct"] is False
        assert result["error_message"] == "No test cases for this problem"

    def test_empty_step_still_generates_later_steps(self):
        client_calls = []

        async def gen(prompt, model_name=None, params=None):
            client_calls.append(prompt)
            return _mock_gen("```python\ndef step():\n    return 1\n```")

        db, client = MagicMock(), MagicMock()
        client.generate_completion = AsyncMock(side_effect=lambda **kw: _mock_gen("```python\ndef step():\n    return 1\n```"))
        bench = SciCodeBenchmark(db, client, quick_test=True)
        with patch.object(SciCodeBenchmark, "_preflight_skip", return_value=None), \
             patch("backend.sandbox.safe_executor.check_correctness_scicode",
                   return_value={"steps": [{"step_id": s["step_number"], "passed": True, "error": None}
                                           for s in SAMPLE_PROBLEM["sub_steps"]]}):
            result = asyncio.run(bench.evaluate_sample(SAMPLE_PROBLEM, {"temperature": 0.0}, "m"))
        # Both steps were generated even though neither response matters here
        assert client.generate_completion.await_count == 2
        assert result["correct"] is True


class TestReadiness:
    def test_missing_h5_blocks(self, monkeypatch):
        import backend.ops.datasets as ds
        monkeypatch.setitem(ds.DATASETS, "SciCode", (["data/nope_problem.json", "data/nope_h5.h5"], None))
        issues = ds.check_benchmark_readiness("SciCode", quick_test=False)
        blockers = [i for i in issues if i["severity"] == "blocking"]
        assert any("nope_h5" in i["message"] for i in blockers)

    def test_h5_present_no_dataset_blocker(self):
        import backend.ops.datasets as ds
        issues = ds.check_benchmark_readiness("SciCode", quick_test=False)
        dataset_blockers = [i for i in issues if i["kind"] == "dataset"]
        assert dataset_blockers == []


class TestDatasets:
    def test_full_dataset_80_problems_341_steps(self):
        with open("data/scicode_full.json", encoding="utf-8") as f:
            data = json.load(f)
        assert len(data) == 80
        assert sum(len(p["sub_steps"]) for p in data) == 341
        for p in data:
            for s in p["sub_steps"]:
                assert s["step_number"] and s["function_header"]

    def test_mini_dataset_five_small_problems(self):
        with open("data/scicode_mini.json", encoding="utf-8") as f:
            mini = json.load(f)
        assert len(mini) == 5
        assert all(len(p["sub_steps"]) <= 3 for p in mini)

    def test_h5_present_and_magic(self):
        with open("data/scicode_test_data.h5", "rb") as f:
            assert f.read(4) == b"\x89HDF"

    def test_benchmark_loads_full_and_mini(self):
        bench = SciCodeBenchmark(MagicMock(), MagicMock(), quick_test=False)
        assert len(bench.load_dataset()) == 80
        mini = SciCodeBenchmark(MagicMock(), MagicMock(), quick_test=True)
        assert len(mini.load_dataset()) == 5


def _docker_image_ok():
    try:
        r = subprocess.run(["docker", "image", "inspect", "benchmax-sandbox:latest"],
                           capture_output=True, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


@pytest.mark.docker
class TestDockerPath:
    def test_trivial_two_step_problem_passes(self):
        if not _docker_image_ok():
            pytest.skip("benchmax-sandbox image not built")
        from backend.sandbox.safe_executor import check_correctness_scicode
        steps = [
            {"step_id": "0.1", "code": "import numpy as np\ndef add(a, b):\n    return [x + y for x, y in zip(a, b)]",
             "test_cases": ["assert add([1], [2]) == [3]"]},
            {"step_id": "0.2", "code": "import numpy as np\ndef add(a, b):\n    return [x + y for x, y in zip(a, b)]\n\ndef scale(a, s):\n    return [x * s for x in a]",
             "test_cases": ["assert scale([3], 2) == [6]"]},
        ]
        res = check_correctness_scicode("0", "", steps, "data/scicode_test_data.h5", step_timeout=30)
        got = {s["step_id"]: s["passed"] for s in res["steps"]}
        for s in res["steps"]:
            assert "unknown executor" not in (s.get("error") or ""), "benchmax-sandbox image predates the cruxeval/scicode executor — rebuild the image"
        assert got == {"0.1": True, "0.2": True}

    def test_wrong_step_fails(self):
        if not _docker_image_ok():
            pytest.skip("benchmax-sandbox image not built")
        from backend.sandbox.safe_executor import check_correctness_scicode
        steps = [
            {"step_id": "0.1", "code": "def add(a, b):\n    return [0]",
             "test_cases": ["assert add([1], [2]) == [3]"]},
        ]
        res = check_correctness_scicode("0", "", steps, "data/scicode_test_data.h5", step_timeout=30)
        step = res["steps"][0]
        assert "unknown executor" not in (step.get("error") or ""), "benchmax-sandbox image predates the cruxeval/scicode executor — rebuild the image"
        assert step["passed"] is False
