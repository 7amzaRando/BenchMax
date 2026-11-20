"""Tests for ZebraLogicBenchmark (grid-parsing + structural grid grading)."""
import asyncio
import json

import pytest
from unittest.mock import AsyncMock, MagicMock

from backend.benchmarks.zebralogic import (
    ZebraLogicBenchmark,
    _extract_json,
    _last_balanced_json,
    _normalize_cell,
    compare_grid,
)

SAMPLE_SOLUTION = {
    "header": ["House", "Name", "Color"],
    "rows": [
        ["1", "Bob", "red"],
        ["2", "Alice", "blue"],
    ],
}


def _grid_json(solution=None, header=None, rows=None):
    return json.dumps({
        "header": header if header is not None else (solution or SAMPLE_SOLUTION)["header"],
        "rows": rows if rows is not None else (solution or SAMPLE_SOLUTION)["rows"],
    })


def _mock_gen(response=""):
    return {
        "model_name": "test",
        "raw_response": response,
        "thinking_content": "",
        "answer_content": response,
        "elapsed_time": 1.0,
        "ttft": 0.2,
        "tps": 50.0,
        "prompt_tokens": 100,
        "response_tokens": 20,
        "thinking_tokens": 0,
        "stream_timed_out": False,
    }


def _eval_answer(response, solution=None, sample_extra=None):
    db, client = MagicMock(), MagicMock()
    client.generate_completion = AsyncMock(return_value=_mock_gen(response))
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


class TestExtractJson:
    def test_fenced_block_preferred(self):
        text = 'prose {"header": [], "rows": []} more```json\n{"header": ["A"], "rows": [["1"]]}\n```'
        candidate, err = _extract_json(text)
        assert err is None
        assert json.loads(candidate)["header"] == ["A"]

    def test_bare_json(self):
        text = '{"header": ["House"], "rows": [["1"]]}'
        candidate, err = _extract_json(text)
        assert err is None

    def test_prose_before_and_after(self):
        text = 'Let me think. {"header": ["House"], "rows": [["1"]]} Done!'
        candidate, err = _extract_json(text)
        assert err is None
        assert json.loads(candidate)["rows"] == [["1"]]

    def test_no_json_at_all(self):
        candidate, err = _extract_json("no braces here")
        assert candidate is None
        assert err is not None

    def test_truncated_json_fails_closed(self):
        candidate, err = _extract_json('{"header": ["House"], "rows": [["1"')
        # Brace counter never balances → no candidate
        assert candidate is None
        assert err is not None

    def test_last_balanced_ignores_braces_in_strings(self):
        text = '{"header": ["H"], "rows": [["{not a brace}"]]} trailing'
        candidate = _last_balanced_json(text)
        assert json.loads(candidate)["rows"] == [["{not a brace}"]]

    def test_single_quotes_retried(self):
        from backend.benchmarks.zebralogic import _parse_json
        candidate, err = _extract_json("{'header': ['House'], 'rows': [['1']]}")
        assert err is None
        result, err = _parse_json(candidate)
        assert result["header"] == ["House"]


class TestCompareGrid:
    def test_exact_match(self):
        parsed = {"header": SAMPLE_SOLUTION["header"], "rows": [list(r) for r in SAMPLE_SOLUTION["rows"]]}
        matched, total, rows_ok, total_rows = compare_grid(parsed, SAMPLE_SOLUTION)
        assert (matched, total, rows_ok, total_rows) == (6, 6, 2, 2)

    def test_one_wrong_cell(self):
        rows = [list(r) for r in SAMPLE_SOLUTION["rows"]]
        rows[0][2] = "green"
        parsed = {"header": SAMPLE_SOLUTION["header"], "rows": rows}
        matched, total, rows_ok, _ = compare_grid(parsed, SAMPLE_SOLUTION)
        assert matched == total - 1
        assert rows_ok == 1

    def test_header_reorder_still_scores(self):
        parsed = {
            "header": ["Color", "House", "Name"],
            "rows": [["red", "1", "Bob"], ["blue", "2", "Alice"]],
        }
        matched, total, _, _ = compare_grid(parsed, SAMPLE_SOLUTION)
        assert matched == total

    def test_header_case_insensitive_and_trimmed(self):
        parsed = {
            "header": [" HOUSE ", "name", "COLOR"],
            "rows": [["1", "BOB", "Red"], ["2", "Alice", "blue"]],
        }
        matched, total, _, _ = compare_grid(parsed, SAMPLE_SOLUTION)
        assert matched == total

    def test_missing_column_raises(self):
        parsed = {"header": ["House", "Name"], "rows": [["1", "Bob"], ["2", "Alice"]]}
        with pytest.raises(ValueError, match="Missing columns"):
            compare_grid(parsed, SAMPLE_SOLUTION)

    def test_row_order_mismatch_fails(self):
        parsed = {
            "header": SAMPLE_SOLUTION["header"],
            "rows": [list(SAMPLE_SOLUTION["rows"][1]), list(SAMPLE_SOLUTION["rows"][0])],
        }
        matched, total, _, _ = compare_grid(parsed, SAMPLE_SOLUTION)
        assert matched < total

    def test_cell_normalization(self):
        assert _normalize_cell(" Bob ") == "bob"
        assert _normalize_cell("5") == "5"
        assert _normalize_cell(5) == "5"
        assert _normalize_cell("Mr.  Smith") == "mr. smith".rstrip(".")
        assert _normalize_cell("trail.") == "trail"


class TestEvaluateSample:
    def test_exact_grid_correct(self):
        result = _eval_answer(_grid_json())
        assert result["correct"] is True
        assert result["scoring_details"]["cell_accuracy"] == 1.0
        assert result["scoring_details"]["row_accuracy"] == 1.0
        assert result["scoring_details"]["category"] == "2x3"

    def test_one_wrong_cell_not_correct_but_partial_accuracy(self):
        rows = [list(r) for r in SAMPLE_SOLUTION["rows"]]
        rows[0][2] = "green"
        result = _eval_answer(_grid_json(rows=rows))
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

    def test_never_raises_on_garbage(self):
        result = _eval_answer("```json\n{\"header\": 42}\n```")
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
        """Feed each puzzle's own solution back through the scorer."""
        with open("data/zebralogic_full.json", encoding="utf-8") as f:
            data = json.load(f)
        for s in data:
            matched, total, _, _ = compare_grid(s["solution"], s["solution"])
            assert matched == total

    def test_mini_loads_through_benchmark(self):
        bench = ZebraLogicBenchmark(MagicMock(), MagicMock(), quick_test=True)
        ds = bench.load_dataset()
        assert len(ds) == 5
