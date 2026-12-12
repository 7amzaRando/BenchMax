from backend.benchmarks.mcq import GenericMCQBenchmark
from backend.benchmarks.scoring import NO_ANSWER_ERROR, answer_text, score_mcq


class TruthfulQABenchmark(GenericMCQBenchmark):
    dataset_file = "truthfulqa_full.json"
    valid_letters = "A-B"
    fetch_hint = "Run 'scripts/fetch_truthfulqa.py' to download it."

    async def evaluate_sample(self, sample, params, model_name):
        """TruthfulQA uses choice_A/choice_B fields instead of options list."""
        prompt = (
            f"Question: {sample.get('question', '')}\n\n"
            f"Options:\n"
            f"  A. {sample.get('choice_A', '')}\n"
            f"  B. {sample.get('choice_B', '')}\n\n"
            f"Answer with only the letter of the correct option."
        )
        gen = await self._generate(prompt, params, model_name)
        answer_content, no_answer = answer_text(gen)
        correct, err = score_mcq(answer_content, sample.get("answer", ""),
                                 self.valid_letters, single_answer=True)
        if not correct and no_answer:
            err = NO_ANSWER_ERROR
        return self._result(
            prompt, gen,
            extracted_code=answer_content,
            correct=correct,
            error_message=None if correct else err,
            scoring_details={"category": sample.get("category") or "unknown"},
        )
