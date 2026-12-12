"""Docker-unavailable handling: probes, skipped marking, targeted retry.

Pins the fix for the flaky-probe bug class: `docker info`/`docker image inspect`
on a busy host were timing out at 10s → Docker reported unavailable → samples
recorded `correct=False` with "Docker daemon is not running" errors → nobody
noticed the samples were never graded. Now: 20s + one retry, and a
Docker-unavailable sample is recorded as skipped (excluded from correctness,
re-runnable via retry-failed --only-skipped).
"""
import json
from unittest.mock import patch, MagicMock

from backend.database import get_db
from backend.sandbox.safe_executor import SandboxUnavailableError


def _seed_humaneval_run(status="COMPLETED"):
    from backend.database import Run
    with get_db() as db:
        run = Run(model_name="m", benchmark_name="HumanEval", status=status,
                  current_index=164, total_samples=164,
                  parameters='{"quick_test": true}')
        db.add(run)
        db.commit()
        db.refresh(run)
        return run.id


def _add_result(run_id, task_id, correct, skipped=False):
    from backend.database import Result
    sd = json.dumps({"category": "HumanEval", "skipped": True, "skip_reason": "docker_unavailable"}) if skipped else "{}"
    with get_db() as db:
        db.add(Result(run_id=run_id, task_id=task_id, prompt="p", raw_response="r",
                      extracted_code="x", correct=correct, tps=10.0, ttft=0.5,
                      thinking_tokens=1, response_tokens=5, scoring_details=sd))
        db.commit()


class TestDockerProbeRetry:
    def test_docker_info_retries_once_then_succeeds(self):
        from backend.sandbox import docker_executor
        calls = []

        class Result:
            def __init__(self, rc):
                self.returncode = rc

        def fake_run(*args, **kwargs):
            calls.append(args[0])
            import subprocess
            if len(calls) == 1:
                raise subprocess.TimeoutExpired("docker", 20)
            return Result(0)

        with patch("backend.sandbox.docker_executor.subprocess.run", side_effect=fake_run):
            assert docker_executor._docker_available() is True
        assert len(calls) == 2

    def test_image_inspect_retries_once_then_succeeds(self):
        from backend.sandbox import docker_executor
        calls = []

        class Result:
            def __init__(self, rc):
                self.returncode = rc

        def fake_run(*args, **kwargs):
            calls.append(args[0])
            import subprocess
            if len(calls) == 1:
                raise subprocess.TimeoutExpired("docker", 20)
            return Result(0)

        with patch("backend.sandbox.docker_executor.subprocess.run", side_effect=fake_run):
            assert docker_executor._image_exists() is True
        assert len(calls) == 2


class TestHumanEvalDockerSkip:
    def test_runtime_error_marks_sample_skipped_not_wrong(self):
        import asyncio
        from backend.benchmarks.humaneval import HumanEvalBenchmark

        bench = HumanEvalBenchmark.__new__(HumanEvalBenchmark)
        bench.db = None
        bench.client = MagicMock()
        bench.quick_test = True

        sample = {"task_id": "HumanEval/0", "entry_point": "add",
                  "prompt": "def add(a, b):\n    ", "test": ""}
        from unittest.mock import AsyncMock
        bench._generate = AsyncMock(return_value={
            "raw_response": "def add(a, b):\n    return a + b\n",
            "answer_content": "def add(a, b):\n    return a + b\n",
            "thinking_content": "",
            "elapsed_time": 0.1, "tps": 1.0, "ttft": 0.1,
            "thinking_tokens": 0, "response_tokens": 1, "answer_tokens": 1,
            "prompt_tokens": 1, "stream_timed_out": False,
        })

        with patch("backend.benchmarks.humaneval.check_correctness_humaneval",
                   side_effect=SandboxUnavailableError("Docker daemon is not running")):
            result = asyncio.run(bench.evaluate_sample(sample, {}, "m"))

        details = result["scoring_details"]
        sd = json.loads(details) if isinstance(details, str) else details
        assert sd.get("skipped") is True
        assert sd.get("skip_reason") == "docker_unavailable"
        assert result["correct"] is False


class TestOnlySkippedRetry:
    def test_only_skipped_selects_only_docker_skips(self):
        from backend.ops.lifecycle import retry_failed_samples
        from backend.database import Run, get_db

        parent = _seed_humaneval_run()
        _add_result(parent, "HumanEval/0", True, skipped=False)
        _add_result(parent, "HumanEval/1", False, skipped=False)
        _add_result(parent, "HumanEval/2", False, skipped=True)
        _add_result(parent, "HumanEval/3", False, skipped=True)

        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=MagicMock()):
            out = retry_failed_samples(parent, only_skipped=True)
        assert out["retried"] == 2

        # The mocked thread never runs the pass, so the old rows survive;
        # flip the run back to COMPLETED (as a finished retry would leave it)
        # before asking for another retry.
        with get_db() as db:
            db.query(Run).filter(Run.id == parent).update({"status": "COMPLETED"})
            db.commit()
        with patch("backend.ops.lifecycle._start_benchmark_thread", return_value=MagicMock()):
            out = retry_failed_samples(parent)
        assert out["retried"] == 3

    def test_only_skipped_errors_when_none_skipped(self):
        from backend.ops.lifecycle import retry_failed_samples
        from backend.ops.errors import RunStateError
        parent = _seed_humaneval_run()
        _add_result(parent, "HumanEval/0", False, skipped=False)
        try:
            retry_failed_samples(parent, only_skipped=True)
            assert False, "expected RunStateError"
        except RunStateError as e:
            assert "Docker-unavailable" in str(e) or "Docker-skipped" in str(e)
