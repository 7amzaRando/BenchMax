"""Regression tests for GenericMCQBenchmark prompt construction.

Pins the fix for the bug where ``zip(self.valid_letters, options)``
iterated the raw range string ("A-J" -> A, '-', J), labeling options with
'-' and truncating the option list shown to the model. Options are now
labeled by option index (A, B, C, ...), matching mmmu_pro.py.

The scorer path (mcq.py) is unchanged — these tests also pin that a
response naming the last letter of the universe ("J") still grades against
the full expanded universe.
"""
import asyncio
import re
from unittest.mock import AsyncMock, MagicMock


def _run_async(coro):
    """Run an async function synchronously for testing."""
    return asyncio.run(coro)


def _mock_gen(response="The answer is B.", tps=50.0, ttft=0.3):
    """Build a mock generate_completion return value."""
    return {
        "model_name": "test-model",
        "raw_response": response,
        "thinking_content": "",
        "answer_content": response,
        "elapsed_time": 1.5,
        "ttft": ttft,
        "tps": tps,
        "prompt_tokens": 100,
        "response_tokens": 20,
        "thinking_tokens": 0,
        "answer_tokens": 20,
        "stream_timed_out": False,
    }


def _make_bench(cls, response="The answer is B."):
    db = MagicMock()
    client = MagicMock()
    client.generate_completion = AsyncMock(return_value=_mock_gen(response))
    return cls(db, client, quick_test=True)


def _labeled_lines(prompt):
    """Return the '  X. text' option lines from a prompt."""
    return re.findall(r"^  ([A-Z-])\. ", prompt, flags=re.MULTILINE)


# ── MMLU-Pro shape: 10 options, valid_letters "A-J" ────────────────

class TestMMLUProPrompt:
    def test_prompt_labels_all_ten_options(self):
        from backend.benchmarks.mmlu_pro import MMLUProBenchmark
        options = [f"option-text-{i}" for i in range(10)]
        sample = {"task_id": "mmlu/0", "question": "Pick one.", "options": options, "answer": "J"}
        bench = _make_bench(MMLUProBenchmark, "J")
        result = _run_async(bench.evaluate_sample(sample, {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        prompt = result["prompt"]

        for i, letter in enumerate("ABCDEFGHIJ"):
            assert f"  {letter}. " in prompt, f"missing label line for {letter}"

        labeled = _labeled_lines(prompt)
        assert labeled == list("ABCDEFGHIJ")
        assert "-" not in labeled

        # Actual option texts appear in order, labeled in order.
        positions = [prompt.index(f"  {letter}. option-text-{i}") for i, letter in enumerate("ABCDEFGHIJ")]
        assert positions == sorted(positions)

    def test_no_dash_label_line(self):
        from backend.benchmarks.mmlu_pro import MMLUProBenchmark
        options = [f"opt{i}" for i in range(10)]
        sample = {"task_id": "mmlu/1", "question": "Pick one.", "options": options, "answer": "A"}
        bench = _make_bench(MMLUProBenchmark, "A")
        result = _run_async(bench.evaluate_sample(sample, {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert "  -. " not in result["prompt"]


# ── HellaSWAG shape: 4 options, valid_letters "A-D" ────────────────

class TestHellaSWAGPrompt:
    def test_prompt_labels_four_options(self):
        from backend.benchmarks.hellaswag import HellaSWAGBenchmark
        options = ["ctx one", "ctx two", "ctx three", "ctx four"]
        sample = {"task_id": "hellaswag/0", "question": "Complete the sentence.", "options": options, "answer": "C"}
        bench = _make_bench(HellaSWAGBenchmark, "C")
        result = _run_async(bench.evaluate_sample(sample, {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        prompt = result["prompt"]

        for letter in "ABCD":
            assert f"  {letter}. " in prompt
        assert _labeled_lines(prompt) == ["A", "B", "C", "D"]
        assert "  -. " not in prompt
        for i, opt in enumerate(options):
            assert f"  {'ABCD'[i]}. {opt}" in prompt


# ── WinoGrande shape: 2 options, valid_letters "A-B" ───────────────

class TestWinoGrandePrompt:
    def test_prompt_labels_two_options(self):
        from backend.benchmarks.winogrande import WinoGrandeBenchmark
        options = ["the trophy doesn't fit in the suitcase", "the suitcase is too big for the trophy"]
        sample = {"task_id": "winogrande/0", "question": "Which option completes the sentence?", "options": options, "answer": "A"}
        bench = _make_bench(WinoGrandeBenchmark, "A")
        result = _run_async(bench.evaluate_sample(sample, {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        prompt = result["prompt"]

        assert "  A. " in prompt
        assert "  B. " in prompt
        assert "  -. " not in prompt
        assert _labeled_lines(prompt) == ["A", "B"]


# ── Scorer universe unchanged: "J" grades against expanded A-J ─────

class TestScorerUniverseUnchanged:
    def test_j_response_grades_against_ten_option_universe(self):
        from backend.benchmarks.mmlu_pro import MMLUProBenchmark
        options = [f"option-text-{i}" for i in range(10)]
        sample = {"task_id": "mmlu/2", "question": "Pick one.", "options": options, "answer": "J"}
        bench = _make_bench(MMLUProBenchmark, "J")
        result = _run_async(bench.evaluate_sample(sample, {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert result["correct"] is True

    def test_j_response_wrong_answer_letter_fails(self):
        from backend.benchmarks.mmlu_pro import MMLUProBenchmark
        options = [f"option-text-{i}" for i in range(10)]
        sample = {"task_id": "mmlu/3", "question": "Pick one.", "options": options, "answer": "A"}
        bench = _make_bench(MMLUProBenchmark, "J")
        result = _run_async(bench.evaluate_sample(sample, {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert result["correct"] is False
