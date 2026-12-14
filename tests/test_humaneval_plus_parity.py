"""HumanEval+ official-protocol parity tests (EvalPlus dataset v0.1.10).

These tests pin the *scoring semantics*, not just dataset shape: expected
outputs recomputed from canonical solutions, tree-sitter sanitization,
official time limits/comparators/oracle, and the requirement that base and
plus suites both pass. A Docker-marked test exercises the production
container path; the 164-task canonical sweep runs host-side with the same
vendored scorer so it works without Docker.

An optional cross-check against the actual upstream EvalPlus grader is
available: set EVALPLUS_OFFICIAL_PATH to an EvalPlus source checkout on Linux
(the official reliability guard requires SIGALRM/setitimer).
"""
import asyncio
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.benchmarks import humaneval_plus_grader as grader
from backend.benchmarks.humaneval_plus import HumanEvalPlusBenchmark

_docker_available: dict = {}


def _image_available() -> bool:
    if "value" not in _docker_available:
        try:
            result = subprocess.run(
                ["docker", "image", "inspect", "benchmax-sandbox:latest"],
                capture_output=True, timeout=10,
            )
            _docker_available["value"] = result.returncode == 0
        except Exception:
            _docker_available["value"] = False
    return _docker_available["value"]


@pytest.fixture(autouse=True)
def _skip_docker_tests(request):
    if request.node.get_closest_marker("docker") and not _image_available():
        pytest.skip("benchmax-sandbox Docker image not built")


def _by_id(rows):
    return {row["task_id"]: row for row in rows}


def _wrong_constant(row):
    return row["canonical_solution"].replace("return ", "return 0 # ", 1)


def _partial_code(row):
    lines = row["canonical_solution"].splitlines()
    return "\n".join(lines[:1]) + "\n" if lines else ""


PROSE_ONLY = (
    "Sure! Here is a Python solution:\n"
    "This function computes the answer using careful reasoning.\n"
    "It handles all edge cases correctly.\n"
)


class TestOfficialDataset:
    def test_dataset_is_upstream_v010_not_hf_snapshot(self):
        rows = grader.load_problems()
        assert len(rows) == grader.EXPECTED_TASKS == 164
        assert {r["task_id"] for r in rows} == {f"HumanEval/{i}" for i in range(164)}
        total = sum(len(r["base_input"]) + len(r["plus_input"]) for r in rows)
        assert total == grader.EXPECTED_TOTAL_INPUTS == 124_253
        for row in rows:
            assert {"base_input", "plus_input", "atol", "contract",
                    "entry_point", "prompt", "canonical_solution"} <= set(row)
            assert "results" not in row

    def test_mini_uses_official_mini_inputs(self):
        rows = grader.load_problems(quick_test=True)
        assert len(rows) == 5
        assert [r["task_id"] for r in rows] == [f"HumanEval/{i}" for i in range(5)]
        assert sum(len(r["base_input"]) + len(r["plus_input"]) for r in rows) == 58

    def test_task32_official_oracle(self):
        row = _by_id(grader.load_problems())["HumanEval/32"]
        assert row["atol"] == 1e-4
        assert len(row["base_input"]) + len(row["plus_input"]) == 888
        assert "0.01" not in row.get("test", "") or row["atol"] == 1e-4

    def test_expected_outputs_recomputed_not_embedded(self):
        row = _by_id(grader.load_problems())["HumanEval/0"]
        oracle = grader.compute_expected(row)
        assert len(oracle["base"]) == len(row["base_input"])
        assert len(oracle["plus"]) == len(row["plus_input"])
        assert len(oracle["base_time"]) == len(row["base_input"])

    def test_official_time_limits(self):
        row = _by_id(grader.load_problems())["HumanEval/1"]
        oracle = grader.compute_expected(row)
        limits = grader.time_limits_for(oracle)
        assert len(limits) == len(row["base_input"]) + len(row["plus_input"])
        assert all(t >= 4.0 for t in limits)
        assert grader.suite_timeout_for(oracle) <= 61.0
        assert grader.suite_timeout_for(oracle, fast_check=False) <= 62.0


class TestSanitizerParity:
    def test_tree_sitter_keeps_reachable_defs_and_imports(self):
        problem = {"prompt": "def double(x):\n", "entry_point": "double"}
        text = (
            "Here is code:\n```python\nimport math\n"
            "def unused():\n    return 1\n"
            "def double(x):\n    return x * 2\n```\nDone."
        )
        code = grader.sanitize_completion(problem, text)
        assert "import math" in code
        assert "def double(x):" in code
        assert "def unused" not in code
        assert "Here is code" not in code

    def test_empty_answer_fails_official_grading(self):
        # Official sanitizer falls back to the longest syntactically valid
        # snippet; with an empty completion that is the bare prompt signature.
        # It cannot pass either suite, and must never count as a skip.
        problem = _by_id(grader.load_problems())["HumanEval/0"]
        verdict = grader.grade_locally(problem, "")
        assert verdict["correct"] is False
        assert verdict["base_status"] != "pass"
        assert verdict["error"] is None


class TestCanonicalPassAtOne:
    @pytest.mark.slow
    @pytest.mark.timeout(1800)
    def test_all_164_canonical_solutions_pass_base_and_plus(self):
        from backend.benchmarks.evalplus_official.eval import TIMEOUT

        verdicts = []
        for row in grader.load_problems():
            verdict = grader.grade_locally(row, row["canonical_solution"])
            # Under machine load a correct solution can hit the per-input time
            # limit. Retry once: this parity check must prove correctness, not
            # the runner's throughput.
            if not verdict["correct"] and TIMEOUT in (
                verdict["base_status"], verdict["plus_status"],
            ):
                verdict = grader.grade_locally(row, row["canonical_solution"])
            verdicts.append((row["task_id"], verdict))
        failures = [
            (task_id, v["base_status"], v["plus_status"], v["error"])
            for task_id, v in verdicts
            if not v["correct"]
        ]
        assert failures == [], f"canonical pass@1 < 1.000: {failures[:10]}"
        assert len(verdicts) == 164
        # official pass@1 estimator at n=1, c=1 → 1.000 for every task
        assert sum(1 for _, v in verdicts if v["correct"]) / len(verdicts) == 1.0


class TestWrongSolutionPanel:
    @pytest.mark.timeout(300)
    @pytest.mark.parametrize("task_id", ["HumanEval/0", "HumanEval/32"])
    @pytest.mark.parametrize(
        "variant",
        ["wrong-constant", "partial", "empty", "prose", "think-wrapped"],
    )
    def test_wrong_solutions_fail(self, task_id, variant):
        row = _by_id(grader.load_problems())[task_id]
        builders = {
            "wrong-constant": _wrong_constant,
            "partial": _partial_code,
            "empty": lambda r: "",
            "prose": lambda r: PROSE_ONLY,
            "think-wrapped": lambda r: (
                "<think>Let me reason step by step.</think>\n" + r["canonical_solution"]
            ),
        }
        verdict = grader.grade_locally(row, builders[variant](row))
        assert verdict["correct"] is False
        assert verdict["base_status"] != "pass"

    def test_answer_text_think_wrapped_canonical_is_graded_from_answer(self):
        """A reasoning model's think block must not be graded as code."""
        from backend.benchmarks.scoring import answer_text

        answer, no_answer = answer_text({
            "raw_response": "<think>reasoning only</think>\n    return 4\n",
            "answer_content": "    return 4\n",
        })
        assert no_answer is False
        assert "<think>" not in answer


class TestDockerProductionPath:
    @pytest.mark.docker
    @pytest.mark.timeout(300)
    def test_canonical_and_wrong_grade_through_container(self):
        rows = _by_id(grader.load_problems())
        for task_id in ("HumanEval/0", "HumanEval/32"):
            row = rows[task_id]
            good = grader.grade_in_docker(row, row["canonical_solution"])
            assert good["correct"] is True
            assert good["backend"] == "vendored-docker"
            assert good["base_status"] == "pass" and good["plus_status"] == "pass"
            bad = grader.grade_in_docker(row, _wrong_constant(row))
            assert bad["correct"] is False

    @pytest.mark.docker
    def test_base_humaneval_container_path_still_works(self):
        from backend.sandbox.safe_executor import check_correctness_humaneval

        result = check_correctness_humaneval(
            entry_point="has_close_elements",
            prompt="from typing import List\n\ndef has_close_elements(numbers: List[float], threshold: float) -> bool:\n",
            completion="    for i in range(len(numbers)):\n"
                       "        for j in range(i + 1, len(numbers)):\n"
                       "            if abs(numbers[i] - numbers[j]) < threshold:\n"
                       "                return True\n    return False\n",
            test_suite="from typing import List\n"
                       "def check(candidate):\n"
                       "    assert candidate([1.0, 2.0, 3.0], 0.5) is False\n"
                       "    assert candidate([1.0, 2.8, 3.0], 0.3) is True\n",
            timeout=10.0,
        )
        assert result["passed"] is True


class TestOfficialProtocolFlag:
    def test_greedy_only(self):
        bench = HumanEvalPlusBenchmark(MagicMock(), MagicMock())
        assert bench._official_protocol({"temperature": 0.0}) is True
        assert bench._official_protocol({"temperature": 0.7}) is False
        assert bench._official_protocol({}, skipped=True) is False
        assert bench._official_protocol({"temperature": "not-a-number"}) is False

    def test_evaluate_sample_reports_protocol_flag(self):
        bench = HumanEvalPlusBenchmark(MagicMock(), MagicMock())
        bench._generate = AsyncMock(return_value={
            "raw_response": "def double(x):\n    return x * 2\n",
            "answer_content": "def double(x):\n    return x * 2\n",
            "thinking_content": "",
        })
        verdict = {
            "correct": True, "base_status": "pass", "plus_status": "pass",
            "base_failed": 0, "plus_failed": 0, "base_inputs": 4, "plus_inputs": 83,
            "atol": 0, "min_time_limit": 4.0, "gt_time_limit_factor": 4.0,
            "suite_timeout": 62.0, "dataset_hash": "abc", "backend": "vendored-docker",
            "sanitized_code": "def double(x):\n    return x * 2", "error": None,
        }
        with patch("backend.benchmarks.humaneval_plus.grade", return_value=verdict):
            result = asyncio.run(bench.evaluate_sample(
                {"prompt": "def double(x):\n", "task_id": "HumanEval/0"},
                {"temperature": 0.7}, "model",
            ))
        assert result["correct"] is True
        assert result["scoring_details"]["official_protocol"] is False
        assert "temperature != 0" in result["scoring_details"]["official_protocol_reason"]


class TestUpstreamCrossCheck:
    @pytest.mark.skipif(sys.platform != "linux", reason="official EvalPlus grader is POSIX-only")
    @pytest.mark.timeout(600)
    def test_matches_official_check_correctness(self):
        official_path = os.environ.get("EVALPLUS_OFFICIAL_PATH")
        if not official_path or not Path(official_path).is_dir():
            pytest.skip("set EVALPLUS_OFFICIAL_PATH to an EvalPlus checkout to cross-check")
        sys.path.insert(0, official_path)
        from evalplus.eval import untrusted_check as official_check  # noqa: PLC0415
        from evalplus.gen.util import trusted_exec  # noqa: PLC0415

        rows = _by_id(grader.load_problems())
        for task_id in ("HumanEval/0", "HumanEval/1", "HumanEval/2", "HumanEval/28",
                        "HumanEval/32", "HumanEval/50", "HumanEval/100",
                        "HumanEval/120", "HumanEval/140", "HumanEval/163"):
            row = rows[task_id]
            for completion in (row["canonical_solution"], _wrong_constant(row), ""):
                code = row["prompt"] + completion
                oracle_code = row["prompt"] + row["canonical_solution"]
                expected = {}
                for key in ("base", "plus"):
                    out, times = trusted_exec(
                        oracle_code, row[f"{key}_input"], row["entry_point"], record_time=True
                    )
                    expected[key], expected[f"{key}_time"] = out, times
                official = []
                for key in ("base", "plus"):
                    status, _ = official_check(
                        "humaneval", code, row[f"{key}_input"], row["entry_point"],
                        expected=expected[key], atol=row["atol"],
                        ref_time=expected[f"{key}_time"], fast_check=True,
                        min_time_limit=4.0, gt_time_limit_factor=4.0,
                    )
                    official.append(status)
                ours = grader.grade_locally(row, completion)
                assert (ours["base_status"], ours["plus_status"]) == tuple(official)
