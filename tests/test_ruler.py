"""Tests for RULERBenchmark (runtime-generated long-context synthetic tasks)."""
import asyncio

import pytest
from unittest.mock import AsyncMock, MagicMock

from backend.benchmarks.ruler import RULERBenchmark
from backend.benchmarks.ruler_tasks import (
    TASK_NAMES,
    generate,
    string_match_all,
)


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


class TestGenerators:
    @pytest.mark.parametrize("task", TASK_NAMES)
    def test_generator_produces_prompt_and_references(self, task):
        prompt, refs = generate(task, 1024)
        assert isinstance(prompt, str) and len(prompt) > 100
        assert isinstance(refs, list) and len(refs) >= 1
        assert all(str(r).strip() for r in refs)

    def test_niah_references_appear_in_haystack(self):
        prompt, refs = generate("niah_single_2", 1024)
        for value in refs:
            assert value in prompt

    def test_vt_references_are_assigned_variables(self):
        prompt, refs = generate("vt", 1024)
        lines = prompt.splitlines()
        assigned = set()
        for line in lines:
            if line.startswith("VAR "):
                assigned.add(line.split("=")[0].replace("VAR ", "").strip())
        assert set(refs) <= assigned

    def test_cwe_references_are_the_ten_common_words(self):
        prompt, refs = generate("cwe", 1024)
        assert len(refs) == 10
        # Each of the 10 target words appears far more often than a filler
        for word in refs:
            assert f" {word}\n" in f"\n{prompt}\n" or prompt.endswith(word)

    def test_context_length_changes_prompt_size(self):
        small, _ = generate("niah_single_2", 1024)
        large, _ = generate("niah_single_2", 16384)
        assert len(large) > len(small) * 4
        # Rough sizing: 1024 tokens * 4 chars/token
        assert len(small) >= 1024 * 4 * 0.5

    def test_unknown_task_raises(self):
        with pytest.raises(ValueError):
            generate("not_a_task", 1024)


class TestStringMatchAll:
    def test_all_present(self):
        assert string_match_all("the magic 12345 and 67890", ["12345", "67890"]) == 1.0

    def test_partial(self):
        assert string_match_all("the magic 12345", ["12345", "67890"]) == 0.5

    def test_case_insensitive(self):
        assert string_match_all("The MAGIC value ABCDE", ["abcde"]) == 1.0

    def test_empty_refs(self):
        assert string_match_all("whatever", []) == 0.0


class TestEvaluateSample:
    def _eval(self, task, answer, ctx=1024, refs=("alpha1", "beta2", "gamma3", "delta4"), monkeypatch=None):
        db, client = MagicMock(), MagicMock()
        client.generate_completion = AsyncMock(return_value=_mock_gen(answer))
        bench = RULERBenchmark(db, client, quick_test=True)
        if monkeypatch is not None:
            monkeypatch.setattr(
                "backend.benchmarks.ruler.generate",
                lambda task_name, ctx_len: ("fake prompt", list(refs)),
            )
        sample = {"task_id": f"ruler/{task}/rep0", "task": task, "category": task, "reps": 1}
        return asyncio.run(bench.evaluate_sample(sample, {"temperature": 0.0, "context_length": ctx}, "test"))

    def test_fabricated_correct_answer_scores_correct(self, monkeypatch):
        for task in TASK_NAMES:
            result = self._eval(
                task, "Answer: ref-a, ref-b", refs=("ref-a", "ref-b"), monkeypatch=monkeypatch,
            )
            assert result["correct"] is True, task
            assert result["scoring_details"]["score"] == 1.0

    def test_ground_truth_answer_scores_correct_all_tasks(self, monkeypatch):
        """Generator output + all its own references => correct=True."""
        import backend.benchmarks.ruler as ruler_mod
        for task in TASK_NAMES:
            prompt, refs = generate(task, 1024)
            monkeypatch.setattr(ruler_mod, "generate", lambda t, c, _r=refs: ("p", _r))
            result = self._eval(task, ", ".join(refs), refs=refs, monkeypatch=None)
            assert result["correct"] is True, task

    def test_empty_answer_fails_closed(self, monkeypatch):
        result = self._eval("niah_single_2", "", monkeypatch=monkeypatch)
        assert result["correct"] is False
        assert result["error_message"] == "Empty response"

    def test_wrong_answer_scores_partial(self, monkeypatch):
        result = self._eval(
            "vt",
            "Answer: alpha1, beta2, gamma3",  # refs list is 4 items
            monkeypatch=monkeypatch,
        )
        assert result["correct"] is False
        assert result["scoring_details"]["score"] == 0.75

    def test_category_written_to_details(self, monkeypatch):
        result = self._eval("cwe", "some words", monkeypatch=monkeypatch)
        assert result["scoring_details"]["category"] == "cwe"


class TestDatasetShape:
    def test_quick_test_11_samples_full_22(self):
        mini = RULERBenchmark(MagicMock(), MagicMock(), quick_test=True).load_dataset()
        full = RULERBenchmark(MagicMock(), MagicMock(), quick_test=False).load_dataset()
        assert len(mini) == 11
        assert len(full) == 22
        task_ids = [s["task_id"] for s in full]
        assert len(set(task_ids)) == 22

    def test_runtime_generated_flag(self):
        from backend.config import is_runtime_generated, BENCHMARK_META
        assert is_runtime_generated("RULER") is True
        assert is_runtime_generated("NIAHS") is True
        assert BENCHMARK_META["RULER"]["runtime_generated"] is True


class TestRetryRefusal:
    def test_ruler_run_refused(self):
        import json as _json
        from backend.database import Run, Result, get_db
        from backend.ops.errors import RunStateError
        from backend.ops.lifecycle import retry_failed_samples

        with get_db() as db:
            run = Run(model_name="m", benchmark_name="RULER", status="COMPLETED",
                      parameters=_json.dumps({}), current_index=1, total_samples=1)
            db.add(run)
            db.commit()
            db.refresh(run)
            rid = run.id
            db.add(Result(run_id=rid, task_id="ruler/vt/rep0", prompt="q", raw_response="r",
                          correct=False, elapsed_time=0.1, tps=1.0, ttft=0.1,
                          thinking_tokens=0, response_tokens=1, prompt_tokens=1))
            db.commit()
        with pytest.raises(RunStateError, match="RULER"):
            retry_failed_samples(rid)
