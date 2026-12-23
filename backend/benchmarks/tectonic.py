import logging
from typing import Dict, Any, List
from sqlalchemy.orm import Session

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import score_sample, answer_text, NO_ANSWER_ERROR
from backend.config import AGGREGATE_TASK_IDS
from backend.lm_studio.client import LMStudioClient
from backend.database import Run, Result

logger = logging.getLogger(__name__)


class BenchMaxTectonicBenchmark(BaseBenchmark):
    def __init__(self, db: Session, client: LMStudioClient, quick_test: bool = False):
        super().__init__(db, client, quick_test)

    def load_dataset(self) -> List[Dict[str, Any]]:
        path = self._resolve_dataset("tectonic_full.json")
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

    def finalize_metrics(self, run_id: int) -> None:
        """Per-category scores are derived data — store them in run_meta_json."""
        run = self.db.query(Run).filter(Run.id == run_id).first()
        if not run or run.status not in ("COMPLETED", "FAILED"):
            return
        result_rows = self.db.query(Result).filter(Result.run_id == run_id).all()

        task_to_cat: Dict[str, str] = {}
        for s in self.load_dataset():
            if s.get("task_id"):
                task_to_cat[s["task_id"]] = s.get("category", "Knowledge")

        # Fixed: dataset uses "Coding" not "Code"; sort for display
        categories = sorted(["Coding", "Logic/Reasoning", "Instruction Following", "Knowledge", "Tool Calling"])
        cat_results: Dict[str, list] = {c: [] for c in categories}

        for r in result_rows:
            if r.task_id in AGGREGATE_TASK_IDS:
                continue
            cat = task_to_cat.get(r.task_id, "Knowledge")
            if cat in cat_results:
                cat_results[cat].append(r.correct)

        category_scores = {}
        for cat in sorted(categories):
            scores = cat_results.get(cat, [])
            cat_score = (sum(scores) / len(scores) * 100) if scores else 0.0
            category_scores[cat] = round(cat_score, 1)
        category_scores = dict(sorted(category_scores.items()))

        run.set_meta({"_tectonic_metrics": {
            "category_scores": category_scores,
            # Partial (FAILED) runs keep their per-category numbers, but a
            # reader must be able to tell they are not final.
            "complete": run.status == "COMPLETED",
        }})
        self.db.commit()
        logger.info(f"BenchMax Tectonic completed — {run.total_samples} samples")
