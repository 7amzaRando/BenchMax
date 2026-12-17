"""Paired HumanEval / HumanEval+ runs: one generation pass, two scores.

Selecting either benchmark starts two linked Run rows. The primary generates
once per task; the companion reuses that generation and only pays for its own
grader. These tests pin the expansion/dedup rules, the shared-generation cache
(including anti-loop state), and the lifecycle wiring.
"""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.benchmarks import humaneval_shared
from backend.benchmarks.humaneval import HumanEvalBenchmark
from backend.benchmarks.humaneval_plus import HumanEvalPlusBenchmark
from backend.ops import bench as bench_ops
from backend.ops import lifecycle
from backend.ops.run_options import RunOptions


TOKEN = "test-pair-token"


@pytest.fixture(autouse=True)
def _clean_cache():
    humaneval_shared.clear(TOKEN)
    yield
    humaneval_shared.clear("pair-primary")
    humaneval_shared.clear(TOKEN)


def _gen(text: str) -> dict:
    return {
        "raw_response": text,
        "answer_content": text,
        "thinking_content": "",
        "elapsed_time": 1.0,
        "tps": 42.0,
        "ttft": 0.2,
        "prompt_tokens": 10,
        "response_tokens": 20,
        "thinking_tokens": 0,
    }


def _sample() -> dict:
    return {
        "task_id": "HumanEval/0",
        "prompt": "def double(x):\n",
        "entry_point": "double",
        "test": "def check(candidate):\n    assert candidate(2) == 4\n",
        "base_input": [[2]],
        "plus_input": [[3]],
        "canonical_solution": "    return x * 2\n",
        "atol": 1e-6,
    }


def _verdict() -> dict:
    return {
        "correct": True, "error": None,
        "sanitized_code": "def double(x):\n    return x * 2",
        "base_status": "pass", "plus_status": "pass",
        "base_failed": 0, "plus_failed": 0,
        "base_inputs": 1, "plus_inputs": 1, "atol": 1e-6,
        "min_time_limit": 4.0, "gt_time_limit_factor": 4.0,
        "suite_timeout": 61.0, "dataset_hash": "abc", "backend": "docker",
    }


class TestPairExpansion:
    def test_each_pair_appears_once_in_first_seen_order(self):
        assert bench_ops.expand_paired_benchmarks(["HumanEval"]) == ["HumanEval", "HumanEval+"]
        assert bench_ops.expand_paired_benchmarks(["HumanEval+"]) == ["HumanEval+", "HumanEval"]
        assert bench_ops.expand_paired_benchmarks(
            ["MMLU-Pro", "HumanEval", "HumanEval+", "AIME"]
        ) == ["MMLU-Pro", "HumanEval", "HumanEval+", "AIME"]
        assert bench_ops.expand_paired_benchmarks(["HumanEval+", "HumanEval"]) == [
            "HumanEval+", "HumanEval"
        ]

    def test_first_selected_member_is_primary(self):
        assert bench_ops.paired_role_map(["HumanEval+", "HumanEval"]) == {
            "HumanEval+": "primary", "HumanEval": "secondary",
        }
        assert bench_ops.paired_role_map(["HumanEval", "HumanEval+"]) == {
            "HumanEval": "primary", "HumanEval+": "secondary",
        }
        assert bench_ops.paired_role_map(["AIME"]) == {}


class TestGenerationCache:
    def test_store_get_clear_and_config_fingerprint(self):
        params = {"temperature": 0.0, "max_completion_tokens": 2048}
        key = humaneval_shared.entry_key("HumanEval/0", "f",
                                         humaneval_shared.config_digest(params))
        humaneval_shared.store(TOKEN, key, {"generation": _gen("answer")})
        assert humaneval_shared.get(TOKEN, key)["generation"]["raw_response"] == "answer"
        other = humaneval_shared.entry_key("HumanEval/0", "f",
                                           humaneval_shared.config_digest(
                                               {**params, "temperature": 0.7}))
        assert humaneval_shared.get(TOKEN, other) is None
        # Genuinely different questions (mini task 1) must not reuse a generation.
        other = humaneval_shared.entry_key("HumanEval/1", "separate_paren_groups",
                                           humaneval_shared.config_digest(params))
        assert humaneval_shared.get(TOKEN, other) is None
        humaneval_shared.clear(TOKEN)
        assert humaneval_shared.get(TOKEN, key) is None

    def test_entries_do_not_leak_between_pairs(self):
        key = humaneval_shared.entry_key("HumanEval/0", "def f():\n", "cfg")
        humaneval_shared.store(TOKEN, key, {"generation": _gen("a")})
        assert humaneval_shared.get("another-token", key) is None


class TestPairedGeneration:
    def test_primary_stores_generation_and_repetition_state(self):
        sample = _sample()
        params = {"_he_pair_token": "pair-primary", "_he_pair_role": "primary",
                  "temperature": 0.0}
        gen = _gen("```python\ndef double(x):\n    return x * 2\n```")
        client = MagicMock()
        client.generate_completion = AsyncMock(return_value=gen)
        client._repetition_detected = True
        client._rep_trigger = {"strategy": "A", "phase": "answer", "consecutive": 2}
        bench = HumanEvalBenchmark(MagicMock(), client)

        with patch("backend.benchmarks.humaneval.check_correctness_humaneval",
                   return_value={"passed": True, "result": "passed"}):
            asyncio.run(bench.evaluate_sample(sample, params, "model"))

        key = humaneval_shared.entry_key(
            sample["task_id"], sample["entry_point"], humaneval_shared.config_digest(params))
        payload = humaneval_shared.get("pair-primary", key)
        assert payload is not None
        assert payload["generation"] is gen
        assert payload["repetition"] is True
        assert payload["rep_trigger"]["strategy"] == "A"
        # Primary never clears a pair still needed by its companion.
        bench.cleanup()
        assert humaneval_shared.get("pair-primary", key) is not None

    def test_companion_reuses_generation_without_calling_model(self):
        sample = _sample()
        params = {"_he_pair_token": TOKEN, "_he_pair_role": "secondary",
                  "temperature": 0.0}
        gen = _gen("```python\ndef double(x):\n    return x * 2\n```")
        key = humaneval_shared.entry_key(
            sample["task_id"], sample["entry_point"], humaneval_shared.config_digest(params))
        humaneval_shared.store(TOKEN, key, {
            "generation": gen, "repetition": False, "rep_trigger": None,
        })
        client = MagicMock()
        client.generate_completion = AsyncMock(return_value=_gen("NOT USED"))
        bench = HumanEvalPlusBenchmark(MagicMock(), client)

        with patch("backend.benchmarks.humaneval_plus.grade", return_value=_verdict()) as grader:
            result = asyncio.run(bench.evaluate_sample(sample, params, "model"))

        client.generate_completion.assert_not_called()
        grader.assert_called_once()
        assert result["raw_response"] == gen["raw_response"]
        assert result["correct"] is True
        assert result["scoring_details"]["category"] == "HumanEval+"
        # Companion releases the cached generations when it finishes.
        bench.cleanup()
        assert humaneval_shared.get(TOKEN, key) is None

    def test_companion_inherits_primary_anti_loop_flag(self):
        sample = _sample()
        params = {"_he_pair_token": TOKEN, "_he_pair_role": "secondary"}
        gen = _gen("```python\ndef double(x):\n    return x * 2\n```")
        key = humaneval_shared.entry_key(
            sample["task_id"], sample["entry_point"], humaneval_shared.config_digest(params))
        trigger = {"strategy": "C", "phase": "answer", "consecutive": 2}
        humaneval_shared.store(TOKEN, key, {
            "generation": gen, "repetition": True, "rep_trigger": trigger,
        })
        client = MagicMock()
        client.generate_completion = AsyncMock(return_value=_gen("NOT USED"))
        bench = HumanEvalPlusBenchmark(MagicMock(), client)

        with patch("backend.benchmarks.humaneval_plus.grade", return_value=_verdict()):
            asyncio.run(bench.evaluate_sample(sample, params, "model"))

        assert client._repetition_detected is True
        assert client._rep_trigger == trigger


class _CountingClient:
    """Fake LM Studio client that records every generation request."""

    def __init__(self):
        self.calls = []
        self._repetition_detected = False
        self._rep_trigger = None
        self._rep_disabled = False

    async def generate_completion(self, prompt, **kwargs):
        self.calls.append(prompt)
        return _gen("```python\ndef answer(x):\n    return x\n```")


def _insert_pair(db, token: str) -> tuple[int, int]:
    from backend.database import Run

    primary = Run(model_name="m", benchmark_name="HumanEval", status="PENDING",
                  batch_id=token, parameters=json.dumps({
                      "_he_pair_token": token, "_he_pair_role": "primary",
                      "quick_test": True, "temperature": 0.0,
                  }))
    db.add(primary)
    db.commit()
    db.refresh(primary)
    secondary = Run(model_name="m", benchmark_name="HumanEval+", status="PENDING",
                    batch_id=token, parameters=json.dumps({
                        "_he_pair_token": token, "_he_pair_role": "secondary",
                        "_he_pair_primary_id": primary.id,
                        "quick_test": True, "temperature": 0.0,
                    }))
    db.add(secondary)
    db.commit()
    db.refresh(secondary)
    return primary.id, secondary.id


class TestPairedRunIntegration:
    def test_companion_reuses_generations_across_real_runs(self):
        """The full runner loop: primary generates once, companion replays."""
        from backend.database import Run, get_db, Result

        token = TOKEN
        with get_db() as db:
            primary_id, secondary_id = _insert_pair(db, token)

        primary_client = _CountingClient()
        secondary_client = _CountingClient()

        with patch("backend.benchmarks.humaneval.check_correctness_humaneval",
                   return_value={"passed": True, "result": "passed"}), \
             patch("backend.benchmarks.humaneval_plus.grade", return_value=_verdict()), \
             patch("backend.sandbox.docker_executor.is_sandbox_usable_cached",
                   return_value=True):
            with get_db() as db:
                primary = HumanEvalBenchmark(db, primary_client, quick_test=True)
                asyncio.run(primary.run_evaluation(primary_id, {
                    "_he_pair_token": token, "_he_pair_role": "primary",
                    "quick_test": True, "temperature": 0.0,
                }))
            with get_db() as db:
                secondary = HumanEvalPlusBenchmark(db, secondary_client,
                                                   quick_test=True)
                asyncio.run(secondary.run_evaluation(secondary_id, {
                    "_he_pair_token": token, "_he_pair_role": "secondary",
                    "quick_test": True, "temperature": 0.0,
                }))

        with get_db() as db:
            run_a = db.query(Run).filter(Run.id == primary_id).first()
            run_b = db.query(Run).filter(Run.id == secondary_id).first()
            results_a = {r.task_id: r for r in db.query(Result).filter(
                Result.run_id == primary_id).all()}
            results_b = {r.task_id: r for r in db.query(Result).filter(
                Result.run_id == secondary_id).all()}

        assert run_a.status == "COMPLETED"
        assert run_b.status == "COMPLETED"
        assert len(results_a) == 5 and len(results_b) == 5
        # The model is asked once per task for the primary...
        assert len(primary_client.calls) == 5
        # ...and the companion only re-asks where the hand-written mini
        # datasets genuinely differ (HumanEval/1 asks another function).
        assert len(secondary_client.calls) == 1
        for task_id, row in results_b.items():
            if task_id != "HumanEval/1":
                assert row.raw_response == results_a[task_id].raw_response
        # Companion releases the shared generations when it finishes.
        assert humaneval_shared.get(token, "anything") is None


class TestBackfill:
    def _source(self, db, quick: bool = True):
        from backend.database import Run, Result

        run = Run(model_name="m", benchmark_name="HumanEval", status="COMPLETED",
                  current_index=5, total_samples=5,
                  parameters=json.dumps({"quick_test": quick, "temperature": 0.0}))
        db.add(run)
        db.commit()
        db.refresh(run)
        for i in range(5):
            db.add(Result(
                run_id=run.id, task_id=f"HumanEval/{i}",
                prompt="p", raw_response="```python\ndef answer(x):\n    return x\n```",
                extracted_code="def answer(x):\n    return x", correct=True,
                elapsed_time=1.0, tps=40.0, ttft=0.1,
                thinking_tokens=0, response_tokens=10, prompt_tokens=20,
            ))
        db.commit()
        return run.id

    def test_backfill_creates_one_companion_and_scores_it(self):
        from backend.database import Run, Result, get_db
        from backend.ops import pair_backfill

        with get_db() as db:
            source_id = self._source(db)

        with get_db() as db:
            jobs = pair_backfill.find_backfill_jobs(db)
        assert jobs == [(source_id, None)]

        with patch("backend.benchmarks.humaneval_plus.grade",
                   return_value=_verdict()) as grader, \
             patch("backend.sandbox.docker_executor.is_sandbox_usable",
                   return_value=True), \
             patch("backend.sandbox.docker_executor.is_sandbox_usable_cached",
                   return_value=True):
            assert pair_backfill._backfill_one(source_id, None) is True

        with get_db() as db:
            companions = db.query(Run).filter(Run.benchmark_name == "HumanEval+").all()
            assert len(companions) == 1
            companion = companions[0]
            params = companion.get_parameters()
            assert params["_he_backfill_of"] == source_id
            assert params["_he_pair_primary_id"] == source_id
            assert companion.status == "COMPLETED"
            rows = db.query(Result).filter(Result.run_id == companion.id).all()
            # Four tasks replay the stored generation; the quick-test mini
            # dataset asks a different question for HumanEval/1, so that one
            # fails with a clear message instead of being misgraded.
            assert len(rows) == 5
            failed = [r for r in rows if r.error_message]
            assert len(failed) == 1
            assert failed[0].task_id == "HumanEval/1"
            assert "no stored generation" in failed[0].error_message
            assert grader.call_count == 4

            # Idempotent: nothing left to do on the next pass.
            assert pair_backfill.find_backfill_jobs(db) == []

    def test_halted_backfill_companion_is_not_retried(self):
        from backend.database import Run, get_db
        from backend.ops import pair_backfill

        with get_db() as db:
            source_id = self._source(db)
            halted = Run(model_name="m", benchmark_name="HumanEval+",
                         status="HALTED", parameters=json.dumps({
                             "_he_backfill_of": source_id,
                             "_he_pair_primary_id": source_id,
                             "_he_pair_role": "secondary",
                         }))
            db.add(halted)
            db.commit()
            assert pair_backfill.find_backfill_jobs(db) == []

    def test_live_pair_companion_is_not_retried(self):
        from backend.database import Run, get_db
        from backend.ops import pair_backfill

        with get_db() as db:
            source_id = self._source(db)
            failed = Run(model_name="m", benchmark_name="HumanEval+",
                         status="FAILED", parameters=json.dumps({
                             "_he_pair_primary_id": source_id,
                             "_he_pair_role": "secondary",
                         }))
            db.add(failed)
            db.commit()
            assert pair_backfill.find_backfill_jobs(db) == []

    def test_env_kill_switch(self, monkeypatch):
        from backend.ops import pair_backfill

        monkeypatch.setenv("BENCHMAX_PAIR_BACKFILL", "false")
        assert pair_backfill.backfill_enabled() is False
        assert pair_backfill.start_pair_backfill() is None
        monkeypatch.setenv("BENCHMAX_PAIR_BACKFILL", "true")
        assert pair_backfill.backfill_enabled() is True
        with patch.object(pair_backfill, "_worker") as worker:
            thread = pair_backfill.start_pair_backfill()
        thread.join(timeout=5)
        worker.assert_called_once()


class TestChainSkipsUnavailableCompanion:
    def test_companion_is_skipped_when_primary_did_not_complete(self):
        from backend.database import Run, get_db

        token = "pair-halted"
        try:
            with get_db() as db:
                primary_id, secondary_id = _insert_pair(db, token)
                primary = db.query(Run).filter(Run.id == primary_id).first()
                primary.status = "HALTED"
                db.commit()

            lifecycle._chain_batch(
                [secondary_id],
                RunOptions(api_url="url", temperature=0.0, max_tokens=10,
                           quick_test=True))

            with get_db() as db:
                secondary = db.query(Run).filter(Run.id == secondary_id).first()
                assert secondary.status == "HALTED"
                assert secondary.termination_reason == "paired_primary_not_completed"
        finally:
            humaneval_shared.clear(token)


class TestTriggerPairedRuns:
    def test_single_start_creates_companion_run(self):
        rows = []

        def _create(db, model, name, params, batch_id=None):
            row = SimpleNamespace(id=100 + len(rows))
            rows.append((name, params, batch_id))
            return row

        with patch.object(lifecycle, "benchmark_exists", return_value=True), \
             patch.object(lifecycle, "get_db", return_value=MagicMock()), \
             patch.object(lifecycle, "_build_run_params",
                          side_effect=lambda *a, **k: {"api_url": "url"}), \
             patch.object(lifecycle, "_create_run_row", side_effect=_create), \
             patch.object(lifecycle, "_enqueue_request", return_value=0) as enqueue, \
             patch.object(lifecycle, "_drain_resume_queue", return_value=[100]), \
             patch.object(lifecycle._state, "get_active_batch", return_value=(None, None)):
            run_id, msg = lifecycle.trigger_run(
                "model", "HumanEval+", RunOptions(api_url="url", quick_test=True))

        assert run_id == 100
        assert [r[0] for r in rows] == ["HumanEval+", "HumanEval"]
        assert rows[0][2] and rows[0][2] == rows[1][2]
        assert rows[0][1]["_he_pair_role"] == "primary"
        assert rows[1][1]["_he_pair_role"] == "secondary"
        assert rows[1][1]["_he_pair_primary_id"] == 100
        assert "no second model pass" in msg

        request = enqueue.call_args.args[0]
        assert request.benchmark_name == "HumanEval+"
        assert request.remaining_ids == [101]
        assert request.marker_batch_id == rows[0][2]

    def test_non_paired_start_is_unchanged(self):
        rows = []

        def _create(db, model, name, params, batch_id=None):
            rows.append((name, params, batch_id))
            return SimpleNamespace(id=7)

        with patch.object(lifecycle, "benchmark_exists", return_value=True), \
             patch.object(lifecycle, "get_db", return_value=MagicMock()), \
             patch.object(lifecycle, "_build_run_params", return_value={}), \
             patch.object(lifecycle, "_create_run_row", side_effect=_create), \
             patch.object(lifecycle, "_enqueue_request", return_value=0), \
             patch.object(lifecycle, "_drain_resume_queue", return_value=[7]), \
             patch.object(lifecycle._state, "get_active_batch", return_value=(None, None)):
            run_id, _ = lifecycle.trigger_run(
                "model", "MMLU-Pro", RunOptions(api_url="url"))

        assert run_id == 7
        assert len(rows) == 1
        assert rows[0][2] is None
        assert "_he_pair_token" not in rows[0][1]
