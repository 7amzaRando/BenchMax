"""Tests for ZebraLogicBenchmark (official prompt, parsing and cell grading)."""
import asyncio
import json

import pytest
from unittest.mock import AsyncMock, MagicMock

from backend.benchmarks.zebralogic import (
    ZebraLogicBenchmark,
    _last_balanced_json,
    _official_extract_json,
    _ordered_candidates,
    _parse_fallback,
    _parse_json,
    _parse_official,
    build_official_prompt,
    compare_solution,
    solution_table,
    upgrade_prompt,
)
from tests.conftest import GEN_SHAPES, make_gen

SAMPLE_SOLUTION = {
    "header": ["House", "Name", "Color"],
    "rows": [
        ["1", "Bob", "red"],
        ["2", "Alice", "blue"],
    ],
}


def _solution_dict(solution=None):
    sol = solution or SAMPLE_SOLUTION
    return {
        f"House {i+1}": {sol["header"][j]: sol["rows"][i][j] for j in range(1, len(sol["header"]))}
        for i in range(len(sol["rows"]))
    }


def _official_json(solution=None):
    return json.dumps({"reasoning": "because", "solution": _solution_dict(solution)})


def _grid_json(solution=None, header=None, rows=None):
    return json.dumps({
        "header": header if header is not None else (solution or SAMPLE_SOLUTION)["header"],
        "rows": rows if rows is not None else (solution or SAMPLE_SOLUTION)["rows"],
    })


def _mock_gen(response="", shape="plain"):
    """Legacy plain shape by default; shape='think' exercises the reasoning path."""
    return make_gen(response, shape=shape)


def _eval_answer(response, solution=None, sample_extra=None, shape="plain"):
    db, client = MagicMock(), MagicMock()
    client.generate_completion = AsyncMock(return_value=_mock_gen(response, shape=shape))
    bench = ZebraLogicBenchmark(db, client, quick_test=True)
    sample = {
        "task_id": "zebralogic/test-1",
        "prompt": "Solve it.",
        "size": "2*3",
        "category": "2x3",
        "solution": solution or SAMPLE_SOLUTION,
        "puzzle_id": "test-1",
    }
    sample.update(sample_extra or {})
    return asyncio.run(bench.evaluate_sample(sample, {"temperature": 0.0}, "test-model"))


class TestPrompt:
    def test_build_official_prompt_has_example_and_template(self):
        prompt = build_official_prompt("There are 2 houses.", SAMPLE_SOLUTION)
        assert "# Example Puzzle" in prompt
        assert "There are 2 houses." in prompt
        assert '"solution"' in prompt
        assert '"House 1"' in prompt and '"House 2"' in prompt
        assert '"Name": "___"' in prompt

    def test_upgrade_legacy_prompt(self):
        stored = (
            "There are 2 houses.\n\n"
            f"{SAMPLE_SOLUTION['header']}\n"
            "Solve the puzzle. Output ONLY a JSON object with this exact shape:\n"
            '{"header": ["House", "Name", ...], "rows": [["1", ...], ["2", ...], ...]}'
        )
        upgraded = upgrade_prompt(stored, SAMPLE_SOLUTION)
        assert "# Example Puzzle" in upgraded
        assert "There are 2 houses." in upgraded
        assert "Output ONLY a JSON object" not in upgraded
        assert '"House 2"' in upgraded

    def test_already_official_prompt_unchanged(self):
        official = build_official_prompt("puzzle text", SAMPLE_SOLUTION)
        assert upgrade_prompt(official, SAMPLE_SOLUTION) == official

    def test_unknown_prompt_unchanged(self):
        assert upgrade_prompt("custom prompt", SAMPLE_SOLUTION) == "custom prompt"


class TestExtractJson:
    def test_fenced_block_available(self):
        text = 'prose {"header": [], "rows": []} more```json\n{"header": ["A"], "rows": [["1"]]}\n```'
        spans = _ordered_candidates(text)
        assert json.loads(spans[-1])["header"] == ["A"]

    def test_bare_json(self):
        spans = _ordered_candidates('{"header": ["House"], "rows": [["1"]]}')
        assert len(spans) == 1

    def test_prose_before_and_after(self):
        spans = _ordered_candidates('Let me think. {"header": ["House"], "rows": [["1"]]} Done!')
        assert json.loads(spans[-1])["rows"] == [["1"]]

    def test_no_json_at_all(self):
        assert _ordered_candidates("no braces here") == []

    def test_truncated_json_fails_closed(self):
        spans = _ordered_candidates('{"header": ["House"], "rows": [["1"')
        # Brace counter never balances → no candidate
        assert spans == []

    def test_last_balanced_ignores_braces_in_strings(self):
        text = '{"header": ["H"], "rows": [["{not a brace}"]]} trailing'
        candidate = _last_balanced_json(text)
        assert json.loads(candidate)["rows"] == [["{not a brace}"]]

    def test_single_quotes_retried(self):
        candidate = _ordered_candidates("{'header': ['House'], 'rows': [['1']]}")[-1]
        result, err = _parse_json(candidate)
        assert err is None
        assert result["header"] == ["House"]


class TestOfficialParser:
    def test_last_complete_object_wins(self):
        text = 'scratch {"a": 1} then {"reasoning": "r", "solution": {"House 1": {"Name": "Bob"}}}'
        solution, err = _parse_official(text)
        assert err is None
        assert solution == {"House 1": {"Name": "Bob"}}

    def test_no_json(self):
        solution, err = _parse_official("no braces here")
        assert solution is None
        assert "No complete JSON" in err

    def test_missing_solution_key(self):
        solution, err = _parse_official('{"reasoning": "r"}')
        assert solution is None
        assert "'solution'" in err

    def test_solution_not_a_dict(self):
        solution, err = _parse_official('{"solution": [1, 2]}')
        assert solution is None
        assert "Malformed" in err

    def test_official_parser_is_not_string_aware(self):
        # Upstream counts braces inside strings; document the quirk and the
        # diagnostic fallback that still understands the answer.
        text = '{"solution": {"House 1": {"Name": "A } B"}}}'
        assert _official_extract_json(text) is None
        fallback, kind = _parse_fallback(text)
        assert kind == "fallback_solution"
        assert fallback["House 1"]["Name"] == "A } B"


class TestCompareSolution:
    def test_exact_match(self):
        matched, total, rows_ok, total_rows = compare_solution(
            _solution_dict(), SAMPLE_SOLUTION)
        assert (matched, total, rows_ok, total_rows) == (4, 4, 2, 2)

    def test_one_wrong_cell(self):
        predicted = _solution_dict()
        predicted["House 1"]["Color"] = "green"
        matched, total, rows_ok, _ = compare_solution(predicted, SAMPLE_SOLUTION)
        assert matched == total - 1
        assert rows_ok == 1

    def test_missing_column_does_not_raise(self):
        predicted = {"House 1": {"Name": "Bob"}, "House 2": {"Name": "Alice"}}
        matched, total, _, _ = compare_solution(predicted, SAMPLE_SOLUTION)
        assert total == 4
        assert matched == 2

    def test_extra_house_ignored(self):
        predicted = _solution_dict()
        predicted["House 3"] = {"Name": "Carol", "Color": "green"}
        matched, total, _, total_rows = compare_solution(predicted, SAMPLE_SOLUTION)
        assert matched == total == 4
        assert total_rows == 2

    def test_list_cell_uses_first_element(self):
        predicted = _solution_dict()
        predicted["House 1"]["Name"] = ["Bob", "Robert"]
        matched, total, _, _ = compare_solution(predicted, SAMPLE_SOLUTION)
        assert matched == total

    def test_case_and_whitespace(self):
        predicted = {
            "House 1": {"Name": " BOB ", "Color": "RED"},
            "House 2": {"Name": "alice", "Color": "Blue"},
        }
        matched, total, _, _ = compare_solution(predicted, SAMPLE_SOLUTION)
        assert matched == total

    def test_empty_cell_not_counted(self):
        predicted = _solution_dict()
        predicted["House 1"]["Color"] = ""
        matched, total, _, _ = compare_solution(predicted, SAMPLE_SOLUTION)
        assert matched == total - 1

    def test_solution_table_requires_house_column(self):
        assert solution_table({"header": ["Name"], "rows": [["Bob"]]}) == {}


class TestEvaluateSample:
    @pytest.mark.parametrize("shape", GEN_SHAPES)
    def test_exact_solution_correct(self, shape):
        result = _eval_answer(_official_json(), shape=shape)
        assert result["correct"] is True
        assert result["scoring_details"]["cell_accuracy"] == 1.0
        assert result["scoring_details"]["row_accuracy"] == 1.0
        assert result["scoring_details"]["parser"] == "official"
        assert result["scoring_details"]["category"] == "2x3"

    def test_one_wrong_cell_not_correct_but_partial_accuracy(self):
        predicted = _solution_dict()
        predicted["House 1"]["Color"] = "green"
        result = _eval_answer(json.dumps({"solution": predicted}))
        assert result["correct"] is False
        assert 0.0 < result["scoring_details"]["cell_accuracy"] < 1.0

    def test_empty_response(self):
        result = _eval_answer("")
        assert result["correct"] is False
        assert result["error_message"] == "Empty response"

    def test_malformed_json_fails_closed(self):
        result = _eval_answer("{not json at all")
        assert result["correct"] is False
        assert result["error_message"]

    def test_legacy_grid_is_diagnostic_only(self):
        result = _eval_answer(_grid_json())
        assert result["correct"] is False
        assert result["scoring_details"]["parser"] == "none"
        assert result["scoring_details"]["fallback_parser"] == "fallback_grid"
        assert result["scoring_details"]["fallback_cell_accuracy"] == 1.0

    def test_never_raises_on_garbage(self):
        result = _eval_answer('```json\n{"solution": 42}\n```')
        assert result["correct"] is False


class TestDatasets:
    def test_mini_dataset_five_rows_one_per_bucket(self):
        from backend.config import DATASETS
        assert "ZebraLogic" in DATASETS
        with open("data/zebralogic_mini.json", encoding="utf-8") as f:
            mini = json.load(f)
        assert len(mini) == 5
        sizes = {s["size"] for s in mini}
        assert sizes == {"2*2", "3*3", "4*4", "5*5", "6*6"}

    def test_full_dataset_1000_rows_no_masked_cells(self):
        with open("data/zebralogic_full.json", encoding="utf-8") as f:
            full = json.load(f)
        assert len(full) == 1000
        for s in full:
            for row in s["solution"]["rows"]:
                for cell in row:
                    assert cell != "___"

    def test_ground_truth_scores_100_percent(self):
        """Feed each puzzle's own solution back through the official scorer."""
        with open("data/zebralogic_full.json", encoding="utf-8") as f:
            data = json.load(f)
        for s in data:
            matched, total, _, _ = compare_solution(
                solution_table(s["solution"]), s["solution"])
            assert matched == total

    def test_mini_loads_through_benchmark_with_official_prompt(self):
        bench = ZebraLogicBenchmark(MagicMock(), MagicMock(), quick_test=True)
        ds = bench.load_dataset()
        assert len(ds) == 5
        for sample in ds:
            assert sample["prompt"].lstrip().startswith("# Example Puzzle")
            assert '"solution"' in sample["prompt"]
