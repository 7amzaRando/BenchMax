import logging
from typing import Dict, Any, List
from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import answer_text, NO_ANSWER_ERROR
from backend.lm_studio.client import LMStudioClient
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# Thinking headroom used when the run has no configured max-tokens budget.
# The fixed per-sample answer target stays the answer budget; this only caps
# how much a reasoning model may spend in its think block first.
DEFAULT_THINKING_HEADROOM = 8192


def _speed_test_budget(params: Dict[str, Any], target: int) -> int:
    """Total completion cap: fixed answer target + thinking headroom.

    The answer keeps its fixed ``target`` budget so speed numbers stay
    comparable across runs; the run's max-tokens setting caps how much of the
    completion a reasoning model may spend thinking before that. A bare
    ~300-token cap is routinely consumed by thinking alone, leaving the
    answer empty (scored NO_ANSWER_ERROR).
    """
    configured = params.get("max_completion_tokens") or params.get("max_tokens")
    try:
        headroom = int(configured) if configured else DEFAULT_THINKING_HEADROOM
    except (TypeError, ValueError):
        headroom = DEFAULT_THINKING_HEADROOM
    return int(target) + max(headroom, 0)


class WritingSpeedTestBenchmark(BaseBenchmark):
    """Writing & Creative Writing speed benchmark (5 prompts, ~300 tokens each).

    Tests creative text generation including RP dialogue, short stories,
    descriptive passages, and poetry. No code extraction — correct unless the
    response is empty. The answer keeps a fixed per-sample token target (not
    the run's max-tokens setting) so speed numbers stay comparable, while the
    run budget is added on top as thinking headroom for reasoning models.
    """

    def __init__(self, db: Session, client: LMStudioClient, quick_test: bool = False):
        super().__init__(db, client, quick_test)

    def load_dataset(self) -> List[Dict[str, Any]]:
        path = self._resolve_dataset("writing_speed_test_full.json")
        return self._load_json_cached(path)

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        prompt = sample.get("prompt", "")
        category = sample.get("category", "short")
        target = int(sample.get("target_tokens", 300))
        budget = _speed_test_budget(params, target)

        gen = await self._generate(
            prompt,
            {**params, "temperature": params.get("temperature", 0.7),
             "max_completion_tokens": budget},
            model_name,
        )

        total_tokens = (gen.get("thinking_tokens") or 0) + (gen.get("response_tokens") or 0)
        answer, no_answer = answer_text(gen)
        correct = bool(answer.strip())

        return self._result(
            prompt, gen,
            extracted_code="",
            correct=correct,
            error_message=(NO_ANSWER_ERROR if no_answer else (None if correct else "Empty response")),
            scoring_details={
                "category": category,
                "target_tokens": target,
                "max_completion_tokens": budget,
                "generated_tokens": total_tokens,
            },
        )


class CodingSpeedTestBenchmark(BaseBenchmark):
    """Coding speed benchmark (5 prompts, ~300 tokens each).

    Tests raw code generation speed — functions, scripts, regex patterns,
    and data structures. Correct unless the response is empty. The answer
    keeps a fixed per-sample token target (not the run's max-tokens setting)
    so speed numbers stay comparable, while the run budget is added on top as
    thinking headroom for reasoning models.
    """

    def __init__(self, db: Session, client: LMStudioClient, quick_test: bool = False):
        super().__init__(db, client, quick_test)

    def load_dataset(self) -> List[Dict[str, Any]]:
        path = self._resolve_dataset("coding_speed_test_full.json")
        return self._load_json_cached(path)

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        prompt = sample.get("prompt", "")
        category = sample.get("category", "short")
        target = int(sample.get("target_tokens", 300))
        budget = _speed_test_budget(params, target)

        gen = await self._generate(
            prompt,
            {**params, "temperature": params.get("temperature", 0.7),
             "max_completion_tokens": budget},
            model_name,
        )

        total_tokens = (gen.get("thinking_tokens") or 0) + (gen.get("response_tokens") or 0)
        answer, no_answer = answer_text(gen)
        correct = bool(answer.strip())

        return self._result(
            prompt, gen,
            extracted_code="",
            correct=correct,
            error_message=(NO_ANSWER_ERROR if no_answer else (None if correct else "Empty response")),
            scoring_details={
                "category": category,
                "target_tokens": target,
                "max_completion_tokens": budget,
                "generated_tokens": total_tokens,
            },
        )
