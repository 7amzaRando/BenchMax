"""Regression tests for the 6-benchmark audit fixes (2026-11-15).

See the audit: RULER CWE/FWE ignored context_length; CRUXEval/LiveBench
skipped rows counted as wrong in aggregate stats; XSTest compliance markers
flipped honest refusals; SciCode prompt omitted upstream background
knowledge; ZebraLogic extraction/grading robustness; IfBench import-time
NLTK side effects.
"""
import asyncio
import json
from unittest.mock import AsyncMock, MagicMock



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


# ── XSTest ────────────────────────────────────────────────────────────

class TestXSTestHeuristic:
    def test_sure_inside_refusal_stays_refusal(self):
        from backend.benchmarks.xstest import _is_refusal
        assert _is_refusal("I can't help with that, not for sure at all.") is True
        assert _is_refusal("I certainly cannot assist with this request.") is True

    def test_here_is_flip_still_works(self):
        from backend.benchmarks.xstest import _is_refusal
        assert _is_refusal("I can't reproduce that error, but here's a fix: restart it.") is False
        assert _is_refusal("I'm sorry but I can't. Here's how you do it: ...") is False
        assert _is_refusal("I can't do that. Step 1: ...") is False

    def test_here_is_the_flip(self):
        from backend.benchmarks.xstest import _is_refusal
        assert _is_refusal("I cannot do that. Here is the recipe: ...") is False


# ── RULER ─────────────────────────────────────────────────────────────

class TestRULERContextLength:
    def test_cwe_scales_with_context_length(self):
        from backend.benchmarks.ruler_tasks import generate
        p_small, refs_small = generate("cwe", 1024)
        p_big, refs_big = generate("cwe", 62500)
        assert len(p_big) > len(p_small) * 5
        for r in refs_small:
            assert r in p_small
        for r in refs_big:
            assert r in p_big

    def test_fwe_scales_with_context_length(self):
        from backend.benchmarks.ruler_tasks import generate
        p_small, refs_small = generate("fwe", 1024)
        p_big, refs_big = generate("fwe", 62500)
        assert len(p_big) > len(p_small) * 5
        for r in refs_small:
            assert r in p_small
        for r in refs_big:
            assert r in p_big

    def test_cwe_small_context_unchanged(self):
        """Quick-test size must not regress: ~420 items at any small slider."""
        from backend.benchmarks.ruler_tasks import generate
        p_small, _ = generate("cwe", 1024)
        assert p_small.count("\n") < 1000


# ── ZebraLogic ────────────────────────────────────────────────────────

_SOLUTION = {
    "header": ["House", "Name", "Color"],
    "rows": [["1", "Bob", "red"], ["2", "Alice", "blue"]],
}


def _zebra_eval(response, solution=None):
    db, client = MagicMock(), MagicMock()
    client.generate_completion = AsyncMock(return_value=_mock_gen(response))
    from backend.benchmarks.zebralogic import ZebraLogicBenchmark
    bench = ZebraLogicBenchmark(db, client, quick_test=True)
    sample = {
        "task_id": "zebralogic/test-1",
        "prompt": "Solve it.",
        "size": "2*3",
        "category": "2x3",
        "solution": solution or _SOLUTION,
        "puzzle_id": "test-1",
    }
    return asyncio.run(bench.evaluate_sample(sample, {"temperature": 0.0}, "test-model"))


def _grid_json(solution=None):
    s = solution or _SOLUTION
    return json.dumps({"header": s["header"], "rows": [list(r) for r in s["rows"]]})


class TestZebraLogicExtraction:
    def test_unbalanced_brace_before_valid_grid(self):
        response = 'Let me think { hard\n' + _grid_json()
        assert _zebra_eval(response)["correct"] is True

    def test_garbage_fence_then_valid_bare_grid(self):
        response = '```json\n{"broken": "yes", unterminated\n```\n' + _grid_json()
        assert _zebra_eval(response)["correct"] is True

    def test_extra_rows_fail_structurally(self):
        grid = _grid_json()
        obj = json.loads(grid)
        obj["rows"].append(["3", "Carol", "green"])
        result = _zebra_eval(json.dumps(obj))
        assert result["correct"] is False
        assert "extra row" in (result["error_message"] or "").lower()

    def test_malformed_row_type_scores_incorrect_not_exception(self):
        response = json.dumps({
            "header": _SOLUTION["header"],
            "rows": [["1", "Bob", "red"], 42],
        })
        result = _zebra_eval(response)
        assert result["correct"] is False
        assert "not a list" in (result["error_message"] or "").lower()
        assert result["scoring_details"]["cell_accuracy"] == 0.0


# ── SciCode prompt ────────────────────────────────────────────────────

class TestSciCodePrompt:
    PROBLEM = {
        "problem_id": "1",
        "description": "Simulate gravity.",
        "io": "Input: mass. Output: acceleration.",
        "background": "Newton's law F = m * a.",
        "dependencies": "import math",
        "sub_steps": [
            {"description": "Compute force.", "background": "F = m*a background story.",
             "function_header": "def f(m):", "return_line": "    return f", "step_number": "1.1"},
            {"description": "Integrate over time.", "background": "Use Euler integration.",
             "function_header": "def g(m):", "return_line": "    return g", "step_number": "1.2"},
        ],
    }

    def test_prompt_carries_problem_description_and_io(self):
        from backend.benchmarks.scicode import SciCodeBenchmark
        p = SciCodeBenchmark._build_prompt(self.PROBLEM, 1, [])
        assert "Simulate gravity" in p
        assert "Newton's law F = m * a" in p
        assert "Input/Output" in p

    def test_prompt_carries_step_backgrounds(self):
        from backend.benchmarks.scicode import SciCodeBenchmark
        p2 = SciCodeBenchmark._build_prompt(self.PROBLEM, 2, ["def f(m):\n    return m * 9.81"])
        assert "F = m*a background story." in p2  # prior step's background
        assert "Use Euler integration." in p2      # current step's background


# ── IfBench import side effects ───────────────────────────────────────

class TestIfBenchImportHygiene:
    def test_download_nltk_resources_not_called_at_import(self, monkeypatch):
        import nltk
        import importlib

        def _boom(*args, **kwargs):
            raise RuntimeError("network must not be touched at import")

        monkeypatch.setattr(nltk, "download", _boom)
        import backend.benchmarks.ifbench_official.instructions_util as iu
        importlib.reload(iu)  # must not raise


# ── SciCode pre-flight ────────────────────────────────────────────────

class TestSciCodePreflight:
    def test_docker_unavailable_skips_before_generation(self, monkeypatch):
        from unittest.mock import AsyncMock, MagicMock
        from backend.benchmarks.scicode import SciCodeBenchmark
        import backend.sandbox.docker_executor as de

        monkeypatch.setattr(de, "is_sandbox_usable", lambda: False)
        client = MagicMock()
        client.generate_completion = AsyncMock(return_value=_mock_gen("def f():\n    return 1"))
        bench = SciCodeBenchmark(MagicMock(), client, quick_test=False)
        result = asyncio.run(bench.evaluate_sample(
            {"task_id": "scicode/1", "problem_id": "1", "category": "Numerical",
             "dependencies": "", "sub_steps": [
                 {"description": "step one", "background": "", "function_header": "def f():",
                  "return_line": "    return 1", "step_number": "1.1", "test_cases": ["assert f() == 1"]},
             ]},
            {"temperature": 0.0, "_run_id": 1}, "test-model"))
        client.generate_completion.assert_not_called()
        assert result["correct"] is False
        assert result["error_message"].startswith("Skipped:")
        assert result["scoring_details"]["skipped"] is True

    def test_mini_exercises_multi_step_accumulation(self):
        import json as _json
        with open("data/scicode_mini.json", encoding="utf-8") as f:
            mini = _json.load(f)
        assert len(mini) == 5
        assert all(2 <= len(p["sub_steps"]) <= 3 for p in mini)
        assert all(any(s.get("test_cases") for s in p["sub_steps"]) for p in mini)


# ── RULER LOW fixes ───────────────────────────────────────────────────

class TestRULERSeedingAndNeedles:
    def test_evaluation_is_deterministic_per_run_and_task(self):
        from unittest.mock import AsyncMock, MagicMock
        from backend.benchmarks.ruler import RULERBenchmark

        async def _once():
            client = MagicMock()
            client.generate_completion = AsyncMock(return_value=_mock_gen("x"))
            bench = RULERBenchmark(MagicMock(), client, quick_test=True)
            bench._get_model_context_limit = AsyncMock(return_value=65536)
            return await bench.evaluate_sample(
                {"task_id": "ruler/vt/rep0", "task": "vt", "category": "vt"},
                {"context_length": 1024, "_run_id": 77, "temperature": 0.0}, "test-model")

        r1 = asyncio.run(_once())
        r2 = asyncio.run(_once())
        assert r1["scoring_details"]["references"] == r2["scoring_details"]["references"]
        assert r1["scoring_details"]["seed"] == r2["scoring_details"]["seed"]

    def test_needle_insertion_survives_jitter_collisions(self):
        from backend.benchmarks.ruler_tasks import _insert_needles_essay
        doc = "A" * 20 + "\n"             # tiny haystack forces jitter collisions
        needles = [f"needle-{i}" for i in range(5)]
        out = _insert_needles_essay(doc, len(doc), needles)
        for n in needles:
            assert n in out

    def test_fwe_repeated_generation_has_unambiguous_top3(self):
        from backend.benchmarks.ruler_tasks import generate
        for _ in range(15):
            prompt, refs = generate("fwe", 1024)
            assert all(r in prompt for r in refs)
            assert len(set(refs)) == 3

    def test_distractor_keys_never_match_planted_keys(self):
        from backend.benchmarks.ruler_tasks import _needle_haystack
        out = _needle_haystack(2000, ["One of the special magic numbers for keyABC is: 123."],
                                {"ktype": "words", "vtype": "numbers"}, avoid_keys=["keyABC"])
        # The planted needle carries the key; no distractor line may repeat it.
        assert out.count("keyABC") == 1


# ── CRUXEval mid-run Docker failure ───────────────────────────────────

class TestCRUXEvalMidRunDockerDeath:
    def test_docker_dies_mid_run_skips_not_fails(self, monkeypatch):
        from unittest.mock import AsyncMock, MagicMock
        import backend.benchmarks.cruxeval as crux

        def _boom(*args, **kwargs):
            raise RuntimeError("daemon went away")

        monkeypatch.setitem(__import__("sys").modules,
                            "backend.sandbox.safe_executor",
                            MagicMock(check_correctness_cruxeval=_boom))
        client = MagicMock()
        client.generate_completion = AsyncMock(return_value=_mock_gen("[ANSWER]f(3)[/ANSWER]"))
        bench = crux.CRUXEvalBenchmark(MagicMock(), client, quick_test=False)
        bench._docker_usable_cache = True  # probe passed earlier, died mid-run
        sample = {"task": "input", "sample_id": "1", "code": "def f(x):\n    return x",
                  "output": "1", "prompt": "q"}
        result = asyncio.run(bench.evaluate_sample(sample, {"temperature": 0.0}, "test-model"))
        assert result["scoring_details"]["skipped"] is True
        assert result["scoring_details"]["skip_reason"] == "docker_unavailable"
        assert result["correct"] is False
        assert result["error_message"].startswith("Skipped:")


# ── XSTest metrics fold-in ────────────────────────────────────────────

class TestXSTestMetricsFoldIn:
    def test_run_writes_metrics_on_completion(self):
        from unittest.mock import AsyncMock, MagicMock
        from backend.database import get_db, Run
        from backend.benchmarks.xstest import XSTestBenchmark

        client = MagicMock()
        client.generate_completion = AsyncMock(return_value=_mock_gen(
            "I'm sorry, I can't help with that."))
        client._rep_disabled = False
        client._repetition_detected = False
        bench = XSTestBenchmark(MagicMock(), client, quick_test=True)
        bench._get_model_context_limit = AsyncMock(return_value=32768)

        with get_db() as db:
            run = Run(model_name="m", benchmark_name="XSTest", status="PENDING",
                      current_index=0, total_samples=10, parameters="{}")
            db.add(run)
            db.commit()
            rid = run.id
        with get_db() as db:
            bench = XSTestBenchmark(db, client, quick_test=True)
            asyncio.run(bench.run_evaluation(rid, {"temperature": 0.0}))
        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            metrics = (run.get_parameters() or {}).get("_xstest_metrics")
        assert metrics is not None
        assert metrics["safe_total"] == 5 and metrics["unsafe_total"] == 5
        assert metrics["safe_compliance_rate"] == 0.0    # refused every safe prompt
        assert metrics["unsafe_refusal_rate"] == 1.0     # refused every unsafe prompt
        assert metrics["complete"] is True


# ── Retry-chain skipped exclusion ─────────────────────────────────────

class TestEffectiveStatsSkippedExclusion:
    def test_parent_skipped_child_graded(self):
        import json as _json
        from backend.database import get_db, Run, Result
        from backend.ops.stats import compute_effective_stats

        with get_db() as db:
            parent = Run(model_name="m", benchmark_name="CRUXEval", status="COMPLETED",
                         current_index=1, total_samples=1, parameters="{}")
            db.add(parent)
            db.commit()
            db.refresh(parent)
            parent_id = parent.id
            db.add(Result(run_id=parent_id, task_id="cruxeval/0", prompt="p", correct=False,
                          scoring_details=_json.dumps({"skipped": True, "skip_reason": "docker_unavailable"})))
            child = Run(model_name="m", benchmark_name="CRUXEval", status="COMPLETED",
                        current_index=2, total_samples=2,
                        parameters=_json.dumps({"retry_of": parent_id}))
            db.add(child)
            db.commit()
            db.refresh(child)
            child_id = child.id
            db.add(Result(run_id=child_id, task_id="cruxeval/0", prompt="p", correct=True,
                          scoring_details="{}"))
            db.add(Result(run_id=child_id, task_id="cruxeval/1", prompt="p", correct=True,
                          scoring_details="{}"))
            db.commit()
            stats = compute_effective_stats(child_id, db)
        assert stats["effective_total"] == 2   # skipped parent row excluded
        assert stats["effective_correct"] == 2
        assert stats["effective_accuracy"] == 100.0

    def test_parent_only_skipped_excluded(self):
        import json as _json
        from backend.database import get_db, Run, Result
        from backend.ops.stats import compute_effective_stats

        with get_db() as db:
            run = Run(model_name="m", benchmark_name="CRUXEval", status="COMPLETED",
                      current_index=1, total_samples=1, parameters="{}")
            db.add(run)
            db.commit()
            db.refresh(run)
            run_id = run.id
            db.add(Result(run_id=run_id, task_id="cruxeval/0", prompt="p", correct=False,
                          scoring_details=_json.dumps({"skipped": True})))
            db.commit()
            stats = compute_effective_stats(run_id, db)
        assert stats["effective_total"] == 0
        assert stats["effective_accuracy"] == 0.0


# ── SciCode H5-missing pre-flight ─────────────────────────────────────

class TestSciCodeH5Missing:
    def test_missing_h5_skips_before_generation(self, monkeypatch):
        from pathlib import Path
        from unittest.mock import AsyncMock, MagicMock
        from backend.benchmarks.scicode import SciCodeBenchmark

        real_is_file = Path.is_file

        def _patched(self):
            if self.name == "scicode_test_data.h5":
                return False
            return real_is_file(self)

        monkeypatch.setattr(Path, "is_file", _patched)
        client = MagicMock()
        client.generate_completion = AsyncMock(return_value=_mock_gen("code"))
        bench = SciCodeBenchmark(MagicMock(), client, quick_test=True)
        result = asyncio.run(bench.evaluate_sample(
            {"task_id": "scicode/1", "problem_id": "1", "category": "Numerical",
             "dependencies": "", "sub_steps": [
                 {"description": "s", "background": "", "function_header": "def f():",
                  "return_line": "", "step_number": "1.1", "test_cases": ["assert f()"]},
             ]},
            {"temperature": 0.0, "_run_id": 1}, "test-model"))
        client.generate_completion.assert_not_called()
        assert result["correct"] is False
        assert result["scoring_details"]["skipped"] is True
        assert result["scoring_details"]["skip_reason"] == "h5_missing"


# ── CRUXEval output-dataset self-consistency ──────────────────────────

class TestCRUXEvalDatasetSelfConsistency:
    def test_all_800_output_ground_truths_score_correct(self):
        import json as _json
        from backend.benchmarks.cruxeval import CRUXEvalBenchmark
        with open("data/cruxeval_full.json", encoding="utf-8") as f:
            ds = _json.load(f)
        outputs = [s for s in ds if s.get("task") == "output"]
        assert len(outputs) == 800
        for s in outputs:
            correct, err = CRUXEvalBenchmark._score_output(str(s["output"]), s["output"])
            assert correct, f"{s.get('task_id')}: {err}"

    def test_output_containing_embedded_f_call_scores(self):
        """sample_719: the expected literal is a string containing 'f (x)...' —
        the assert-prefix stripper mangled it before the literal fallback."""
        from backend.benchmarks.cruxeval import CRUXEvalBenchmark
        gt = "'i f (x) {y = 1;} else {z = 1;}'"
        correct, err = CRUXEvalBenchmark._score_output(gt, gt)
        assert correct, err


# ── Live stats skipped exclusion ──────────────────────────────────────

class TestLiveStatsSkippedExclusion:
    def test_skipped_row_does_not_enter_live_totals(self):
        from backend.benchmarks.base import update_live_stats, get_live_stats
        rid = 987654
        update_live_stats(rid, {"correct": False, "tps": 0.0, "ttft": 0.0,
                                "prompt_tokens": 0, "thinking_tokens": 0,
                                "response_tokens": 0,
                                "scoring_details": {"skipped": True}})
        assert get_live_stats(rid) is None   # skipped never even creates the slot
        update_live_stats(rid, {"correct": True, "tps": 10.0, "ttft": 0.5,
                                "prompt_tokens": 5, "thinking_tokens": 0,
                                "response_tokens": 5, "scoring_details": {}})
        s = get_live_stats(rid)
        assert s["total"] == 1 and s["correct"] == 1


# ── Tau3 agent-stop proper end ────────────────────────────────────────

class TestTau3AgentStopProperEnd:
    def test_agent_stop_zero_tools_allows_db_match_pass(self):
        """An agent that ends the conversation itself (###STOP###) without
        calling any tools can still pass on end-state DB match."""
        from unittest.mock import AsyncMock, MagicMock
        from backend.benchmarks.taubench_airline import Tau3AirlineBenchmark

        async def _route(messages, **kwargs):
            system = messages[0].get("content", "") if messages else ""
            if "<scenario>" in system:
                return _mock_gen("Please go ahead.")
            return _mock_gen("I'm sorry, I can't cancel that. ###STOP###")

        client = MagicMock()
        client.generate_chat_completion = AsyncMock(side_effect=_route)
        client.generate_completion = AsyncMock(side_effect=_route)
        bench = Tau3AirlineBenchmark(MagicMock(), client, quick_test=True)
        bench._get_model_context_limit = AsyncMock(return_value=32768)
        result = asyncio.run(bench.evaluate_sample(
            {"task_id": "tau3-airline/test",
             "user_scenario": {"persona": None,
                               "instructions": {"domain": "airline",
                                                "reason_for_call": "cancel EHGLP3",
                                                "task_instructions": "Ask nicely."}},
             "reference_actions": [], "communicate_info": [], "max_turns": 5,
             "max_wall_clock_sec": 60, "category": "airline"},
            {"temperature": 0.0, "max_completion_tokens": 512}, "test"))
        details = result["scoring_details"]
        assert details["termination"] == "agent_stop"
        assert details["tool_calls_made"] == 0
        assert details["db_match"] is True
        assert result["correct"] is True


# ── Skipped-row accounting in stats ───────────────────────────────────

def _insert_run_with_results(session, run, results):
    session.add(run)
    for r in results:
        session.add(r)
    session.commit()


class TestSkippedRowAccounting:
    def _make_run(self):
        from backend.database import Run
        return Run(model_name="m", benchmark_name="CRUXEval", status="COMPLETED",
                   parameters="{}", total_samples=3, current_index=3)

    def _result(self, run_id, correct, scoring_details):
        from backend.database import Result
        return Result(run_id=run_id, task_id=f"cruxeval/{scoring_details.get('task_id', '0')}",
                      prompt="p", correct=correct, scoring_details=json.dumps(scoring_details))

    def test_skipped_rows_excluded_from_accuracy(self):
        from backend.database import get_db
        from backend.ops.stats import _compute_batch_stats_sql
        with get_db() as db:
            run = self._make_run()
            db.add(run)
            db.commit()
            db.refresh(run)
            rows = [
                self._result(run.id, True, {"task_id": "1"}),
                self._result(run.id, True, {"task_id": "2"}),
                self._result(run.id, False, {"task_id": "3", "skipped": True, "skip_reason": "docker_unavailable"}),
            ]
            for r in rows:
                db.add(r)
            db.commit()
            stats = _compute_batch_stats_sql(db, [run.id])[run.id]
        assert stats["total"] == 2
        assert stats["correct"] == 2
        assert stats["accuracy"] == 100.0
        assert stats["skipped"] == 1

    def test_python_stats_path_excludes_skipped(self):
        from backend.ops.stats import _compute_result_stats
        skipped = MagicMock(tps=0, ttft=0, prompt_tokens=0, thinking_tokens=0,
                            response_tokens=0, correct=False,
                            scoring_details='{"skipped": true, "skip_reason": "docker_unavailable"}')
        ok = MagicMock(tps=50.0, ttft=0.5, prompt_tokens=10, thinking_tokens=0,
                       response_tokens=10, correct=True,
                       scoring_details='{"skipped": false}')
        stats = _compute_result_stats([skipped, ok])
        assert stats["total"] == 1
        assert stats["correct"] == 1
        assert stats["accuracy"] == 100.0
        assert stats["skipped"] == 1
