"""Tests for IFBenchBenchmark (held-out instruction-following constraints)."""
import asyncio
import json
from pathlib import Path

from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.benchmarks.ifbench import IFBenchBenchmark
from backend.benchmarks.ifbench_official import instructions_registry
from tests.conftest import GEN_SHAPES, make_gen

ROOT = Path(__file__).resolve().parents[1]

KW_MULTI = {
    "keyword1": "alpha", "keyword2": "beta", "keyword3": "gamma",
    "keyword4": "delta", "keyword5": "epsilon",
}
# alpha×1, beta×2, gamma×3, delta×5, epsilon×7 — the keyword-frequency verifier
# requires exact counts (not >=); a passing response must contain exactly these.
PASS_KW = "alpha beta beta gamma gamma gamma delta delta delta delta delta epsilon epsilon epsilon epsilon epsilon epsilon epsilon"
FAIL_KW = "alpha beta beta gamma gamma gamma delta delta delta delta delta epsilon epsilon"  # missing 4 epsilons
PASS_COMBINED = PASS_KW + " and the end."  # all lowercase, English


def _mock_gen(response="", shape="think"):
    """Production-shaped generation by default; 'plain' for explicit variants."""
    return make_gen(response, shape=shape)


def _run_with_response(response, instruction_id_list, kwargs_list, prompt="Write about it.", shape="think"):
    db, client = MagicMock(), MagicMock()
    client.generate_completion = AsyncMock(return_value=_mock_gen(response, shape=shape))
    bench = IFBenchBenchmark(db, client, quick_test=True)
    sample = {
        "task_id": "ifbench/test",
        "prompt": prompt,
        "instruction_id_list": instruction_id_list,
        "kwargs": kwargs_list,
    }
    return asyncio.run(bench.evaluate_sample(sample, {"temperature": 0.0}, "test-model"))


class TestScoring:
    @pytest.mark.parametrize("shape", GEN_SHAPES)
    def test_passing_response_single_instruction(self, shape):
        result = _run_with_response(
            PASS_KW,
            ["count:keywords_multiple"],
            [KW_MULTI],
            shape=shape,
        )
        assert result["correct"] is True
        assert result["scoring_details"]["strict_correct"] is True
        assert result["scoring_details"]["instruction_accuracy"] == 1.0

    def test_failing_response_single_instruction(self):
        result = _run_with_response(
            FAIL_KW,
            ["count:keywords_multiple"],
            [KW_MULTI],
        )
        assert result["correct"] is False
        assert "count:keywords_multiple" in (result["error_message"] or "")

    def test_two_instructions_one_violated(self):
        # keywords_multiple passes; english_lowercase fails (CAPITALS)
        result = _run_with_response(
            PASS_KW.upper(),
            ["count:keywords_multiple", "change_case:english_lowercase"],
            [KW_MULTI, {}],
        )
        assert result["correct"] is False
        assert "change_case:english_lowercase" in (result["error_message"] or "")
        assert result["scoring_details"]["instruction_accuracy"] == 0.5

    def test_empty_response(self):
        result = _run_with_response(
            "",
            ["count:keywords_multiple"],
            [KW_MULTI],
        )
        assert result["correct"] is False
        assert result["error_message"] == "Empty response"
        assert result["scoring_details"]["empty_response"] is True

    def test_unknown_instruction_id_fails_closed(self):
        result = _run_with_response(
            PASS_KW,
            ["not_a_real:instruction"],
            [{}],
        )
        assert result["correct"] is False
        assert "not_a_real:instruction" in (result["error_message"] or "")

    def test_multi_category_label(self):
        result = _run_with_response(
            PASS_COMBINED,
            ["count:keywords_multiple", "change_case:english_lowercase"],
            [KW_MULTI, {}],
        )
        assert result["scoring_details"]["category"] == "multi"

    def test_single_category_is_instruction_id(self):
        result = _run_with_response(
            PASS_KW,
            ["count:keywords_multiple"],
            [KW_MULTI],
        )
        assert result["scoring_details"]["category"] == "count:keywords_multiple"


class TestDatasets:
    def test_full_dataset_300_rows_resolvable_ids(self):
        with open(ROOT / "data" / "ifbench_full.json", encoding="utf-8") as f:
            data = json.load(f)
        assert len(data) == 300
        for s in data:
            assert s["prompt"], s["task_id"]
            for instr_id in s["instruction_id_list"]:
                assert instr_id in instructions_registry.INSTRUCTION_DICT, instr_id

    def test_mini_dataset_mixed_and_resolvable(self):
        with open(ROOT / "data" / "ifbench_mini.json", encoding="utf-8") as f:
            mini = json.load(f)
        assert len(mini) == 5
        singles = [s for s in mini if len(s["instruction_id_list"]) == 1]
        multis = [s for s in mini if len(s["instruction_id_list"]) > 1]
        assert len(singles) >= 1 and len(multis) >= 1
        for s in mini:
            for instr_id in s["instruction_id_list"]:
                assert instr_id in instructions_registry.INSTRUCTION_DICT, instr_id

    def test_benchmark_loads_full_and_mini(self):
        full = IFBenchBenchmark(MagicMock(), MagicMock(), quick_test=False)
        assert len(full.load_dataset()) == 300
        mini = IFBenchBenchmark(MagicMock(), MagicMock(), quick_test=True)
        assert len(mini.load_dataset()) == 5
