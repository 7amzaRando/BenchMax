"""IfBench (allenai/IFBench_test) — held-out instruction-following constraints.

300 WildChat prompts with constraint types IFEval never had, verified with the
official Allen AI verifiers vendored in backend/benchmarks/ifbench_official/
(Apache-2.0, github.com/allenai/IFBench). Same shape as IFEval — this is the
companion, not a replacement.
"""
import logging
from typing import Dict, Any, List

import nltk

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import answer_text
from backend.benchmarks.ifbench_official import instructions_registry

logger = logging.getLogger(__name__)

# Some IfBench verifiers tokenize/tag via nltk; make sure the data packs are
# present (IFEval's module does the same for punkt). Best-effort — never crash
# on import in offline environments.
for _pkg in ["punkt", "punkt_tab", "stopwords", "averaged_perceptron_tagger_eng"]:
    try:
        nltk.data.find(f"tokenizers/{_pkg}")
    except (LookupError, RuntimeWarning):
        try:
            nltk.data.find(f"corpora/{_pkg}")
        except (LookupError, RuntimeWarning):
            try:
                nltk.data.find(f"taggers/{_pkg}")
            except (LookupError, RuntimeWarning):
                try:
                    nltk.download(_pkg, quiet=True)
                except Exception:
                    pass


class IFBenchBenchmark(BaseBenchmark):
    def __init__(self, db, client, quick_test=False):
        super().__init__(db, client, quick_test)

    def load_dataset(self) -> List[Dict[str, Any]]:
        path = self._resolve_dataset(
            "ifbench_full.json",
            fetch_hint="Run 'scripts/fetch_ifbench.py' to download it.",
        )
        data = [dict(item) for item in self._load_json_cached(path)]
        for item in data:
            item["task_id"] = str(item.get("task_id", f"ifbench/{item.get('key', 'unknown')}"))
        return data

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        prompt = sample.get("prompt", "")
        instruction_ids = sample.get("instruction_id_list", [])
        kwargs_list = sample.get("kwargs", [])
        category = instruction_ids[0] if len(instruction_ids) == 1 else "multi"

        gen = await self._generate(prompt, params, model_name)
        response, _no_answer = answer_text(gen)

        is_following = []
        for index, instr_id in enumerate(instruction_ids):
            cls = instructions_registry.INSTRUCTION_DICT.get(instr_id)
            if cls is None:
                logger.debug("Unknown IfBench instruction id %s — failing closed", instr_id)
                is_following.append(False)
                continue
            try:
                instruction = cls(instr_id)
                accepted = instruction.get_instruction_args_keys()
                kw = dict(kwargs_list[index]) if index < len(kwargs_list) and isinstance(kwargs_list[index], dict) else {}
                kw = {k: v for k, v in kw.items() if k in accepted and v is not None}
                if accepted and not kw:
                    # No usable kwargs → the verifier falls back to random
                    # defaults; log so nondeterministic scores are traceable.
                    logger.debug("IfBench %s: verifier %s got no args (random defaults in use)",
                                 sample.get("task_id"), instr_id)
                instruction.build_description(**kw)
                if response.strip() and instruction.check_following(response):
                    is_following.append(True)
                else:
                    is_following.append(False)
            except Exception as e:
                logger.warning("IfBench checker %s failed: %s", instr_id, e)
                is_following.append(False)

        failed = [i for i, ok in zip(instruction_ids, is_following) if not ok]
        empty = not response.strip()
        correct = not failed and len(instruction_ids) > 0 and not empty
        instruction_accuracy = (sum(is_following) / len(is_following)) if is_following else 0.0

        details = {
            "category": category,
            "follow_instruction_list": is_following,
            "instruction_id_list": instruction_ids,
            "strict_correct": correct,
            "instruction_accuracy": instruction_accuracy,
            "empty_response": empty,
        }
        if empty:
            error_message = "Empty response"
        elif failed:
            error_message = "; ".join(failed)
        else:
            error_message = None

        return self._result(
            prompt, gen,
            extracted_code=response,
            correct=correct,
            error_message=error_message,
            scoring_details=details,
        )
