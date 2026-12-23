"""Tests for MAST SCT (official parser/scorer port + benchmark wiring)."""
import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.conftest import GEN_SHAPES, make_gen

FULL_PATH = Path(__file__).resolve().parents[1] / "data" / "mast_sct_full.json"

DIST = [0.0, 0.4, 0.8, 1.0, 0.2]  # expert weights for ratings -2..+2


def _run(coro):
    return asyncio.run(coro)


def _bench(quick_test=True):
    from backend.benchmarks.mast_sct import MastSctBenchmark
    return MastSctBenchmark(MagicMock(), MagicMock(), quick_test=quick_test)


def _client(answer, shape="think", thinking=None):
    client = MagicMock()
    client.generate_completion = AsyncMock(
        return_value=make_gen(answer, shape=shape, thinking=thinking))
    return client


class TestParseResponse:
    @pytest.mark.parametrize("text,expected", [
        ('{"Rating": 1, "Rationale": "x"}', 1),
        ('{"Rating": "1"}', 1),
        ("Rating: -1", -1),
        ("Rating: \u22122", -2),          # unicode minus
        ("Rating: +2", 2),
        ("Rating: 0", 0),
        ("Reasoning...\nRating: 2", 2),
        ('{"Rating": 5}', None),
        ("No rating here", None),
        ("", None),
    ])
    def test_parse(self, text, expected):
        from backend.benchmarks.mast_sct import parse_response
        assert parse_response(text) == expected


class TestItemScore:
    @pytest.mark.parametrize("rating,expected,in_set", [
        (2, 0.2, True),
        (1, 1.0, True),
        (0, 0.8, True),
        (-1, 0.4, True),
        (-2, 0.0, False),
    ])
    def test_normalized_score(self, rating, expected, in_set):
        from backend.benchmarks.mast_sct import score_single_response
        result = score_single_response(DIST, rating)
        assert result["normalized_score"] == pytest.approx(expected)
        assert result["in_expert_set"] is in_set

    def test_modal_rating(self):
        from backend.benchmarks.mast_sct import unique_modal_expert_rating
        assert unique_modal_expert_rating(DIST) == 1
        assert unique_modal_expert_rating([0.5, 0.0, 0.5, 0.0, 0.0]) is None

    def test_confidence_indicators(self):
        from backend.benchmarks.mast_sct import confidence_error_indicators
        assert confidence_error_indicators(1, 2) == {"overconfidence_rate": 1.0}
        assert confidence_error_indicators(2, 1) == {"underconfidence_rate": 1.0}
        assert confidence_error_indicators(0, 1) == {"distractor_susceptibility": 1.0}
        assert confidence_error_indicators(1, 1) == {"overconfidence_rate": 0.0}
        assert confidence_error_indicators(None, 1) == {}

    def test_bootstrap_ci(self):
        from backend.benchmarks.mast_sct import bootstrap_ci
        result = bootstrap_ci([1.0, 1.0, 1.0, 1.0])
        assert result["n"] == 4
        assert result["mean"] == 1.0
        assert result["ci"] == 0.0
        empty = bootstrap_ci([])
        assert empty["mean"] is None


class TestEvaluate:
    def _sample(self):
        return {
            "task_id": "sct/1", "item_id": "1",
            "scenario": "A patient presents with chest pain.",
            "hypothesis": "If you were thinking of: ordering an ECG",
            "new_information": "And then you find: the ECG is normal.",
            "source": "Adelaide SCT", "source_short": "adelaide",
            "expert_distribution": DIST,
        }

    @pytest.mark.parametrize("gen_shape", GEN_SHAPES)
    def test_modal_answer(self, gen_shape):
        bench = _bench()
        bench.client = _client("Rating: 1", shape=gen_shape)
        result = _run(bench.evaluate_sample(
            self._sample(), {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert result["correct"] is True
        assert result["scoring_details"]["sct_score"] == pytest.approx(1.0)
        assert result["scoring_details"]["parsed_rating"] == 1

    def test_non_modal_but_in_expert_set(self):
        bench = _bench()
        bench.client = _client("Rating: 0")
        result = _run(bench.evaluate_sample(
            self._sample(), {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert result["correct"] is True
        assert result["scoring_details"]["sct_score"] == pytest.approx(0.8)

    def test_outside_expert_set(self):
        bench = _bench()
        bench.client = _client("Rating: -2")
        result = _run(bench.evaluate_sample(
            self._sample(), {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert result["correct"] is False
        assert result["scoring_details"]["sct_score"] == 0.0

    def test_unparseable(self):
        bench = _bench()
        bench.client = _client("I think this raises the likelihood.")
        result = _run(bench.evaluate_sample(
            self._sample(), {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert result["correct"] is False
        assert "No valid SCT rating" in result["error_message"]

    @pytest.mark.parametrize("gen_shape", GEN_SHAPES)
    def test_empty_answer(self, gen_shape):
        bench = _bench()
        bench.client = _client("", shape=gen_shape)
        result = _run(bench.evaluate_sample(
            self._sample(), {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert result["correct"] is False
        assert result["scoring_details"]["no_answer"] is True

    def test_think_block_is_not_scored(self):
        """A rating in the reasoning must not override the final answer."""
        bench = _bench()
        bench.client = _client("Rating: 2", thinking="Maybe Rating: -2 is right?")
        result = _run(bench.evaluate_sample(
            self._sample(), {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert result["scoring_details"]["parsed_rating"] == 2


class TestDataset:
    @pytest.mark.skipif(not FULL_PATH.exists(), reason="full MAST SCT dataset not installed")
    def test_full_has_174_items(self):
        data = _bench(quick_test=False).load_dataset()
        assert len(data) == 174
        assert all(len(item["expert_distribution"]) == 5 for item in data)
        assert {item["source"] for item in data} == {"Adelaide SCT", "Open Medical SCT"}

    def test_mini_has_5_items(self):
        data = _bench().load_dataset()
        assert len(data) == 5
        assert len({item["task_id"] for item in data}) == 5

    def test_prompt_matches_official_default(self):
        from backend.benchmarks.mast_sct import build_prompt
        prompt = build_prompt({"scenario": "S", "hypothesis": "H", "new_information": "N"})
        assert "# Script Concordance Testing" in prompt
        assert "## Scenario\n\nS" in prompt
        assert "## Hypothesis\n\nH" in prompt
        assert "## Additional Information\n\nN" in prompt
        # Default MAST config (reason=False) drops the explanation requirement.
        assert "brief explanation" not in prompt


class TestFinalizeMetrics:
    def test_aggregates_official_metric_into_run_meta(self):
        from backend.benchmarks.mast_sct import MastSctBenchmark
        from backend.database import get_db, Result, Run

        with get_db() as db:
            run = Run(model_name="test-model", benchmark_name="MAST SCT",
                      status="COMPLETED", total_samples=2, current_index=2)
            db.add(run)
            db.commit()
            db.refresh(run)
            db.add_all([
                Result(run_id=run.id, task_id="sct/1", correct=True,
                       scoring_details=json.dumps(
                           {"sct_score": 1.0, "in_expert_set": True, "category": "adelaide"})),
                Result(run_id=run.id, task_id="sct/2", correct=True,
                       scoring_details=json.dumps(
                           {"sct_score": 0.5, "in_expert_set": True, "category": "adelaide"})),
                Result(run_id=run.id, task_id="sct/3", correct=False,
                       scoring_details=json.dumps(
                           {"sct_score": None, "in_expert_set": False, "category": "open_medical"})),
            ])
            db.commit()

            bench = MastSctBenchmark(db, MagicMock())
            bench.finalize_metrics(run.id)
            db.refresh(run)
            metrics = run.get_meta()["_mast_sct_metrics"]

        assert metrics["sct_score"] == pytest.approx(0.75)
        assert metrics["pct_in_expert_set"] == pytest.approx(1.0)
        assert metrics["scored"] == 2
        assert metrics["parse_errors"] == 1
        assert metrics["by_source"] == {"adelaide": 0.75}
        assert metrics["complete"] is True

class TestOutOfExpertSetMessage:
    def test_names_the_failure(self):
        from backend.benchmarks.mast_sct import MastSctBenchmark
        bench = MastSctBenchmark(MagicMock(), _client("Rating: -2"))
        sample = {"task_id": "sct/t", "scenario": "S", "hypothesis": "H",
                  "new_information": "N", "expert_distribution": DIST}
        res = _run(bench.evaluate_sample(sample, {"temperature": 0.0}, "m"))
        assert res["correct"] is False
        assert "not in expert set" in (res["error_message"] or "")
