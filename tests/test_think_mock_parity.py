"""Think-mock parity net (Audit Protocol Rule 28).

Every LLM-mocking test elsewhere in the suite historically used the easy
``raw == answer`` shape with empty thinking — the exact blind spot that let
the runs-67/68 think-block scoring bug ship. This file pins the opposite:
one think-wrapped generation shape per benchmark family, produced the same
way the real streaming client produces it (``raw_response`` =
``<think>reasoning</think>answer``, ``thinking_content`` set,
``answer_content`` set, ``raw != answer``), with mini-dataset fixtures.

Not a re-litigation of score_sample() unit tests (test_think_scoring.py) —
these tests exercise the *benchmark* path: evaluate_sample() fed a
think-wrapped mock generation must grade the answer, not the reasoning.
"""
import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

from backend.benchmarks.scoring import NO_ANSWER_ERROR


def _think_gen(answer, thinking, think_tokens=0):
    """Build a generation dict in the exact shape the LM Studio client produces
    for a reasoning model: the think block lives inside raw_response, the
    thinking and answer are split out, and raw != answer."""
    if answer:
        raw = f"<think>\n{thinking}\n</think>\n\n{answer}"
    else:
        raw = f"<think>\n{thinking}\n</think>\n\n"
    gen = {
        "model_name": "test-model",
        "raw_response": raw,
        "thinking_content": thinking,
        "answer_content": answer,
        "elapsed_time": 1.5,
        "ttft": 0.3,
        "tps": 50.0,
        "prompt_tokens": 100,
        "response_tokens": 40,
        "thinking_tokens": think_tokens,
        "answer_tokens": 40,
        "stream_timed_out": False,
    }
    assert gen["raw_response"] != gen["answer_content"]
    return gen


def _mock_client(gen):
    client = MagicMock()
    client.generate_completion = AsyncMock(return_value=gen)
    return client


def _evaluate(bench_cls, sample, gen, params=None):
    bench = bench_cls(MagicMock(), _mock_client(gen), quick_test=True)
    return asyncio.run(bench.evaluate_sample(sample, params or {"temperature": 0.0}, "test-model"))


class TestGenericMCQThinkWrapped:
    """(a) GenericMCQBenchmark: the answer letter is extracted from
    answer_content after the think split — reasoning that name-checks every
    option must not trigger MCQ hedging or pollute the letter match."""

    def test_hellaswag_think_wrapped_correct_letter(self):
        from backend.benchmarks.hellaswag import HellaSWAGBenchmark
        bench = HellaSWAGBenchmark(MagicMock(), MagicMock(), quick_test=True)
        sample = bench.load_dataset()[0]  # hellaswag/0, answer "D"
        gen = _think_gen(
            "D",
            "Let me go through the options. A is wrong because of the setup, "
            "B contradicts the action, C doesn't fit the continuation, and D is the "
            "only grammatical continuation. The answer is D.",
            think_tokens=120,
        )
        result = _evaluate(HellaSWAGBenchmark, sample, gen)
        assert result["correct"] is True
        assert result["extracted_code"] == "D"

    def test_hellaswag_think_wrapped_wrong_letter_fails(self):
        from backend.benchmarks.hellaswag import HellaSWAGBenchmark
        bench = HellaSWAGBenchmark(MagicMock(), MagicMock(), quick_test=True)
        sample = bench.load_dataset()[0]  # hellaswag/0, answer "D"
        gen = _think_gen(
            "A",
            "Reasoning that keeps flip-flopping between B, C and D before "
            "settling on A. The answer is A.",
            think_tokens=90,
        )
        result = _evaluate(HellaSWAGBenchmark, sample, gen)
        assert result["correct"] is False


class TestScorerBenchmarkThinkWrapped:
    """(b) ScorerBenchmark-style exact answer: lite_mini's exact_multi
    numeric item (r^2+s^2 then r^3+s^3) must grade the post-think answer."""

    def test_lite_exact_multi_numeric_think_wrapped(self):
        from backend.benchmarks.lite import BenchMaxLiteBenchmark
        bench = BenchMaxLiteBenchmark(MagicMock(), MagicMock(), quick_test=True)
        samples = bench.load_dataset()
        sample = next(s for s in samples if s.get("task_id") == "lite_math_08")
        assert sample["type"] == "exact_multi" and sample["answers"] == ["27", "112"]
        gen = _think_gen(
            "27 and 112",
            "r + s = 7, rs = 11. r^2 + s^2 = 49 - 22 = 27. "
            "r^3 + s^3 = (r + s)^3 - 3rs(r + s) = 343 - 231 = 112.",
            think_tokens=150,
        )
        result = _evaluate(BenchMaxLiteBenchmark, sample, gen)
        assert result["correct"] is True
        assert result["error_message"] is None


class TestAIMEThinkWrapped:
    """(c) AIME-style numeric answer: \\boxed{N} inside the think block, "The
    answer is N" trailing in the visible answer — extraction must read the
    answer, not the reasoning."""

    def test_aime_boxed_in_think_trailing_answer_extracts(self):
        from backend.benchmarks.aime import AIMEBenchmark
        bench = AIMEBenchmark(MagicMock(), MagicMock(), quick_test=True)
        sample = next(s for s in bench.load_dataset() if s.get("task_id") == "aime/0")  # answer "25"
        expected = int(sample["answer"])
        gen = _think_gen(
            f"The answer is {expected}",
            f"We need n with 1 + 2 + ... + n = T. Trying values near n = 25: "
            f"T = n(n+1)/2, checking n = 25 in \\boxed{{{expected}}} satisfies it.",
            think_tokens=200,
        )
        result = _evaluate(AIMEBenchmark, sample, gen)
        assert result["correct"] is True
        assert result["error_message"] is None


class TestSpeedTestThinkWrapped:
    """(d) speed_test: a think-only generation with an empty post-think
    answer is NOT correct — no_answer must beat the old raw-length heuristic."""

    def test_writing_speed_test_think_only_empty_answer_not_correct(self):
        from backend.benchmarks.speed_test import WritingSpeedTestBenchmark
        bench = WritingSpeedTestBenchmark(MagicMock(), MagicMock(), quick_test=True)
        sample = bench.load_dataset()[0]
        gen = _think_gen(
            "",
            "Brainstorming the story: a castle on the cliff, a knight, a storm. "
            "Drafting sentences in my head before writing anything down...",
            think_tokens=280,
        )
        result = _evaluate(
            WritingSpeedTestBenchmark, sample, gen,
            params={"temperature": 0.7},
        )
        assert result["correct"] is False
        assert result["error_message"] == NO_ANSWER_ERROR

    def test_coding_speed_test_think_only_empty_answer_not_correct(self):
        from backend.benchmarks.speed_test import CodingSpeedTestBenchmark
        bench = CodingSpeedTestBenchmark(MagicMock(), MagicMock(), quick_test=True)
        sample = bench.load_dataset()[0]
        gen = _think_gen(
            "",
            "Planning the implementation: iterate, hash map, early return...",
            think_tokens=280,
        )
        result = _evaluate(
            CodingSpeedTestBenchmark, sample, gen,
            params={"temperature": 0.7},
        )
        assert result["correct"] is False
        assert result["error_message"] == NO_ANSWER_ERROR


class TestZebraLogicThinkWrapped:
    """(e) ZebraLogic: the grid fenced as ```json inside the answer must be
    extracted from the think-wrapped raw — braces in the reasoning must not
    poison JSON extraction."""

    def test_zebralogic_fenced_grid_think_wrapped_correct(self):
        from backend.benchmarks.zebralogic import ZebraLogicBenchmark
        bench = ZebraLogicBenchmark(MagicMock(), MagicMock(), quick_test=True)
        sample = next(s for s in bench.load_dataset() if s.get("task_id") == "zebralogic/lgp-test-2x2-33")
        grid = {"header": sample["solution"]["header"], "rows": sample["solution"]["rows"]}
        answer = "```json\n" + json.dumps(grid) + "\n```"
        gen = _think_gen(
            answer,
            "Clue 1: Eric is left of Arnold, so Eric is in house 1 {verify}. "
            "Clue 2: the dog is not in house 1, and Eric's pet must differ from "
            "Arnold's — Eric has the cat {\"check\": true}. Grid locked in.",
            think_tokens=110,
        )
        result = _evaluate(ZebraLogicBenchmark, sample, gen)
        assert result["correct"] is True
        assert result["scoring_details"]["cell_accuracy"] == 1.0
        assert result["scoring_details"]["row_accuracy"] == 1.0
