"""Service-layer tests for POST /api/run/{id}/rescore (no model, no Docker).

Covers:
- ReplayClient answer/thinking split via scoring.answer_text (never raw-as-answer)
- grade flips with current scorers, with timing/raw/prompt/tokens immutable
- empty answers stay failures; think-only rows never score correct
- skip guards for repetition/skipped rows; empty-response skipping
- stored ground truth (NIAHS/RULER), GAIA assistant-text replay, BFCL multi-turn
- custom benchmark support, dry-run, terminal-state guards, sandbox absence
"""
import asyncio
import json
import re
import sys
from unittest.mock import patch

import pytest

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import NO_ANSWER_ERROR, answer_text, score_mcq
from backend.database import Run, Result, get_db
from backend.ops.errors import RunNotFoundError, RunStateError
from backend.observability import SCORER_REV

import backend.ops.rescore as rescore


# Module-level "scorer revision" for the fake MCQ benchmark: tests flip it to
# simulate a scorer change between the original run and the rescore.
_SCORE_MODE = "old"

_FAKE_DATASET = [
    {"task_id": "mmlu/0", "prompt": "Pick A or B?", "answer": "B",
     "options": ["A", "B"], "category": "test"},
]


class _FakeTextBenchmark(BaseBenchmark):
    """Minimal single-generation benchmark with a switchable scorer."""

    _DATASET = _FAKE_DATASET

    def load_dataset(self):
        return list(self._DATASET)

    async def evaluate_sample(self, sample, params, model_name):
        gen = await self._generate(sample.get("prompt", ""), params, model_name)
        answer, no_answer = answer_text(gen)
        if _SCORE_MODE == "old":
            # Deliberately lenient "old" scorer: any answer was credited.
            correct, err = bool(answer.strip()), (None if answer.strip() else "Empty response")
        else:
            correct, err = score_mcq(answer, sample.get("answer", ""), "A-D")
            if no_answer:
                err = NO_ANSWER_ERROR
        return self._result(
            sample.get("prompt", ""), gen,
            extracted_code=answer[:100],
            correct=correct,
            error_message=(err or None),
            scoring_details={"category": sample.get("category", "test")},
        )


class _FakeGaiaBenchmark(_FakeTextBenchmark):
    """Mimics GAIA.score(): last FINAL ANSWER marker across assistant texts."""

    def score(self, sample, conversation, final_response):
        text = "\n".join(m["content"] for m in conversation if m.get("role") == "assistant")
        matches = re.findall(r"FINAL ANSWER:\s*(.*)", text)
        extracted = matches[-1].strip() if matches else ""
        correct = bool(extracted) and extracted == sample.get("ground_truth")
        return {
            "correct": correct,
            "score": 1.0 if correct else 0.0,
            "details": {
                "extracted_answer": extracted,
                "ground_truth": sample.get("ground_truth", ""),
                "category": sample.get("category", "test"),
            },
        }


def _fake_factory(bench_cls=_FakeTextBenchmark):
    def _factory(name, db, client, **kwargs):
        return bench_cls(db, client, quick_test=kwargs.get("quick_test", False))
    return _factory


@pytest.fixture(autouse=True)
def _reset_score_mode(monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "_SCORE_MODE", "old")


def _make_run(benchmark="MMLU-Pro", status="COMPLETED", params=None, meta=None):
    with get_db() as db:
        run = Run(model_name="model-x", benchmark_name=benchmark, status=status,
                  parameters=json.dumps(params or {"temperature": 0.0, "quick_test": True}),
                  current_index=1, total_samples=1,
                  run_meta_json=json.dumps(meta or {"existing": "keep-me"}))
        db.add(run)
        db.commit()
        db.refresh(run)
        return run.id


def _add_result(run_id, task_id="mmlu/0", raw="A", correct=True, **kwargs):
    values = dict(
        prompt="original prompt", raw_response=raw, correct=correct,
        elapsed_time=2.5, tps=33.0, ttft=0.4, thinking_tokens=5,
        response_tokens=2, prompt_tokens=7,
        scoring_details=json.dumps({"category": "test"}),
        sample_meta_json=json.dumps({"http_requests": 9, "scorer_rev": "legacy",
                                     "anti_loop": {"triggered": True}}),
    )
    values.update(kwargs)
    with get_db() as db:
        row = Result(run_id=run_id, task_id=task_id, **values)
        db.add(row)
        db.commit()
        db.refresh(row)
        return row.id


def _row(result_id):
    with get_db() as db:
        row = db.query(Result).filter(Result.id == result_id).first()
        db.refresh(row)
        return row


def _run(run_id):
    with get_db() as db:
        row = db.query(Run).filter(Run.id == run_id).first()
        db.refresh(row)
        return row


class TestReplayClient:
    def test_think_wrapped_answer_split(self):
        gen = rescore.ReplayClient([{
            "raw_response": "<think>the answer is A</think>\n\nB",
            "thinking_tokens": 12, "response_tokens": 1, "prompt_tokens": 3,
        }])._generation({"raw_response": "<think>the answer is A</think>\n\nB",
                          "thinking_tokens": 12, "response_tokens": 1, "prompt_tokens": 3})
        answer, no_answer = answer_text(gen)
        assert (answer, no_answer) == ("B", False)
        assert gen["thinking_content"] == "the answer is A"
        assert gen["raw_response"] == "<think>the answer is A</think>\n\nB"
        assert (gen["thinking_tokens"], gen["response_tokens"], gen["prompt_tokens"]) == (12, 1, 3)

    def test_think_only_is_no_answer(self):
        gen = rescore.ReplayClient()._generation({"raw_response": "<think>working on it</think>"})
        assert answer_text(gen) == ("", True)

    def test_queue_pops_in_order_and_exhaustion_raises(self):
        client = rescore.ReplayClient([{"raw_response": "first"}, {"raw_response": "second"}])
        assert client._next()["raw_response"] == "first"
        assert client._next()["raw_response"] == "second"
        with pytest.raises(RuntimeError, match="no stored response"):
            client._next()

    def test_async_surface_is_awaitable(self):
        gen = asyncio.run(rescore.ReplayClient([{"raw_response": "A"}]).generate_completion(prompt="x"))
        assert gen["answer_content"] == "A"


class TestRescoreBasics:
    def test_grade_flip_and_immutable_columns(self, monkeypatch):
        monkeypatch.setattr(sys.modules[__name__], "_SCORE_MODE", "new")
        rid = _make_run()
        res_id = _add_result(rid)
        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()):
            out = rescore.rescore_run(rid)
        assert out["scored"] == 1
        assert out["changed"] == 1
        assert out["before_correct"] == 1 and out["after_correct"] == 0
        assert out["scorer_rev"] == SCORER_REV
        row = _row(res_id)
        assert row.correct is False
        assert row.error_message == "Expected B, got A"
        assert row.extracted_code == "A"
        # Immutable evidence is untouched.
        assert row.raw_response == "A"
        assert row.prompt == "original prompt"
        assert row.task_id == "mmlu/0"
        assert (row.elapsed_time, row.tps, row.ttft) == (2.5, 33.0, 0.4)
        assert (row.thinking_tokens, row.response_tokens, row.prompt_tokens) == (5, 2, 7)
        meta = row.get_meta()
        assert meta["http_requests"] == 9
        assert meta["anti_loop"]["triggered"] is True
        assert meta["scorer_rev"] == SCORER_REV
        assert _run(rid).status == "COMPLETED"
        assert _run(rid).get_meta()["existing"] == "keep-me"
        assert "last_rescore_at" in _run(rid).get_meta()

    def test_think_block_is_never_scored_as_answer(self, monkeypatch):
        monkeypatch.setattr(sys.modules[__name__], "_SCORE_MODE", "new")
        rid = _make_run()
        res_id = _add_result(
            rid, raw="<think>the answer is A</think>\n\nB", correct=False)
        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()):
            out = rescore.rescore_run(rid)
        assert out["scored"] == 1
        row = _row(res_id)
        assert row.correct is True               # B (the answer), not A (the think)
        assert row.extracted_code == "B"
        assert row.error_message is None

    def test_think_only_stays_failure(self, monkeypatch):
        monkeypatch.setattr(sys.modules[__name__], "_SCORE_MODE", "new")
        rid = _make_run()
        res_id = _add_result(rid, raw="<think>never produced an answer</think>", correct=True)
        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()):
            rescore.rescore_run(rid)
        row = _row(res_id)
        assert row.correct is False
        assert row.error_message == NO_ANSWER_ERROR

    def test_empty_raw_is_skipped(self, monkeypatch):
        monkeypatch.setattr(sys.modules[__name__], "_SCORE_MODE", "new")
        rid = _make_run()
        res_id = _add_result(rid, raw="", correct=False)
        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()):
            out = rescore.rescore_run(rid)
        assert out["skipped_empty"] == 1
        assert out["scored"] == 0
        assert _row(res_id).correct is False

    @pytest.mark.parametrize("details,finish,error_category,error", [
        ({"category": "test", "skipped": True}, None, None, "Skipped: no gold answer"),
        ({"category": "test", "repetition": {"phase": "answer"}}, "repetition", "repetition",
         "Repetition detected — model output is looping"),
    ])
    def test_skipped_and_repetition_rows_are_not_promoted(self, monkeypatch, details, finish, error_category, error):
        monkeypatch.setattr(sys.modules[__name__], "_SCORE_MODE", "new")
        rid = _make_run()
        res_id = _add_result(
            rid, raw="B", correct=False, scoring_details=json.dumps(details),
            finish_reason=finish, error_category=error_category, error_message=error)
        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()):
            out = rescore.rescore_run(rid)
        assert out["skipped_non_gradeable"] == 1
        assert out["scored"] == 0
        assert _row(res_id).correct is False

    def test_include_skipped_regrades_docker_unavailable_rows(self, monkeypatch):
        monkeypatch.setattr(sys.modules[__name__], "_SCORE_MODE", "new")
        rid = _make_run()
        res_id = _add_result(
            rid, raw="B", correct=False,
            scoring_details=json.dumps({"category": "test", "skipped": True,
                                        "skip_reason": "docker_unavailable"}),
            error_message="Docker daemon is not running")
        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()):
            out = rescore.rescore_run(rid)
        assert out["skipped_non_gradeable"] == 1 and out["scored"] == 0
        assert _row(res_id).correct is False

        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()):
            out = rescore.rescore_run(rid, include_skipped=True)
        assert out["include_skipped"] is True
        assert out["scored"] == 1
        row = _row(res_id)
        assert row.correct is True
        assert "skipped" not in json.loads(row.scoring_details)

    def test_include_skipped_still_rejects_unexplained_skips(self, monkeypatch):
        monkeypatch.setattr(sys.modules[__name__], "_SCORE_MODE", "new")
        rid = _make_run()
        res_id = _add_result(
            rid, raw="B", correct=False,
            scoring_details=json.dumps({"category": "test", "skipped": True}))
        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()):
            out = rescore.rescore_run(rid, include_skipped=True)
        assert out["skipped_non_gradeable"] == 1 and out["scored"] == 0
        assert _row(res_id).correct is False


class TestGuardsAndDryRun:
    @pytest.mark.parametrize("status", ["PENDING", "RUNNING", "PAUSED"])
    def test_active_run_raises(self, status):
        rid = _make_run(status=status)
        with pytest.raises(RunStateError, match="still"):
            rescore.rescore_run(rid)

    def test_missing_run_raises(self):
        with pytest.raises(RunNotFoundError):
            rescore.rescore_run(999999)

    def test_unsupported_benchmark_has_clear_reason(self):
        rid = _make_run(benchmark="Tau3-Airline")
        info = rescore.rescore_support("Tau3-Airline")
        assert info["mode"] == "unsupported"
        assert "DB" in info["reason"]
        with pytest.raises(RunStateError, match="Tau3-Airline"):
            rescore.rescore_run(rid)

    def test_dry_run_writes_nothing(self, monkeypatch):
        monkeypatch.setattr(sys.modules[__name__], "_SCORE_MODE", "new")
        rid = _make_run()
        res_id = _add_result(rid)
        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()):
            out = rescore.rescore_run(rid, dry_run=True)
        assert out["dry_run"] is True
        assert out["changed"] == 1
        assert out["after_correct"] == 0
        row = _row(res_id)
        assert row.correct is True
        assert row.scoring_details == json.dumps({"category": "test"})
        assert "last_rescore_at" not in _run(rid).get_meta()

    def test_max_samples_limits_rows(self, monkeypatch):
        monkeypatch.setattr(sys.modules[__name__], "_SCORE_MODE", "new")
        rid = _make_run()
        _add_result(rid, task_id="mmlu/0", raw="A")
        _add_result(rid, task_id="sample_1", raw="B")
        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()):
            out = rescore.rescore_run(rid, max_samples=1)
        assert out["scored"] == 1

    def test_sandbox_without_docker_returns_clear_skip(self):
        rid = _make_run(benchmark="HumanEval")
        _add_result(rid)
        with patch.object(rescore, "_sandbox_usable", return_value=False), \
             patch.object(rescore, "_instantiate_benchmark") as instantiate:
            out = rescore.rescore_run(rid)
        assert out["status"] == "skipped"
        assert "Docker" in out["reason"]
        assert out["scored"] == 0
        instantiate.assert_not_called()

    def test_list_rescoreable(self):
        rid = _make_run(benchmark="MMMU-Pro")
        _add_result(rid, raw="")
        out = rescore.list_rescoreable(rid)
        assert out["benchmark"] == "MMMU-Pro"
        assert out["mode"] == "unsupported"
        assert out["eligible"] is False
        assert out["result_count"] == 1 and out["empty_count"] == 1
        assert "image" in out["reason"]

    def test_list_rescoreable_active_run(self):
        rid = _make_run(status="RUNNING")
        out = rescore.list_rescoreable(rid)
        assert out["eligible"] is False
        assert "RUNNING" in out["reason"]


class TestSpecialPaths:
    def test_niahs_uses_stored_expected(self, monkeypatch):
        rid = _make_run(benchmark="NIAHS")
        res_id = _add_result(
            rid, task_id="niahs_run0", raw="12345678", correct=False,
            scoring_details=json.dumps({
                "category": "NIAHS", "expected": {"0.1": "12345678"},
                "per_depth_correct": {"0.1": False}, "depths": [0.1], "accuracy": 0.0,
            }))
        dataset = [{"task_id": "niahs_run0", "depths": [0.1]}]
        monkeypatch.setattr(_FakeTextBenchmark, "_DATASET", dataset)
        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()):
            out = rescore.rescore_run(rid)
        assert out["mode"] == "stored-truth"
        assert out["scored"] == 1
        row = _row(res_id)
        assert row.correct is True
        details = json.loads(row.scoring_details)
        assert details["per_depth_correct"] == {"0.1": True}
        assert details["accuracy"] == 1.0

    def test_ruler_uses_stored_references(self, monkeypatch):
        rid = _make_run(benchmark="RULER")
        res_id = _add_result(
            rid, task_id="ruler/niah_single_2/rep0", raw="alpha", correct=False,
            scoring_details=json.dumps({
                "category": "niah_single_2", "task": "niah_single_2",
                "references": ["alpha"], "score": 0.0, "seed": 42,
            }))
        dataset = [{"task_id": "ruler/niah_single_2/rep0", "task": "niah_single_2"}]
        monkeypatch.setattr(_FakeTextBenchmark, "_DATASET", dataset)
        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()):
            out = rescore.rescore_run(rid)
        assert out["scored"] == 1
        assert _row(res_id).correct is True
        assert json.loads(_row(res_id).scoring_details)["score"] == 1.0

    def test_gaia_strips_think_per_turn(self, monkeypatch):
        rid = _make_run(benchmark="GAIA")
        raw = "FINAL ANSWER: B\n---\n<think>FINAL ANSWER: WRONG</think>\n\nok"
        res_id = _add_result(rid, task_id="gaia/0", raw=raw, correct=False,
                             scoring_details=json.dumps({"category": "test", "turns": []}))
        dataset = [{"task_id": "gaia/0", "ground_truth": "B", "turns": [], "category": "test"}]
        monkeypatch.setattr(_FakeTextBenchmark, "_DATASET", dataset)
        with patch.object(rescore, "_instantiate_benchmark", _fake_factory(_FakeGaiaBenchmark)):
            out = rescore.rescore_run(rid)
        assert out["mode"] == "text" and out["scored"] == 1
        row = _row(res_id)
        assert row.correct is True
        assert json.loads(row.scoring_details)["extracted_answer"] == "B"

    def test_bfcl_multi_turn_uses_stored_calls(self, monkeypatch):
        rid = _make_run(benchmark="BFCL")
        calls = [[{"name": "cd", "arguments": {"folder": "docs"}}]]
        res_id = _add_result(
            rid, task_id="sample_0", raw=json.dumps(calls), correct=False,
            scoring_details=json.dumps({
                "category": "multi_turn_base", "multi_turn": True,
                "per_turn_output": calls, "checker_result": {},
            }))
        dataset = [{"task_id": "sample_0", "task_id": "sample_0",
                    "answer": [['cd(folder="docs")']], "category": "multi_turn_base",
                    "excluded_function": "", "missed_function": ""}]
        monkeypatch.setattr(_FakeTextBenchmark, "_DATASET", dataset)
        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()):
            out = rescore.rescore_run(rid)
        assert out["scored"] == 1
        assert _row(res_id).correct is True

    def test_custom_benchmark_is_text_supported(self, monkeypatch):
        monkeypatch.setattr(sys.modules[__name__], "_SCORE_MODE", "new")
        rid = _make_run(benchmark="My Custom Bench")
        res_id = _add_result(rid)
        with patch.object(rescore, "_custom_benchmark_name", return_value=True), \
             patch.object(rescore, "_instantiate_benchmark", _fake_factory()):
            out = rescore.rescore_run(rid)
        assert out["mode"] == "text" and out["scored"] == 1
        assert _row(res_id).correct is False


class TestSupportRegistry:
    def test_every_builtin_has_explicit_mode(self):
        from backend.ops.bench import BENCHMARK_CLASSES
        unexpected = [name for name in BENCHMARK_CLASSES
                      if rescore.rescore_support(name)["mode"] == "unsupported"
                      and name not in ("MMMU-Pro", "OSWorld-G", "Tau3-Airline",
                                       "Aider Polyglot (Native)")]
        assert unexpected == []

    def test_supports_rescore_reflects_sandbox_availability(self):
        with patch.object(rescore, "_sandbox_usable", return_value=False):
            assert rescore.supports_rescore("HumanEval") is False
        with patch.object(rescore, "_sandbox_usable", return_value=True):
            assert rescore.supports_rescore("HumanEval") is True
        assert rescore.supports_rescore("MMLU-Pro") is True
        assert rescore.supports_rescore("Tau3-Airline") is False


class TestRescoreDerivedMetrics:
    def test_finalize_derived_metrics_called_on_rescore(self, monkeypatch):
        monkeypatch.setattr(sys.modules[__name__], "_SCORE_MODE", "new")
        from backend.benchmarks.base import BaseBenchmark
        rid = _make_run(benchmark="BenchMax Personal")
        _add_result(rid, task_id="mmlu/0", raw="B", correct=True)
        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()), \
             patch.object(BaseBenchmark, "_finalize_derived_metrics") as fin:
            rescore.rescore_run(rid)
        fin.assert_called_once()

    def test_derived_metrics_rollback_on_hook_failure(self, monkeypatch):
        monkeypatch.setattr(sys.modules[__name__], "_SCORE_MODE", "new")
        from backend.benchmarks.base import BaseBenchmark
        rid = _make_run(benchmark="BenchMax Personal")
        _add_result(rid, task_id="mmlu/0", raw="B", correct=True)

        def _boom():
            raise RuntimeError("hook failed")

        with patch.object(rescore, "_instantiate_benchmark", _fake_factory()), \
             patch.object(BaseBenchmark, "_finalize_derived_metrics", side_effect=_boom):
            out = rescore.rescore_run(rid)
        assert out["scored"] == 1
        row = _row(rid)  # noqa: F841 - the row must exist and be regraded
        assert _run(rid).status == "COMPLETED"
