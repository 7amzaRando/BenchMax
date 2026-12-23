"""RULER (NVIDIA) — long-context synthetic tasks, runtime-generated like NIAHS.

11 synthetic task types (NIAH single/multikey/multivalue/multiquery, variable
tracking, common-word extraction, frequent-word extraction). QA tasks
(qa_1/qa_2) are intentionally excluded. Context length comes from the
`context_length` run parameter (1K–250K); no dataset download — the corpus is
the PG essays already on disk (data/niahs_corpus.json).

Runtime-generated ⇒ retrying failed samples is refused (HTTP 409). Note that
task_ids repeat across runs (`ruler/<task>/rep<n>`) by design — safe because
retry is 409 and results are keyed by run_id. Each sample is seeded from
(run_id, task_id) and the seed is recorded in scoring_details, so a run is
reproducible when you need to re-derive its answers.
"""
import hashlib
import logging
import random
from typing import Dict, Any, List

import numpy as np

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import answer_text
from backend.benchmarks.ruler_tasks import TASK_NAMES, generate, string_match_all

logger = logging.getLogger(__name__)


class RULERBenchmark(BaseBenchmark):
    def __init__(self, db, client, quick_test=False):
        super().__init__(db, client, quick_test)

    def load_dataset(self) -> List[Dict[str, Any]]:
        reps = 1 if self.quick_test else 2
        samples = []
        for task_name in TASK_NAMES:
            for rep in range(reps):
                samples.append({
                    "task_id": f"ruler/{task_name}/rep{rep}",
                    "task": task_name,
                    "category": task_name,
                    "reps": reps,
                })
        return samples

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        task = sample.get("task", "niah_single_2")
        from backend.config import clamp_context_length
        raw_ctx = params.get("context_length", 65536)
        ctx = clamp_context_length(raw_ctx)
        if ctx != raw_ctx:
            logger.warning("context_length %r out of range; using %d", raw_ctx, ctx)
        run_id = params.get("_run_id") or params.get("run_id") or 0
        task_id = sample.get("task_id", task)

        # Deterministic per-sample seed (reproducible runs) derived from the
        # run + task; recorded for auditability in scoring_details. Save and
        # restore the process-global RNG state so NIAHS/shuffles elsewhere
        # in the process do not inherit this sample's deterministic state.
        seed = int(hashlib.sha256(f"{run_id}:{task_id}".encode()).hexdigest(), 16) % (2 ** 32)
        rng_state = random.getstate()
        np_state = np.random.get_state()
        try:
            random.seed(seed)
            np.random.seed(seed)
            prompt, references = generate(task, ctx)
        finally:
            random.setstate(rng_state)
            np.random.set_state(np_state)

        gen = await self._generate(prompt, params, model_name)
        answer, _no_answer = answer_text(gen)
        score = string_match_all(answer, references) if answer else 0.0
        correct = score >= 1.0

        if not answer:
            error_message = "Empty response"
        elif correct:
            error_message = None
        else:
            error_message = f"Found {round(score * len(references))}/{len(references)} references (score {score:.2f})"

        return self._result(
            prompt, gen,
            extracted_code=answer[:4000],
            correct=correct,
            error_message=error_message,
            scoring_details={
                "category": sample.get("category", task),
                "task": task,
                "score": round(score, 4),
                "references": references,
                "context_length": ctx,
                "seed": seed,
            },
        )
