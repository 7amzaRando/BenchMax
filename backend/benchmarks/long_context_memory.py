import re
import logging
from typing import Dict, Any, List
from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import answer_text

logger = logging.getLogger(__name__)


def _normalize_answer(text: str) -> str:
    """Normalize answer for comparison: lowercase, strip articles/punctuation/whitespace."""
    text = text.lower().strip()
    text = re.sub(r'^[\s.,;:!?]+|[\s.,;:!?]+$', '', text)
    text = re.sub(r'\b(a|an|the)\b', ' ', text)
    text = re.sub(r'[^\w\s]', '', text)
    text = ' '.join(text.split())
    return text


def _answer_matches(expected: str, response: str) -> bool:
    """True only for a short, direct answer.

    Exact normalized equality, or the expected phrase as a contiguous
    lead-in/outro of the response ("The answer is Paris." / "Paris is the
    capital"). The old rule accepted any mid-sentence mention plus an
    unordered word-subset, so hedged or context-echoing replies scored
    correct (expected "no" vs "no idea, maybe yes").
    """
    norm_expected = _normalize_answer(expected)
    norm_response = _normalize_answer(response)
    if not norm_expected:
        return False
    if norm_expected == norm_response:
        return True
    if len(norm_expected) < 3:
        return False
    return (norm_response.startswith(norm_expected + " ")
            or norm_response.endswith(" " + norm_expected))


class LongContextMemoryBenchmark(BaseBenchmark):
    def __init__(self, db, client, quick_test=False):
        super().__init__(db, client, quick_test)

    def load_dataset(self) -> List[Dict[str, Any]]:
        path = self._resolve_dataset(
            "long_context_memory_full.json",
            fetch_hint="Run 'scripts/fetch_long_context_memory.py' to download it."
        )
        return self._load_json_cached(path)

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        context = sample.get("context", "")
        question = sample.get("question", "")

        prompt = (
            f"Read the following conversation carefully and answer the question based on the information discussed.\n\n"
            f"Conversation:\n{context}\n\n"
            f"Question: {question}\n\n"
            f"Answer with a short, direct answer."
        )

        gen = await self._generate(prompt, params, model_name)

        response, _no_answer = answer_text(gen)
        expected = sample.get("answer", "")

        norm_expected = _normalize_answer(expected)
        correct = _answer_matches(expected, response)

        cat = sample.get("category", "unknown")
        return self._result(
            prompt, gen,
            extracted_code=response,
            correct=correct,
            error_message=None if correct else f"Expected '{expected}', got '{response}'",
            scoring_details={"category": cat, "expected": expected, "normalized_expected": norm_expected},
        )
