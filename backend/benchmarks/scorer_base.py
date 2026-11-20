import logging
from typing import Dict, Any, List
from sqlalchemy.orm import Session

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import score_sample, answer_text, NO_ANSWER_ERROR
from backend.lm_studio.client import LMStudioClient

logger = logging.getLogger(__name__)


class ScorerBenchmark(BaseBenchmark):
    """Base class for benchmarks that use score_sample() for evaluation.
    Subclasses only need to set: dataset_file."""

    dataset_file: str = ""

    def __init__(self, db: Session, client: LMStudioClient, quick_test: bool = False):
        super().__init__(db, client, quick_test)

    def load_dataset(self) -> List[Dict[str, Any]]:
        path = self._resolve_dataset(self.dataset_file)
        return self._load_json_cached(path)

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        gen = await self._generate(sample.get("prompt", ""), params, model_name)
        response, no_answer = answer_text(gen)
        correct, error_msg = score_sample(response, sample)
        if no_answer:
            error_msg = NO_ANSWER_ERROR
        cat = sample.get("category", "unknown")
        details = {"category": cat}
        if no_answer:
            details["no_answer"] = True

        return self._result(
            sample.get("prompt", ""), gen,
            extracted_code=response,
            correct=correct,
            error_message=error_msg or None,
            scoring_details=details,
        )
