"""Docker-outage policy: abort Docker-only runs, keep non-Docker work going.

Pins the behaviour added for the 2026-12-07 Aider batch where Docker was down
and runs ground through hundreds of skip-only samples:
- a Docker-required run aborts up front (FAILED + docker_unavailable reason);
- a Docker-required run aborts mid-run when the sandbox disappears;
- batch chaining marks the next Docker-only sibling FAILED and moves on,
  while non-Docker benchmarks still start;
- the short-TTL probe cache is reused and invalidatable.
"""
import asyncio
from unittest.mock import MagicMock, patch

from backend.database import Run, Result, get_db


def _seed_run(benchmark_name="HumanEval", status="PENDING", current_index=0,
              total_samples=None, batch_id=None):
    with get_db() as db:
        run = Run(model_name="m", benchmark_name=benchmark_name, status=status,
                  current_index=current_index, total_samples=total_samples,
                  batch_id=batch_id, parameters='{"quick_test": true}')
        db.add(run)
        db.commit()
        db.refresh(run)
        return run.id


class TestDockerRequirement:
    def test_requirement_levels(self):
        from backend.config import benchmark_docker_requirement, benchmark_requires_docker
        assert benchmark_docker_requirement("HumanEval") == "required"
        assert benchmark_docker_requirement("Aider Polyglot") == "required"
        assert benchmark_docker_requirement("LiveBench") == "partial"
        assert benchmark_docker_requirement("CRUXEval") == "partial"
        assert benchmark_docker_requirement("MMLU-Pro") == "none"
        assert benchmark_requires_docker("HumanEval") is True
        assert benchmark_requires_docker("LiveBench") is False


class TestCachedProbe:
    def test_cached_until_invalidated(self):
        from backend.sandbox import docker_executor as de
        de.invalidate_docker_probe_cache()
        with patch.object(de, "_docker_available", return_value=True) as probe:
            assert de.is_docker_available_cached(ttl=60) is True
            assert de.is_docker_available_cached(ttl=60) is True
            assert probe.call_count == 1
            de.invalidate_docker_probe_cache()
            assert de.is_docker_available_cached(ttl=60) is True
            assert probe.call_count == 2
        de.invalidate_docker_probe_cache()


class TestPreflightAbort:
    def test_docker_required_run_aborts_before_dataset(self):
        from backend.benchmarks.humaneval import HumanEvalBenchmark
        from backend.ops.lifecycle import _finalize_run_observability

        run_id = _seed_run()
        with get_db() as db:
            bench = HumanEvalBenchmark(db, MagicMock(), quick_test=True)
            with patch("backend.sandbox.docker_executor.is_sandbox_usable_cached",
                       return_value=False), \
                 patch("backend.sandbox.docker_executor.wait_for_docker",
                       return_value=False):
                opened = bench._open_run(run_id, {"quick_test": True})
        assert opened is None

        with get_db() as db:
            run = db.query(Run).filter(Run.id == run_id).first()
            assert run.status == "FAILED"
            params = run.get_parameters()
            assert params["_failure_class"] == "DockerUnavailable"
            assert params["_docker_unavailable"] is True

        _finalize_run_observability(run_id)
        with get_db() as db:
            run = db.query(Run).filter(Run.id == run_id).first()
            assert run.termination_reason == "docker_unavailable"
            assert run.error_class == "DockerUnavailable"

    def test_non_docker_run_is_untouched(self):
        from backend.benchmarks.mmlu_pro import MMLUProBenchmark
        run_id = _seed_run(benchmark_name="MMLU-Pro")
        with get_db() as db:
            bench = MMLUProBenchmark(db, MagicMock(), quick_test=True)
            with patch("backend.sandbox.docker_executor.is_sandbox_usable_cached",
                       return_value=False):
                opened = bench._open_run(run_id, {"quick_test": True})
        # No Docker preflight for a host-local benchmark.
        assert opened is not None


class _FakeDockerBench:
    """Minimal BaseBenchmark subclass: every sample reports a Docker skip."""


def _make_fake_bench(db, client):
    from backend.benchmarks.base import BaseBenchmark

    class FakeDockerBench(BaseBenchmark):
        def load_dataset(self):
            return [{"task_id": f"fake/{i}", "prompt": "p"} for i in range(5)]

        async def evaluate_sample(self, sample, params, model_name):
            return {
                "prompt": "p", "raw_response": "no answer", "extracted_code": "",
                "correct": False, "error_message": "Docker daemon is not running",
                "elapsed_time": 0.1, "tps": 0.0, "ttft": 0.0,
                "thinking_tokens": 0, "response_tokens": 1,
                "scoring_details": {"skipped": True, "skip_reason": "docker_unavailable"},
            }

    return FakeDockerBench(db, client, quick_test=True)


class TestMidRunAbort:
    def test_mid_run_docker_loss_aborts(self):
        from backend.ops.lifecycle import _finalize_run_observability

        run_id = _seed_run()
        client = MagicMock()
        client._rep_disabled = True
        client._repetition_detected = False
        with get_db() as db:
            bench = _make_fake_bench(db, client)
            with patch("backend.sandbox.docker_executor.is_sandbox_usable_cached",
                       return_value=True), \
                 patch("backend.sandbox.docker_executor.is_docker_available_cached",
                       return_value=False), \
                 patch("backend.sandbox.docker_executor.wait_for_docker",
                       return_value=False):
                asyncio.run(bench.run_evaluation(run_id, {"quick_test": True}))

        with get_db() as db:
            run = db.query(Run).filter(Run.id == run_id).first()
            assert run.status == "FAILED"
            assert run.get_parameters()["_docker_unavailable"] is True
            # The skipped sample is kept so retry-failed can pick it up.
            assert db.query(Result).filter(Result.run_id == run_id).count() == 1

        _finalize_run_observability(run_id)
        with get_db() as db:
            assert db.query(Run).filter(Run.id == run_id).first().termination_reason == "docker_unavailable"


class TestMidRunRecovery:
    def test_wait_recovery_reruns_the_same_sample(self):
        """A Docker loss that recovers re-runs the sample instead of skipping it."""
        from backend.benchmarks.base import BaseBenchmark

        run_id = _seed_run()
        client = MagicMock()
        client._rep_disabled = True
        client._repetition_detected = False
        calls = {"n": 0}

        class FlakyDockerBench(BaseBenchmark):
            def load_dataset(self):
                return [{"task_id": "fake/0", "prompt": "p"}]

            async def evaluate_sample(self, sample, params, model_name):
                calls["n"] += 1
                base = {
                    "prompt": "p", "raw_response": "x", "extracted_code": "",
                    "error_message": "", "elapsed_time": 0.1, "tps": 1.0,
                    "ttft": 0.0, "thinking_tokens": 0, "response_tokens": 1,
                }
                if calls["n"] == 1:
                    return {**base, "correct": False,
                            "scoring_details": {"skipped": True,
                                                "skip_reason": "docker_unavailable"}}
                return {**base, "correct": True}

        with get_db() as db:
            bench = FlakyDockerBench(db, client, quick_test=True)
            with patch("backend.sandbox.docker_executor.is_sandbox_usable_cached",
                       return_value=True), \
                 patch("backend.sandbox.docker_executor.is_docker_available_cached",
                       return_value=False), \
                 patch("backend.sandbox.docker_executor.wait_for_docker",
                       return_value=True):
                asyncio.run(bench.run_evaluation(run_id, {"quick_test": True}))

        assert calls["n"] == 2  # skipped once, then re-run after the wait
        with get_db() as db:
            run = db.query(Run).filter(Run.id == run_id).first()
            assert run.status == "COMPLETED"
            rows = db.query(Result).filter(Result.run_id == run_id).all()
            assert len(rows) == 1
            assert rows[0].correct is True


class TestBatchChainSkip:
    def _chain(self, run_id):
        from backend.ops.lifecycle import _chain_batch
        from backend.ops.run_options import RunOptions
        with patch("backend.sandbox.docker_executor.is_sandbox_usable_cached",
                   return_value=False), \
             patch("backend.sandbox.docker_executor.wait_for_docker",
                   return_value=False), \
             patch("backend.ops.lifecycle._start_benchmark_thread") as start:
            _chain_batch([run_id], RunOptions(
                api_url="", temperature=0.0, max_tokens=2048, quick_test=True))
        return start

    def test_docker_sibling_is_skipped(self):
        run_id = _seed_run(benchmark_name="Aider Polyglot", batch_id="b1")
        start = self._chain(run_id)
        start.assert_not_called()
        with get_db() as db:
            run = db.query(Run).filter(Run.id == run_id).first()
            assert run.status == "FAILED"
            assert run.termination_reason == "docker_unavailable"
            assert run.error_class == "DockerUnavailable"

    def test_non_docker_sibling_still_starts(self):
        run_id = _seed_run(benchmark_name="MMLU-Pro", batch_id="b1")
        start = self._chain(run_id)
        start.assert_called_once()
        assert start.call_args[0][0] == run_id


class TestPollNotice:
    def test_docker_aborted_run_exposed_in_poll(self):
        from backend.ops.stats import poll
        run_id = _seed_run(status="FAILED")
        with get_db() as db:
            run = db.query(Run).filter(Run.id == run_id).first()
            run.termination_reason = "docker_unavailable"
            db.commit()
        payload = poll()
        notice = payload["docker_notice"]
        assert notice and notice["run_id"] == run_id
        assert notice["benchmark"] == "HumanEval"
        assert "Docker" in notice["message"]
