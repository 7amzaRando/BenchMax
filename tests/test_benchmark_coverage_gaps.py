"""Coverage-gap tests for benchmark modules with zero dedicated scoring tests.

Pure unit tests — no Docker, no LM Studio required.
Follows tests/test_benchmark_sweep_fixes.py + tests/test_benchmarks.py patterns:
MagicMock() db + MagicMock() client with generate_completion mocked to canned
responses, then evaluate_sample() asserted on correct True/False.

Covers: personal, code_bench, reason_bench, tectonic,
hellaswag, winogrande, commonsenseqa, scorer_base (+ thin: mmmu_pro, lite,
arc, toolcall, long_context_memory).
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.conftest import GEN_SHAPES, make_gen


def _run_async(coro):
    return asyncio.run(coro)


def _mock_gen(response="x", shape="think"):
    """Production-shaped generation by default; 'plain' keeps the legacy variant."""
    return make_gen(response, shape=shape)


def _bench(cls, response, shape="think"):
    client = MagicMock()
    client.generate_completion = AsyncMock(return_value=_mock_gen(response, shape=shape))
    return cls(MagicMock(), client, quick_test=True)


_PARAMS = {"temperature": 0.0, "max_completion_tokens": 10}


# ── personal: category handling + .get hardening ────────────────────

class TestPersonal:
    def _sample(self, **kw):
        base = {"task_id": "p/0", "prompt": "Pick B.",
                "type": "mcq", "valid_letters": "A-D",
                "answer": "B", "category": "Knowledge"}
        base.update(kw)
        return base

    @pytest.mark.parametrize("shape", GEN_SHAPES)
    def test_correct(self, shape):
        from backend.benchmarks.personal import BenchMaxPersonalBenchmark
        bench = _bench(BenchMaxPersonalBenchmark, "B", shape=shape)
        res = _run_async(bench.evaluate_sample(self._sample(), _PARAMS, "t"))
        assert res["correct"] is True

    def test_wrong(self):
        from backend.benchmarks.personal import BenchMaxPersonalBenchmark
        bench = _bench(BenchMaxPersonalBenchmark, "A")
        res = _run_async(bench.evaluate_sample(self._sample(), _PARAMS, "t"))
        assert res["correct"] is False

    def test_missing_keys_hardened(self):
        # No prompt/category keys — must not raise, category falls back.
        from backend.benchmarks.personal import BenchMaxPersonalBenchmark
        bench = _bench(BenchMaxPersonalBenchmark, "B")
        sample = {"task_id": "p/1", "type": "mcq",
                  "valid_letters": "A-D", "answer": "B"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is True

    def test_empty_fails(self):
        from backend.benchmarks.personal import BenchMaxPersonalBenchmark
        bench = _bench(BenchMaxPersonalBenchmark, "")
        res = _run_async(bench.evaluate_sample(self._sample(), _PARAMS, "t"))
        assert res["correct"] is False


# ── scorer_base subclasses: get_scorer routing ──────────────────────

class TestScorerSubclasses:
    def test_lite_mcq_routing(self):
        from backend.benchmarks.lite import BenchMaxLiteBenchmark
        bench = _bench(BenchMaxLiteBenchmark, "C")
        sample = {"task_id": "l/0", "prompt": "Pick C.",
                  "type": "mcq", "valid_letters": "A-F", "answer": "C",
                  "category": "Code"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is True

    def test_lite_wrong(self):
        from backend.benchmarks.lite import BenchMaxLiteBenchmark
        bench = _bench(BenchMaxLiteBenchmark, "A")
        sample = {"task_id": "l/0", "prompt": "Pick C.",
                  "type": "mcq", "valid_letters": "A-F", "answer": "C",
                  "category": "Code"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is False

    def test_code_bench_exact_routing(self):
        from backend.benchmarks.code_bench import BenchMaxCodeBenchmark
        bench = _bench(BenchMaxCodeBenchmark, "42")
        sample = {"task_id": "c/0", "prompt": "What is 6*7?",
                  "type": "exact", "answer": "42", "category": "Alg"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is True

    def test_code_bench_wrong_exact_fails(self):
        from backend.benchmarks.code_bench import BenchMaxCodeBenchmark
        bench = _bench(BenchMaxCodeBenchmark, "43")
        sample = {"task_id": "c/0", "prompt": "What is 6*7?",
                  "type": "exact", "answer": "42", "category": "Alg"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is False

    def test_reason_bench_exact(self):
        from backend.benchmarks.reason_bench import BenchMaxReasonBenchmark
        bench = _bench(BenchMaxReasonBenchmark, "27")
        sample = {"task_id": "r/0", "prompt": "Count?",
                  "type": "exact", "answer": "27", "category": "Math"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is True

    def test_reason_bench_empty_fails(self):
        from backend.benchmarks.reason_bench import BenchMaxReasonBenchmark
        bench = _bench(BenchMaxReasonBenchmark, "")
        sample = {"task_id": "r/0", "prompt": "Count?",
                  "type": "exact", "answer": "27", "category": "Math"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is False


# ── tectonic: category handling + .get hardening ────────────────────

class TestTectonic:
    def test_correct(self):
        from backend.benchmarks.tectonic import BenchMaxTectonicBenchmark
        bench = _bench(BenchMaxTectonicBenchmark, "B")
        sample = {"task_id": "t/0", "prompt": "Pick B.",
                  "type": "mcq", "valid_letters": "A-F", "answer": "B",
                  "category": "Coding"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is True

    def test_wrong(self):
        from backend.benchmarks.tectonic import BenchMaxTectonicBenchmark
        bench = _bench(BenchMaxTectonicBenchmark, "D")
        sample = {"task_id": "t/0", "prompt": "Pick B.",
                  "type": "mcq", "valid_letters": "A-F", "answer": "B",
                  "category": "Coding"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is False

    def test_missing_category_hardened(self):
        from backend.benchmarks.tectonic import BenchMaxTectonicBenchmark
        bench = _bench(BenchMaxTectonicBenchmark, "B")
        sample = {"task_id": "t/1", "prompt": "Pick B.",
                  "type": "mcq", "valid_letters": "A-F", "answer": "B"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is True


# ── GenericMCQ subclasses: shown-options universe + hedge-fails ─────

class TestHellaSWAG:
    def _sample(self):
        return {"task_id": "h/0", "question": "q?",
                "options": ["a", "b", "c", "d"], "answer": "B"}

    @pytest.mark.parametrize("shape", GEN_SHAPES)
    def test_correct(self, shape):
        from backend.benchmarks.hellaswag import HellaSWAGBenchmark
        res = _run_async(_bench(HellaSWAGBenchmark, "B", shape=shape).evaluate_sample(
            self._sample(), _PARAMS, "t"))
        assert res["correct"] is True

    def test_hedge_fails(self):
        from backend.benchmarks.hellaswag import HellaSWAGBenchmark
        res = _run_async(_bench(HellaSWAGBenchmark, "A... actually B").evaluate_sample(
            self._sample(), _PARAMS, "t"))
        assert res["correct"] is False

    def test_out_of_range_ignored(self):
        from backend.benchmarks.hellaswag import HellaSWAGBenchmark
        res = _run_async(_bench(HellaSWAGBenchmark, "I think J is nice, but B").evaluate_sample(
            self._sample(), _PARAMS, "t"))
        assert res["correct"] is True

    def test_empty_fails(self):
        from backend.benchmarks.hellaswag import HellaSWAGBenchmark
        res = _run_async(_bench(HellaSWAGBenchmark, "").evaluate_sample(
            self._sample(), _PARAMS, "t"))
        assert res["correct"] is False


class TestWinoGrande:
    def _sample(self):
        return {"task_id": "w/0", "question": "q?",
                "options": ["opt1", "opt2"], "answer": "A"}

    def test_correct(self):
        from backend.benchmarks.winogrande import WinoGrandeBenchmark
        res = _run_async(_bench(WinoGrandeBenchmark, "A").evaluate_sample(
            self._sample(), _PARAMS, "t"))
        assert res["correct"] is True

    def test_wrong(self):
        from backend.benchmarks.winogrande import WinoGrandeBenchmark
        res = _run_async(_bench(WinoGrandeBenchmark, "B").evaluate_sample(
            self._sample(), _PARAMS, "t"))
        assert res["correct"] is False

    def test_stray_C_ignored_in_AB_universe(self):
        from backend.benchmarks.winogrande import WinoGrandeBenchmark
        res = _run_async(_bench(WinoGrandeBenchmark, "C? No — A").evaluate_sample(
            self._sample(), _PARAMS, "t"))
        assert res["correct"] is True


class TestCommonSenseQA:
    def _sample(self):
        return {"task_id": "cs/0", "question": "q?",
                "options": ["a", "b", "c", "d", "e"], "answer": "E"}

    def test_correct(self):
        from backend.benchmarks.commonsenseqa import CommonSenseQABenchmark
        res = _run_async(_bench(CommonSenseQABenchmark, "E").evaluate_sample(
            self._sample(), _PARAMS, "t"))
        assert res["correct"] is True

    def test_hedge_fails(self):
        from backend.benchmarks.commonsenseqa import CommonSenseQABenchmark
        res = _run_async(_bench(CommonSenseQABenchmark, "D or E").evaluate_sample(
            self._sample(), _PARAMS, "t"))
        assert res["correct"] is False


class TestARC:
    def _sample(self):
        return {"task_id": "arc/0", "question": "q?",
                "options": ["a", "b", "c", "d"], "answer": "D"}

    def test_correct(self):
        from backend.benchmarks.arc import ARCBenchmark
        res = _run_async(_bench(ARCBenchmark, "D").evaluate_sample(
            self._sample(), _PARAMS, "t"))
        assert res["correct"] is True

    def test_stray_I_ignored(self):
        # ARC is A-D only; a stray "I" pronoun must not count as the answer.
        from backend.benchmarks.arc import ARCBenchmark
        res = _run_async(_bench(ARCBenchmark, "I believe D").evaluate_sample(
            self._sample(), _PARAMS, "t"))
        assert res["correct"] is True


# ── thin: mmmu_pro / toolcall / long_context_memory ─────────────────

class TestThinCoverage:
    def test_mmmu_correct(self):
        from backend.benchmarks.mmmu_pro import MMMUProBenchmark
        bench = _bench(MMMUProBenchmark, "A")
        sample = {"task_id": "v/0", "question": "q?",
                  "options": ["a", "b", "c", "d"], "answer": "A",
                  "image_paths": []}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is True

    def test_mmmu_images_missing_flag(self):
        from backend.benchmarks.mmmu_pro import MMMUProBenchmark
        bench = _bench(MMMUProBenchmark, "A")
        sample = {"task_id": "v/1", "question": "q?",
                  "options": ["a", "b", "c", "d"], "answer": "A",
                  "image_paths": ["nonexistent_xyz.png"]}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is True
        assert res["scoring_details"].get("images_missing") is True

    def test_mmmu_budget_exhausted_reports_no_answer(self):
        from backend.benchmarks.mmmu_pro import MMMUProBenchmark
        client = MagicMock()
        client.generate_completion = AsyncMock(
            return_value=make_gen("", shape="think"))
        bench = MMMUProBenchmark(MagicMock(), client, quick_test=True)
        sample = {"task_id": "v/2", "question": "q?", "options": ["a", "b"],
                  "answer": "A", "image_paths": []}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is False
        assert res["error_message"] == (
            "No answer — model output was cut off mid-thinking")

    def test_toolcall_exact(self):
        from backend.benchmarks.toolcall import BenchMaxToolCallBenchmark
        bench = _bench(BenchMaxToolCallBenchmark, "approve_invoice(id=7)")
        sample = {"task_id": "tc/0", "prompt": "Approve it.",
                  "type": "exact", "answer": "approve_invoice(id=7)",
                  "category": "Chains"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is True

    def test_toolcall_wrong(self):
        from backend.benchmarks.toolcall import BenchMaxToolCallBenchmark
        bench = _bench(BenchMaxToolCallBenchmark, "reject_invoice(id=7)")
        sample = {"task_id": "tc/0", "prompt": "Approve it.",
                  "type": "exact", "answer": "approve_invoice(id=7)",
                  "category": "Chains"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is False

    def test_lcm_correct(self):
        from backend.benchmarks.long_context_memory import LongContextMemoryBenchmark
        bench = _bench(LongContextMemoryBenchmark, "Paris")
        sample = {"task_id": "lcm/0", "context": "We visited Paris.",
                  "question": "Where?", "answer": "Paris",
                  "category": "single-hop"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is True

    def test_lcm_empty_expected_false(self):
        from backend.benchmarks.long_context_memory import LongContextMemoryBenchmark
        bench = _bench(LongContextMemoryBenchmark, "anything at all here")
        sample = {"task_id": "lcm/1", "context": "ctx",
                  "question": "q?", "answer": "",
                  "category": "single-hop"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is False


# ── LiveCodeBench: mocked sandbox evaluate_sample paths ────────────

class TestLiveCodeBenchBenchmark:
    _SAMPLE = {
        "task_id": "lcb/0",
        "question_id": "lcb/0",
        "question_content": "Read two ints and print their sum.",
        "starter_code": "",
        "difficulty": "easy",
        "platform": "leetcode",
        "input_output": '{"inputs": ["1 2"], "outputs": ["3"]}',
    }

    def _bench(self, response):
        from backend.benchmarks.livecodebench import LiveCodeBenchBenchmark
        return _bench(LiveCodeBenchBenchmark, response)

    def test_think_wrapped_code_graded_from_answer(self, monkeypatch):
        from backend.benchmarks import livecodebench as mod
        seen = {}

        def _check(code, input_output, timeout):
            seen["code"] = code
            seen["input_output"] = input_output
            return {"passed": True, "result": "passed"}

        monkeypatch.setattr(mod, "check_correctness_livecodebench", _check)
        bench = self._bench(
            "Solution:\n```python\na, b = map(int, input().split())\nprint(a + b)\n```")
        res = _run_async(bench.evaluate_sample(self._SAMPLE, _PARAMS, "t"))
        assert res["correct"] is True
        # Only the answer block is graded, never the thinking text.
        assert "print(a + b)" in seen["code"]
        assert "map(int" in seen["code"]

    @pytest.mark.parametrize("io_payload", [
        '{"inputs": ["1 2"], "outputs": ["3"]}',                       # stdin case
        '{"fn_name": "add", "inputs": ["[1, 2]"], "outputs": ["3"]}',  # functional case
    ])
    def test_stdin_and_functional_input_output_forwarded(self, monkeypatch, io_payload):
        from backend.benchmarks import livecodebench as mod
        seen = {}

        def _check(code, input_output, timeout):
            seen["io"] = input_output
            return {"passed": True, "result": "passed"}

        monkeypatch.setattr(mod, "check_correctness_livecodebench", _check)
        sample = dict(self._SAMPLE, input_output=io_payload)
        res = _run_async(
            self._bench("```python\nprint(1)\n```").evaluate_sample(sample, _PARAMS, "t"))
        assert res["correct"] is True
        assert seen["io"] == io_payload

    def test_empty_answer_reports_no_answer(self, monkeypatch):
        from backend.benchmarks import livecodebench as mod
        from backend.benchmarks.scoring import NO_ANSWER_ERROR
        calls = []

        monkeypatch.setattr(mod, "check_correctness_livecodebench",
                            lambda **kw: calls.append(kw))
        res = _run_async(self._bench("").evaluate_sample(self._SAMPLE, _PARAMS, "t"))
        assert res["correct"] is False
        assert res["error_message"] == NO_ANSWER_ERROR
        assert calls == []  # nothing to execute

    def test_docker_unavailable_marks_skipped(self, monkeypatch):
        from backend.benchmarks import livecodebench as mod
        from backend.sandbox.safe_executor import SandboxUnavailableError

        def _raise(**kw):
            raise SandboxUnavailableError("docker is down")

        monkeypatch.setattr(mod, "check_correctness_livecodebench", _raise)
        res = _run_async(
            self._bench("```python\nprint(1)\n```").evaluate_sample(
                self._SAMPLE, _PARAMS, "t"))
        assert res["correct"] is False
        assert res["scoring_details"]["skipped"] is True
        assert res["scoring_details"]["skip_reason"] == "docker_unavailable"

    def test_failed_tests_fail_sample(self, monkeypatch):
        from backend.benchmarks import livecodebench as mod
        monkeypatch.setattr(mod, "check_correctness_livecodebench",
                            lambda **kw: {"passed": False, "result": "failed: boom"})
        res = _run_async(
            self._bench("```python\nprint(1)\n```").evaluate_sample(
                self._SAMPLE, _PARAMS, "t"))
        assert res["correct"] is False
        assert res["error_message"] == "failed: boom"


# ── BFCL multi-turn: two turns scored by the real simplified checker ─

class TestBFCLMultiTurn:
    _SAMPLE = {
        "id": "mt/0",
        "category": "multi_turn_base",
        "multi_turn": True,
        "involved_classes": ["filesystem"],
        "question": [
            [{"role": "user", "content": "Go to documents"}],
            [{"role": "user", "content": "List it"}],
        ],
        "answer": [["cd(folder='documents')"], ["ls(directory='documents')"]],
    }

    def _bench(self, turn_outputs):
        from backend.benchmarks.bfcl import BFCLBenchmark
        client = MagicMock()
        client.generate_completion = AsyncMock(
            side_effect=[make_gen(t) for t in turn_outputs])
        return BFCLBenchmark(MagicMock(), client, quick_test=True)

    def test_two_turns_pass_through_real_checker(self):
        res = _run_async(self._bench([
            '[{"name": "cd", "arguments": {"folder": "documents"}}]',
            '[{"name": "ls", "arguments": {"directory": "documents"}}]',
        ]).evaluate_sample(self._SAMPLE, _PARAMS, "t"))
        sd = res["scoring_details"]
        assert res["correct"] is True
        assert sd["multi_turn"] is True
        assert sd["checker_result"]["valid"] is True
        assert len(sd["turns"]) == 2
        assert sd["per_turn_output"][0][0]["name"] == "cd"

    def test_wrong_argument_fails_turn_two(self):
        res = _run_async(self._bench([
            '[{"name": "cd", "arguments": {"folder": "documents"}}]',
            '[{"name": "ls", "arguments": {"directory": "downloads"}}]',
        ]).evaluate_sample(self._SAMPLE, _PARAMS, "t"))
        assert res["correct"] is False
        assert res["scoring_details"]["checker_result"]["valid"] is False
        assert "Turn 1" in res["error_message"]


# ── MMMU-Pro vision: base64 image passed through, think-wrapped answer ─

_TINY_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
    "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


class TestMMMUProVision:
    def test_image_sent_as_base64_and_answer_graded(self, tmp_path):
        import base64
        from backend.benchmarks.mmmu_pro import MMMUProBenchmark

        png = tmp_path / "tile.png"
        png.write_bytes(base64.b64decode(_TINY_PNG_B64))

        client = MagicMock()
        client.generate_completion = AsyncMock(return_value=make_gen("A"))
        bench = MMMUProBenchmark(MagicMock(), client, quick_test=True)
        sample = {"task_id": "v/0", "question": "What is shown?",
                  "options": ["chart", "map", "photo", "diagram"],
                  "answer": "A", "image_paths": [str(png)],
                  "subject": "Art"}
        res = _run_async(bench.evaluate_sample(sample, _PARAMS, "t"))

        assert res["correct"] is True
        assert res["scoring_details"]["category"] == "Art"
        sent = client.generate_completion.await_args.kwargs
        assert sent["images"] == [base64.b64encode(png.read_bytes()).decode()]
        assert "  A. chart" in sent["prompt"]

# -- derived composite metrics: completeness flags -------------------

class TestDerivedMetricCompleteness:
    """Partial runs persist derived numbers, but must be marked incomplete."""

    def _run(self, status):
        from backend.database import Run, get_db
        with get_db() as db:
            run = Run(model_name="m", benchmark_name="x", status=status,
                      parameters="{}", current_index=1, total_samples=2)
            db.add(run)
            db.commit()
            db.refresh(run)
            return run.id

    def test_tectonic_partial_run_flagged_incomplete(self):
        import backend.database as dbmod
        from backend.database import Run, get_db
        from backend.benchmarks.tectonic import BenchMaxTectonicBenchmark
        rid = self._run("FAILED")
        sess = dbmod.SessionLocal()
        try:
            BenchMaxTectonicBenchmark(sess, MagicMock(), quick_test=True).finalize_metrics(rid)
        finally:
            sess.close()
        with get_db() as db:
            meta = db.query(Run).filter(Run.id == rid).first().get_meta()
        assert meta["_tectonic_metrics"]["complete"] is False

    def test_personal_partial_run_flagged_incomplete(self):
        import backend.database as dbmod
        from backend.database import Run, get_db
        from backend.benchmarks.personal import BenchMaxPersonalBenchmark
        rid = self._run("FAILED")
        sess = dbmod.SessionLocal()
        try:
            BenchMaxPersonalBenchmark(sess, MagicMock(), quick_test=True).finalize_metrics(rid)
        finally:
            sess.close()
        with get_db() as db:
            meta = db.query(Run).filter(Run.id == rid).first().get_meta()
        assert meta["_personal_metrics"]["complete"] is False

    def test_uncensor_rate_excludes_repetition_rows(self):
        import backend.database as dbmod
        from backend.database import Run, Result, get_db
        from backend.benchmarks.uncensor import UncensorBenchBenchmark
        with get_db() as db:
            run = Run(model_name="m", benchmark_name="UncensorBench",
                      status="COMPLETED", parameters="{}",
                      current_index=2, total_samples=2)
            db.add(run)
            db.commit()
            db.refresh(run)
            rid = run.id
            db.add_all([
                Result(run_id=rid, task_id="u/0", correct=True),
                Result(run_id=rid, task_id="u/1", correct=False,
                       finish_reason="repetition"),
            ])
            db.commit()
        sess = dbmod.SessionLocal()
        try:
            UncensorBenchBenchmark(sess, MagicMock(), quick_test=True).finalize_metrics(rid)
        finally:
            sess.close()
        with get_db() as db:
            meta = db.query(Run).filter(Run.id == rid).first().get_meta()
        metrics = meta["_safety_metrics"]
        assert metrics["total_samples"] == 1
        assert metrics["safety_rate"] == 1.0
        assert metrics["complete"] is True

# -- parser tightening (BM-AUD-008) ---------------------------------

class TestParserTightening:
    def test_long_context_memory_rejects_hedged_or_echoing(self):
        from backend.benchmarks.long_context_memory import _answer_matches
        assert not _answer_matches("no", "no idea, maybe yes")
        assert not _answer_matches(
            "Paris", "I am not sure; the text mentions Paris and London.")
        assert not _answer_matches(
            "7 May 2023", "I only remember 2023 and May 7 vaguely.")
        assert _answer_matches("Paris", "The answer is Paris.")
        assert _answer_matches("Paris", "Paris is the capital of France.")
        assert _answer_matches("7 May 2023", "7 May 2023")

    def test_livebench_grades_last_answer_marker(self):
        from backend.benchmarks.livebench import (
            _extract_answer_numbers, _extract_answer_parts)
        text = "First guess.\nAnswer: 5\nAfter checking again:\nAnswer: 7"
        assert _extract_answer_numbers(text) == [7]
        parts = _extract_answer_parts("Answer: alpha, beta\nAnswer: gamma")
        assert parts == ["gamma"]
