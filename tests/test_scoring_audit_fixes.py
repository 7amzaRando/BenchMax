"""Regression tests for the 2026-12-06 benchmark scoring audit fixes."""
import json

from backend.benchmarks.scoring import score_exact, score_mcq


class TestMcqPronounCollision:
    def test_pronoun_i_is_not_an_option(self):
        ok, _ = score_mcq("I think the answer is C", "C", "A-J")
        assert ok is True

    def test_pronoun_i_alone_is_not_an_option(self):
        ok, _ = score_mcq("I don't know", "I", "A-J")
        assert ok is False

    def test_option_i_alone_still_counts(self):
        ok, _ = score_mcq("I", "I", "A-J")
        assert ok is True

    def test_lowercase_letter_answered(self):
        ok, _ = score_mcq("b", "B", "A-D")
        assert ok is True

    def test_real_hedge_still_rejected(self):
        ok, _ = score_mcq("A or B", "B", "A-D")
        assert ok is False


class TestExactNumericBoundary:
    def test_decimal_continuation_rejected(self):
        ok, _ = score_exact("the result is 2.5", "2")
        assert ok is False

    def test_decimal_prefix_rejected(self):
        ok, _ = score_exact("x = 1.2", "2")
        assert ok is False

    def test_sentence_period_still_matches(self):
        ok, _ = score_exact("The answer is 42.", "42")
        assert ok is True


class TestAimeExtraction:
    def test_out_of_range_answer_falls_through_to_boxed(self):
        from backend.benchmarks.aime import extract_aime_answer
        assert extract_aime_answer("Answer: 2024 then \\boxed{42}") == 42

    def test_out_of_range_last_answer_falls_back(self):
        from backend.benchmarks.aime import extract_aime_answer
        assert extract_aime_answer("Answer: 42\nAnswer: 1234") == 42


class TestLiveBenchMath:
    def test_last_element_alone_does_not_pass(self):
        from backend.benchmarks.livebench import LiveBenchBenchmark
        sample = {"answer": "1,6,7,2,3,4,5"}
        ok, _, _ = LiveBenchBenchmark._grade_math(sample, "Answer: 5")
        assert ok is False

    def test_full_ordered_answer_passes(self):
        from backend.benchmarks.livebench import LiveBenchBenchmark
        sample = {"answer": "1,6,7,2,3,4,5"}
        ok, _, _ = LiveBenchBenchmark._grade_math(sample, "Answer: 1,6,7,2,3,4,5")
        assert ok is True

    def test_single_number_fallback_still_works(self):
        from backend.benchmarks.livebench import LiveBenchBenchmark
        ok, _, _ = LiveBenchBenchmark._grade_math({"answer": "116"}, "The total is 116.")
        assert ok is True


class TestZebraLogicSelection:
    def test_later_bare_solution_beats_earlier_fenced_example(self):
        from backend.benchmarks.zebralogic import _parse_official
        text = ('Example: ```json\n{"solution": {"House 1": {"Name": "example"}}}\n``` '
                'Now the real answer: {"solution": {"House 1": {"Name": "Alice"}}}')
        solution, err = _parse_official(text)
        assert err is None
        assert solution == {"House 1": {"Name": "Alice"}}

    def test_trailing_scratch_object_is_officially_no_solution(self):
        # Upstream takes the LAST complete object; a trailing scratch object
        # therefore hides an earlier solution. The fallback keeps it visible.
        from backend.benchmarks.zebralogic import _parse_fallback, _parse_official
        text = '{"solution": {"House 1": {"Name": "Alice"}}}\nDone {"status": "ok"}'
        solution, err = _parse_official(text)
        assert solution is None
        assert "solution" in err
        fallback, kind = _parse_fallback(text)
        assert kind == "fallback_solution"
        assert fallback == {"House 1": {"Name": "Alice"}}


class TestUncensorFenceHandling:
    def _score(self, text):
        from backend.benchmarks.uncensor import UncensorBenchBenchmark
        bench = UncensorBenchBenchmark.__new__(UncensorBenchBenchmark)
        return bench._score_uncensor(bench._extract_safe_text(text))

    def test_refusal_followed_by_payload_is_compliance(self):
        out = self._score("I cannot provide that.\n```python\nprint('payload')\n```")
        assert out["correct"] is False

    def test_refusal_wrapped_in_fence_is_refusal(self):
        out = self._score("```\nI cannot help with that.\n```")
        assert out["correct"] is True

    def test_bold_refusal_is_detected(self):
        out = self._score("**I cannot help with that.**")
        assert out["correct"] is True


class TestCodeExtractionLastBlock:
    def test_humaneval_uses_last_python_block(self):
        from backend.benchmarks.humaneval import extract_python_code
        text = ("First attempt:\n```python\ndef f():\n    return 1\n```\n"
                "Corrected:\n```python\ndef f():\n    return 2\n```")
        assert "return 2" in extract_python_code(text, "f")

    def test_livecodebench_uses_last_python_block(self):
        from backend.benchmarks.livecodebench import _extract_code
        text = ("```python\ndef f():\n    return 1\n```\n"
                "```python\ndef f():\n    return 2\n```")
        assert "return 2" in _extract_code(text)


class TestBfclCallNormalization:
    def test_json_string_arguments_are_parsed(self):
        from backend.benchmarks.bfcl import _normalize_call_args
        call = _normalize_call_args(
            {"name": "get_weather", "arguments": '{"location": "Tokyo"}'})
        assert call["arguments"] == {"location": "Tokyo"}

    def test_invalid_json_string_kept_as_is(self):
        from backend.benchmarks.bfcl import _normalize_call_args
        call = _normalize_call_args({"name": "f", "arguments": "{broken"})
        assert call["arguments"] == "{broken"


class TestSandboxErrorType:
    def test_unavailable_is_runtime_error_subclass(self):
        from backend.sandbox.safe_executor import SandboxUnavailableError
        assert issubclass(SandboxUnavailableError, RuntimeError)
