"""Regression tests for the reasoning-model think-block scoring bug (runs 67 & 68).

Benchmarks routed through score_sample() used to score the raw response,
which wraps reasoning in <think>...</think>. The thinking analyzed every
option, so MCQ hedging fired ("Multiple distinct options given"), exact
matches were found in prose before the answer, and constraint word counts
were measured across the whole think block — the model answered correctly
but was marked incorrect (or, conversely, the grader credited a wrong
answer because the expected value appeared in the thinking).
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.benchmarks.scoring import answer_text, score_sample, NO_ANSWER_ERROR
from tests.conftest import GEN_SHAPES, make_gen


def _reasoning_gen(thinking: str, answer: str) -> dict:
    raw = f"<think>\n{thinking}\n</think>\n\n{answer}"
    return {
        "model_name": "test-model",
        "raw_response": raw,
        "thinking_content": thinking,
        "answer_content": answer,
        "elapsed_time": 1.5,
        "ttft": 0.3,
        "tps": 50.0,
        "prompt_tokens": 100,
        "response_tokens": 200,
        "thinking_tokens": 180,
        "answer_tokens": 20,
        "stream_timed_out": False,
    }


class TestAnswerText:
    def test_strips_think_block(self):
        gen = _reasoning_gen("A: wrong\nB: right\nC: wrong", "B")
        assert answer_text(gen) == ("B", False)

    def test_unclosed_think_is_cut_off(self):
        raw = "<think>\nreasoning that never finished"
        gen = _reasoning_gen("", "")  # replaced below — answer empty
        gen = {**gen, "raw_response": raw, "answer_content": "", "thinking_content": "reasoning that never finished"}
        assert answer_text(gen) == ("", True)

    def test_empty_answer_after_think_is_cut_off(self):
        gen = _reasoning_gen("long reasoning", "")
        gen = {**gen, "raw_response": "<think>\nlong reasoning\n</think>\n\n", "answer_content": ""}
        assert answer_text(gen) == ("", True)

    def test_plain_output_passthrough(self):
        gen = {"raw_response": "The answer is B", "answer_content": "The answer is B"}
        assert answer_text(gen) == ("The answer is B", False)

    def test_raw_fallback_when_answer_missing(self):
        gen = {"raw_response": "<think>\nt\n</think>\n\nplain answer", "answer_content": ""}
        assert answer_text(gen) == ("plain answer", False)

    def test_mid_text_tag_mention_graded_as_plain_text(self):
        # "<think>" mentioned mid-prose is not a reasoning block; the answer
        # must be graded, not dropped as NO_ANSWER.
        raw = "Models use <think> tags to hold reasoning. The answer is B."
        gen = {"raw_response": raw, "answer_content": "", "thinking_content": ""}
        assert answer_text(gen) == (raw, False)

    def test_leading_unclosed_tag_is_cut_off(self):
        raw = "<think>reasoning that was cut off"
        gen = {"raw_response": raw, "answer_content": "", "thinking_content": ""}
        assert answer_text(gen) == ("", True)

    def test_literal_tags_answer_survives(self):
        # The exact gen shape produced when LM Studio streams raw tag output:
        # empty answer_content, tags in raw. The fallback recovers the answer.
        raw = "<think>\nwork through it\n</think>\nAnswer: B"
        gen = {"raw_response": raw, "answer_content": "", "thinking_content": ""}
        assert answer_text(gen) == ("Answer: B", False)

    def test_leading_tags_case_insensitive(self):
        raw = "<THINK>reasoning</THINK>answer text"
        gen = {"raw_response": raw, "answer_content": "", "thinking_content": ""}
        assert answer_text(gen) == ("answer text", False)


class TestThinkPollutionRegression:
    """score_sample on the raw reasoning text fails; on the answer it passes."""

    SAMPLE = {
        "type": "mcq",
        "answer": "C",
        "prompt": "Q?\nA. x\nB. y\nC. z\nD. w\nE. v\nF. u",
    }
    THINK = (
        "Let me analyze:\n"
        "A. incorrect because x\nB. no\nC. wait, maybe\nD. hmm\nE. doubt it\nF. nah\n"
        "The answer is C."
    )

    def test_raw_text_false_negative(self):
        gen = _reasoning_gen(self.THINK, "**C**")
        ok, err = score_sample(gen["raw_response"], self.SAMPLE)
        assert ok is False  # hedging fires on the option analysis in the think block
        assert "Multiple" in err

    def test_answer_text_passes(self):
        gen = _reasoning_gen(self.THINK, "**C**")
        resp, no_answer = answer_text(gen)
        assert not no_answer
        ok, err = score_sample(resp, self.SAMPLE)
        assert ok is True

    def test_multi_select_uses_answer_only(self):
        sample = {"type": "mcq_multi", "answers": ["A", "D"],
                  "prompt": "Pick all\nA. 1\nB. 2\nC. 3\nD. 4\nE. 5\nF. 6"}
        gen = _reasoning_gen("A yes, B maybe, C no, D yes, E no, F no", "A D")
        raw_ok, _ = score_sample(gen["raw_response"], sample)
        assert raw_ok is False
        resp, _ = answer_text(gen)
        ok, _ = score_sample(resp, sample)
        assert ok is True

    def test_no_answer_reports_error(self):
        gen = _reasoning_gen("analysis that never concluded", "")
        gen = {**gen, "raw_response": "<think>\nunfinished", "answer_content": ""}
        resp, no_answer = answer_text(gen)
        assert resp == "" and no_answer


class TestBenchmarksScoreAnswerOnly:
    def _run(self, bench, sample, gen):
        client = MagicMock()
        client.generate_completion = AsyncMock(return_value=gen)
        b = bench(MagicMock(), client, quick_test=True)
        return asyncio.run(b.evaluate_sample(sample, {"temperature": 0.0}, "test-model"))

    def test_personal_mcq_correct_answer_scores_correct(self):
        from backend.benchmarks.personal import BenchMaxPersonalBenchmark
        gen = _reasoning_gen("A no, B no, C yes, D no, E no, F no", "C")
        sample = {"task_id": "personal_code_17", "type": "mcq", "answer": "C",
                  "category": "Code", "prompt": "Q?\nA. x\nB. y\nC. z\nD. w\nE. v\nF. u"}
        result = self._run(BenchMaxPersonalBenchmark, sample, gen)
        assert result["correct"] is True

    def test_personal_cut_off_thinking_marks_no_answer(self):
        from backend.benchmarks.personal import BenchMaxPersonalBenchmark
        gen = {**_reasoning_gen("unfinished reasoning", ""),
               "raw_response": "<think>\nunfinished reasoning",
               "answer_content": ""}
        sample = {"task_id": "personal_math_99", "type": "mcq", "answer": "E",
                  "category": "Math", "prompt": "Q?\nA. 1\nB. 2\nC. 3\nD. 4\nE. 5\nF. 6"}
        result = self._run(BenchMaxPersonalBenchmark, sample, gen)
        assert result["correct"] is False
        assert result["error_message"] == NO_ANSWER_ERROR
        assert result["scoring_details"].get("no_answer") is True

    def test_toolcall_parallel_multi_answer(self):
        from backend.benchmarks.toolcall import BenchMaxToolCallBenchmark
        gen = _reasoning_gen("A yes, B no, C yes, D no, E no, F yes", "A C F")
        sample = {"task_id": "toolcall_parallel_07", "type": "mcq_multi",
                  "answers": ["A", "C", "F"], "category": "Parallel",
                  "prompt": "Select all\nA. 1\nB. 2\nC. 3\nD. 4\nE. 5\nF. 6"}
        result = self._run(BenchMaxToolCallBenchmark, sample, gen)
        assert result["correct"] is True

    def test_tectonic_mcq(self):
        from backend.benchmarks.tectonic import BenchMaxTectonicBenchmark
        gen = _reasoning_gen("A no, B yes", "B")
        sample = {"task_id": "tectonic_test_1", "type": "mcq", "answer": "B",
                  "category": "Knowledge", "prompt": "Q?\nA. x\nB. y"}
        result = self._run(BenchMaxTectonicBenchmark, sample, gen)
        assert result["correct"] is True


# ── shape parity across every scorer type (Audit Protocol Rule 28) ────────────

_SCORER_CASES = [
    ("mcq", {"type": "mcq", "answer": "C", "prompt": "Q?\nA. x\nB. y\nC. z\nD. w"}, "C"),
    ("mcq_multi", {"type": "mcq_multi", "answers": ["A", "D"],
                   "prompt": "Pick all\nA. 1\nB. 2\nC. 3\nD. 4"}, "A D"),
    ("exact", {"type": "exact", "answer": "42"}, "42"),
    ("exact_multi", {"type": "exact", "answers": ["27", "112"]}, "27 and 112"),
    ("free_form", {"answer": "alpha beta gamma"}, "alpha beta gamma"),
    ("code", {"type": "code", "answer": "def solve(x):"}, "def solve(x):\n    return x"),
]


@pytest.mark.parametrize("shape", GEN_SHAPES)
@pytest.mark.parametrize("name,sample,answer", _SCORER_CASES, ids=[c[0] for c in _SCORER_CASES])
def test_scorer_type_shape_parity(name, sample, answer, shape):
    """Every scorer type grades the answer identically from think/plain shapes."""
    gen = make_gen(answer, shape=shape)
    if shape == "think":
        assert gen["raw_response"] != gen["answer_content"]
        assert gen["thinking_content"] and gen["thinking_tokens"] > 0
    graded, no_answer = answer_text(gen)
    assert not no_answer
    ok, err = score_sample(graded, sample)
    assert ok is True, (name, shape, err)


@pytest.mark.parametrize("name,sample,answer", _SCORER_CASES, ids=[c[0] for c in _SCORER_CASES])
def test_raw_think_block_is_not_the_answer_shape(name, sample, answer):
    """Pin the gen shape: raw differs from answer, so raw must never be graded."""
    gen = make_gen(answer, shape="think")
    assert gen["raw_response"] != answer
    assert "<think>" in gen["raw_response"]
    assert gen["thinking_tokens"] > 0
