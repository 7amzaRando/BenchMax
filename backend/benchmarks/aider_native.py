"""Aider Polyglot (Native) benchmark.

Unlike ``aider_polyglot.py`` (BenchMax's one-shot reimplementation), every
sample here is graded by upstream Aider's own coder and test harness, so the
result is comparable to a standalone Aider Polyglot run. See
``backend/sandbox/aider_native_runner.py`` for the container driver.
"""

import logging
from typing import Any, Dict, List

from backend.benchmarks.base import BaseBenchmark
from backend.sandbox.safe_executor import SandboxUnavailableError

logger = logging.getLogger(__name__)


class AiderNativeBenchmark(BaseBenchmark):
    def load_dataset(self) -> List[Dict[str, Any]]:
        from backend.sandbox.aider_native_runner import list_exercises
        return list_exercises(quick_test=self.quick_test)

    async def evaluate_sample(self, sample: Dict[str, Any],
                              params: Dict[str, Any],
                              model_name: str) -> Dict[str, Any]:
        from backend.sandbox.aider_native_runner import run_exercise

        base_url = getattr(self.client, "base_url", "http://127.0.0.1:1234/v1")
        try:
            r = run_exercise(sample, params, model_name, base_url=base_url)
        except SandboxUnavailableError as e:
            logger.warning("Aider native %s: Docker unavailable (%s) - skipping",
                           sample.get("task_id", "?"), e)
            return {
                "prompt": f"Aider-native {sample.get('task_id', '')}",
                "raw_response": "", "extracted_code": "", "correct": False,
                "error_message": f"Skipped: {e}",
                "elapsed_time": 0.0, "tps": 0.0, "ttft": 0.0,
                "thinking_tokens": 0, "response_tokens": 0, "prompt_tokens": 0,
                "scoring_details": {
                    "category": sample.get("language", "unknown"),
                    "attempts": 0, "skipped": True,
                    "skip_reason": "docker_unavailable", "native": True,
                },
            }

        outcomes = r["tests_outcomes"]
        return {
            "prompt": f"Aider-native {sample.get('task_id', '')}",
            "raw_response": "",
            "extracted_code": r["final_code"],
            "correct": r["correct"],
            "error_message": r["error"],
            "elapsed_time": r["duration"],
            "tps": r["tps"],
            "ttft": 0.0,
            "thinking_tokens": 0,
            "response_tokens": r["completion_tokens"],
            "prompt_tokens": r["prompt_tokens"],
            "scoring_details": {
                "category": sample.get("language", "unknown"),
                "attempts": len(outcomes),
                "tests_outcomes": outcomes,
                "native": True,
                "cost": r["cost"],
            },
        }
