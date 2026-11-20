import logging
from typing import Dict, Any, List

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import score_sample, answer_text, NO_ANSWER_ERROR
from backend.lm_studio.client import LMStudioClient
from backend.ops.custom import load_custom_samples
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


class CustomBenchmark(BaseBenchmark):
    """A user-authored benchmark loaded from records/custom_benchmarks/<slug>.json.

    Scoring reuses score_sample() verbatim (mcq / mcq_multi / exact /
    exact_multi / constraint / free_form) — no new scoring code, no code
    execution. ``slug`` selects the definition file.
    """

    def __init__(self, db: Session, client: LMStudioClient, quick_test: bool = False, slug: str = ""):
        super().__init__(db, client, quick_test)
        self.slug = slug

    def load_dataset(self) -> List[Dict[str, Any]]:
        if not self.slug:
            raise ValueError("CustomBenchmark requires a slug")
        samples = load_custom_samples(self.slug)  # raises FileNotFoundError if deleted
        for i, s in enumerate(samples):
            if isinstance(s, dict):
                s.setdefault("task_id", f"{self.slug}/{i}")
        if self.quick_test:
            samples = samples[:5]
        return samples

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        gen = await self._generate(sample.get("prompt", ""), params, model_name)
        # answer_text prefers the final answer (think block stripped) and
        # flags cut-off thinking (thinking present, empty answer).
        response, no_answer = answer_text(gen)
        response = response.strip()
        # Hand-edited files may carry valid_letters as a JSON list (the docs'
        # schema example does) — score_mcq needs the string form, so normalize.
        vl = sample.get("valid_letters")
        if isinstance(vl, (list, tuple)):
            sample["valid_letters"] = "".join(str(v).strip() for v in vl if str(v).strip())
        category = sample.get("category") or "Custom"
        if not response:
            return self._result(
                sample.get("prompt", ""), gen,
                extracted_code="",
                correct=False,
                error_message=NO_ANSWER_ERROR if no_answer else "Empty response",
                scoring_details={"category": category, "no_answer": True} if no_answer else {"category": category},
            )
        correct, error_msg = score_sample(response, sample)
        return self._result(
            sample.get("prompt", ""), gen,
            extracted_code=response[:4000],
            correct=correct,
            error_message=None if correct else (error_msg or "Incorrect"),
            scoring_details={"category": category, "type": sample.get("type", "free_form")},
        )
