"""HumanEval+ — official EvalPlus v0.1.10 grading (pass@1, greedy n=1).

Scoring is delegated to :mod:`backend.benchmarks.humaneval_plus_grader`, which
ports the upstream ``evalplus.evaluate`` pipeline verbatim: trusted oracle
recomputation from ``canonical_solution``, tree-sitter sanitization, per-input
time limits, official float/type comparison and the HumanEval/32 oracle. Base
and extra (plus) suites must both pass.

Samples that were not generated at temperature 0 (or that were skipped because
Docker was unavailable) are marked ``official_protocol: false`` — pass@k is an
estimator over n samples and only the greedy n=1 case is directly comparable
to the published leaderboard numbers.
"""

import logging
from typing import Any, Dict

from sqlalchemy.orm import Session

from backend.benchmarks.humaneval import HumanEvalBenchmark
from backend.sandbox.safe_executor import SandboxUnavailableError
from backend.benchmarks.humaneval_plus_grader import (
    DATASET_VERSION,
    VERIFIER_ID,
    grade,
    load_problems,
)
from backend.benchmarks.scoring import answer_text, NO_ANSWER_ERROR
from backend.lm_studio.client import LMStudioClient

logger = logging.getLogger(__name__)


class HumanEvalPlusBenchmark(HumanEvalBenchmark):
    DATASET_FILE = "humaneval_plus_full.json"
    MINI_DATASET_FILE = "humaneval_plus_mini.json"
    CATEGORY = "HumanEval+"
    # Kept for UI/config metadata compatibility only: official grading now
    # uses per-input time limits (see humaneval_plus_grader), not this flat cap.
    EVAL_TIMEOUT = 60.0
    USE_CODE_SIZE_TIMEOUT = False

    def __init__(self, db: Session, client: LMStudioClient, quick_test: bool = False):
        super().__init__(db, client, quick_test)

    def load_dataset(self):
        # The official rows are validated by the grader loader (164 tasks,
        # 124,253 inputs, task-32 atol/inputs) before they reach this class.
        return load_problems(self.quick_test)

    def _official_protocol(self, params: Dict[str, Any], skipped: bool = False) -> bool:
        """Greedy n=1 at temperature 0 is the comparable official pass@1 case."""
        if skipped:
            return False
        try:
            return float(params.get("temperature", 0.0)) == 0.0
        except (TypeError, ValueError):
            return False

    async def evaluate_sample(
        self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str
    ) -> Dict[str, Any]:
        prompt = sample.get("prompt", "")
        task_id = sample.get("task_id", "")

        # Same stop sequence as classic HumanEval: do not grade anything the
        # model emits after a new top-level definition marker.
        generation = await self._paired_generation(sample, params, model_name, prompt)

        # Never score the reasoning stream — an empty think-stripped answer
        # must fail (and is flagged as non-comparable when retry-failed).
        answer, no_answer = answer_text(generation)
        if no_answer:
            # Nothing was emitted after </think>: never sanitize/grade the
            # reasoning stream, and never let the bare prompt signature count.
            return self._result(
                prompt, generation, extracted_code="",
                error_message=NO_ANSWER_ERROR,
                scoring_details={
                    "category": self.CATEGORY,
                    "official_protocol": False,
                    "dataset_version": DATASET_VERSION,
                },
            )

        try:
            verdict = grade(
                sample, answer, use_docker=True,
                fast_check=True, quick_test=self.quick_test,
            )
        except SandboxUnavailableError as e:
            logger.warning("%s %s: Docker unavailable mid-run (%s) — skipping",
                           self.CATEGORY, task_id, e)
            return self._result(
                prompt, generation, extracted_code=answer,
                error_message=f"Skipped: {e}",
                scoring_details={
                    "category": self.CATEGORY,
                    "skipped": True,
                    "skip_reason": "docker_unavailable",
                    "official_protocol": False,
                    "dataset_version": DATASET_VERSION,
                },
            )
        except Exception as e:
            return self._result(
                prompt, generation, extracted_code=answer,
                error_message=f"Execution error: {str(e)[:500]}",
                scoring_details={
                    "category": self.CATEGORY,
                    "official_protocol": False,
                    "dataset_version": DATASET_VERSION,
                },
            )

        official = self._official_protocol(params)
        details = {
            "category": self.CATEGORY,
            "dataset_version": DATASET_VERSION,
            "verifier": VERIFIER_ID,
            "official_protocol": official,
            "base_status": verdict["base_status"],
            "plus_status": verdict["plus_status"],
            "base_failed": verdict["base_failed"],
            "plus_failed": verdict["plus_failed"],
            "base_inputs": verdict["base_inputs"],
            "plus_inputs": verdict["plus_inputs"],
            "atol": verdict["atol"],
            "min_time_limit": verdict["min_time_limit"],
            "gt_time_limit_factor": verdict["gt_time_limit_factor"],
            "suite_timeout": verdict["suite_timeout"],
            "dataset_hash": verdict["dataset_hash"],
            "backend": verdict["backend"],
        }
        if not official:
            details["official_protocol_reason"] = "temperature != 0 (pass@1 estimator needs greedy n=1)"

        error_msg = verdict.get("error") or None
        if not verdict["correct"] and not error_msg:
            error_msg = (
                f"EvalPlus: base={verdict['base_status']} "
                f"({verdict['base_failed']}/{verdict['base_inputs']} failed), "
                f"plus={verdict['plus_status']} "
                f"({verdict['plus_failed']}/{verdict['plus_inputs']} failed)"
            )
        if error_msg:
            error_msg = error_msg[:1500]

        return self._result(
            prompt, generation, extracted_code=verdict["sanitized_code"],
            correct=verdict["correct"], error_message=error_msg,
            scoring_details=details,
        )
