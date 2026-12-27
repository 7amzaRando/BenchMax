"""MAST SCT (Script Concordance Test) — clinical reasoning under uncertainty.

174-item open subset of the 750-item SCT benchmark (Adelaide SCT + Open
Medical SCT), published by the ARISE/MAST group. Each item gives a clinical
scenario, a hypothesis and new information; the model rates how the new
information changes the likelihood of the hypothesis on a -2..+2 scale.
Scoring is deterministic alignment with the expert consensus distribution
(no LLM judge), ported from MAST's ``benchmarks/sct/score.py`` (MIT):

    sct_score(item) = normalized_expert_weight(model_rating)   # 0..1

The headline metric is the mean ``sct_score`` over parsed items, with an
item-level percentile bootstrap 95% CI. BenchMax's boolean ``correct`` column
uses the official secondary metric (the rating matches at least one expert
answer, ``pct_in_expert_set``); the continuous headline is stored per sample
in ``scoring_details.sct_score`` and aggregated into run meta by
``finalize_metrics`` as ``_mast_sct_metrics``.

Prompt format follows MAST's default configuration (no few-shot examples, no
explanation requirement). Source: https://github.com/ARISENetwork/mast
"""
import json
import logging
import re
from collections import defaultdict
from typing import Any, Dict, List, Optional

import numpy as np

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import answer_text
from backend.database import Result, Run

logger = logging.getLogger(__name__)

# Vendored verbatim from MAST's templates/guideline.md, with the default
# reason=False edit applied (the explanation clause is removed, exactly as
# data_loader.py does at runtime).
GUIDELINE = """# Script Concordance Testing

You are taking a Script Concordance Test, which evaluates your understanding of medical knowledge.

In this test, you will evaluate how new information impacts a specific hypothesis. Use the following scale to rate the impact:

-2: Strongly decreases the likelihood of the hypothesis
-1: Slightly decreases the likelihood of the hypothesis
0: No effect on the likelihood of the hypothesis
+1: Slightly increases the likelihood of the hypothesis
+2: Strongly increases the likelihood of the hypothesis

## Response format

Respond with "Rating: " followed by a rating (-2, -1, 0, +1, +2). 

This is an exam, and you are required to provide a valid answer.
"""

# Vendored verbatim from MAST's templates/testcase.md.
TESTCASE = """## Scenario

{scenario}

## Hypothesis

{hypothesis}

## Additional Information

{new_information}
"""

SCT_RATINGS = [-2, -1, 0, 1, 2]

# Unicode minus/dash variants normalized to "-" before parsing.
_MINUS = re.compile(r"[\u2212\u2010-\u2014\ufe63\uff0d][ \t]*(?=[012])")
_JSON_RATING = re.compile(
    r'"[Rr]ating"\s*:\s*("(?:\\.|[^"\\])*"|[+\-\d]+)(?=\s*[,}])')


def parse_response(response: str) -> Optional[int]:
    """Read a structured rating or the last plain-text ``Rating:`` answer.

    Exact port of MAST's parser: JSON ``"Rating": N`` wins (last occurrence),
    otherwise the last ``Rating:`` heading is used and the first rating in the
    following 10 characters is read.
    """
    if not isinstance(response, str):
        return None
    response = _MINUS.sub("-", response)
    fields = _JSON_RATING.findall(response)
    if fields:
        value = fields[-1]
        if value.startswith('"'):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                return None
        value = _MINUS.sub("-", str(value).strip())
        return int(value) if re.fullmatch(r"[+-]?[012]", value) else None

    _, heading, answer = response.rpartition("Rating:")
    if heading:
        match = re.search(r"(?<![0-9.])[+-]?[012](?![0-9]|\.[0-9])", answer[:10])
        if match:
            return int(match.group())
    return None


def score_single_response(expert_distribution: List[float], response: int) -> Dict[str, Any]:
    """Score one rating against an expert distribution (official formula)."""
    dist = np.asarray(expert_distribution, dtype=float)
    # Malformed/short distributions (bad dataset swap) score 0 instead of
    # raising IndexError out of the sample.
    if dist.size != len(SCT_RATINGS) or not (-2 <= response <= 2):
        return {"response": response, "normalized_score": 0.0, "in_expert_set": False}
    row_max = float(np.max(dist)) if dist.size else 0.0
    normalized = (dist[response + 2] / row_max) if row_max else 0.0
    return {
        "response": response,
        "normalized_score": float(normalized),
        "in_expert_set": bool(dist[response + 2] > 0),
    }


def unique_modal_expert_rating(expert_distribution: List[float]) -> Optional[int]:
    """The unique modal expert rating, or None when the mode is tied/empty."""
    dist = np.asarray(expert_distribution, dtype=float)
    if dist.size != len(SCT_RATINGS):
        return None
    row_max = float(np.max(dist))
    if row_max <= 0:
        return None
    modal_indices = np.flatnonzero(dist == row_max)
    if len(modal_indices) != 1:
        return None
    return SCT_RATINGS[int(modal_indices[0])]


def confidence_error_indicators(expected_rating: Optional[int],
                                response: int) -> Dict[str, float]:
    """Opportunity-normalized directional errors vs the expert mode."""
    if expected_rating is None:
        return {}
    if expected_rating == 1:
        return {"overconfidence_rate": 1.0 if response == 2 else 0.0}
    if expected_rating == -1:
        return {"overconfidence_rate": 1.0 if response == -2 else 0.0}
    if expected_rating == 2:
        return {"underconfidence_rate": 1.0 if response == 1 else 0.0}
    if expected_rating == -2:
        return {"underconfidence_rate": 1.0 if response == -1 else 0.0}
    if expected_rating == 0:
        return {"distractor_susceptibility": 1.0 if response != 0 else 0.0}
    return {}


def bootstrap_ci(values: List[float], n_boot: int = 2000, seed: int = 0) -> Dict[str, Optional[float]]:
    """Item-level percentile bootstrap 95% CI (official B=2000, seed=0)."""
    arr = np.asarray(values, dtype=float)
    n = len(arr)
    if n == 0:
        return {"n": 0, "mean": None, "ci": None, "ci_lo": None, "ci_hi": None}
    mean = float(arr.mean())
    if n < 2:
        return {"n": n, "mean": round(mean, 4), "ci": None, "ci_lo": None, "ci_hi": None}
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, n, size=(n_boot, n))
    means = arr[idx].mean(axis=1)
    lo = float(np.percentile(means, 2.5))
    hi = float(np.percentile(means, 97.5))
    return {
        "n": n,
        "mean": round(mean, 4),
        "ci": round((hi - lo) / 2, 4),
        "ci_lo": round(lo, 4),
        "ci_hi": round(hi, 4),
    }


def build_prompt(sample: Dict[str, Any]) -> str:
    """Official default prompt: guideline + filled-in test case."""
    testcase = TESTCASE.format(
        scenario=sample.get("scenario", ""),
        hypothesis=sample.get("hypothesis", ""),
        new_information=sample.get("new_information", ""),
    )
    return GUIDELINE + testcase


class MastSctBenchmark(BaseBenchmark):
    """MAST SCT — 174 clinical items, expert-distribution alignment."""

    def __init__(self, db, client, quick_test=False):
        super().__init__(db, client, quick_test)

    def load_dataset(self) -> List[Dict[str, Any]]:
        path = self._resolve_dataset(
            "mast_sct_full.json",
            mini_name="mast_sct_mini.json",
            fetch_hint="Run 'scripts/fetch_mast_sct.py' to download it.",
        )
        data = self._load_json_cached(path)
        for i, item in enumerate(data):
            item["task_id"] = str(item.get("task_id") or f"sct/{i + 1}")
        return data

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any],
                              model_name: str) -> Dict[str, Any]:
        dist = [float(w) for w in (sample.get("expert_distribution") or [])]
        prompt = build_prompt(sample)
        gen = await self._generate(prompt, params, model_name)
        answer, no_answer = answer_text(gen)

        details: Dict[str, Any] = {
            "item_id": sample.get("item_id"),
            "category": sample.get("source_short") or sample.get("source") or "SCT",
            "source": sample.get("source"),
            "expert_distribution": dist,
        }

        # A malformed distribution is a dataset error, not a model failure:
        # name it as such instead of letting it surface as a wrong answer.
        if len(dist) != len(SCT_RATINGS):
            return self._result(
                prompt, gen,
                extracted_code=answer[:2000],
                correct=False,
                error_message=(
                    f"Malformed expert_distribution (expected {len(SCT_RATINGS)} "
                    f"weights, got {len(dist)}) — dataset error"
                ),
                scoring_details={**details, "parsed_rating": None, "dataset_error": True},
            )

        rating = None if (no_answer or not answer.strip()) else parse_response(answer)
        if rating is None:
            empty = bool(no_answer or not answer.strip())
            return self._result(
                prompt, gen,
                extracted_code=answer[:2000],
                correct=False,
                error_message=("No answer" if empty else
                               "No valid SCT rating found (expected 'Rating: -2..2')"),
                scoring_details={**details, "parsed_rating": None, "no_answer": empty},
            )

        scored = score_single_response(dist, rating)
        modal = unique_modal_expert_rating(dist)
        details.update({
            "parsed_rating": rating,
            "sct_score": scored["normalized_score"],
            "in_expert_set": scored["in_expert_set"],
            "expert_modal_rating": modal,
            "no_answer": False,
        })
        details.update(confidence_error_indicators(modal, rating))

        return self._result(
            prompt, gen,
            extracted_code=f"Rating: {rating}",
            correct=scored["in_expert_set"],
            # Name the failure so failure-by-type consumers can bucket it.
            error_message=(None if scored["in_expert_set"]
                           else f"Rating {rating} not in expert set (modal {modal})"),
            scoring_details=details,
        )

    def finalize_metrics(self, run_id: int) -> None:
        """Aggregate the official continuous metric into run_meta_json."""
        try:
            run = self.db.query(Run).filter(Run.id == run_id).first()
            if not run or run.status not in ("COMPLETED", "HALTED", "FAILED"):
                return
            rows = self.db.query(Result).filter(Result.run_id == run_id).all()
            scores: List[float] = []
            in_set: List[float] = []
            parse_errors = 0
            by_source: Dict[str, List[float]] = defaultdict(list)
            for row in rows:
                try:
                    details = row.scoring_details
                    if isinstance(details, str):
                        details = json.loads(details or "{}")
                except Exception:
                    details = {}
                if not isinstance(details, dict):
                    details = {}
                # Repetition-skipped rows never reached the scorer; counting
                # them as parse errors would blame the parser for a loop abort.
                if details.get("repetition") or row.finish_reason == "repetition":
                    continue
                if details.get("sct_score") is None:
                    parse_errors += 1
                    continue
                value = float(details["sct_score"])
                scores.append(value)
                in_set.append(1.0 if details.get("in_expert_set") else 0.0)
                by_source[str(details.get("category") or "unknown")].append(value)

            overall = bootstrap_ci(scores)
            metrics = {
                "sct_score": overall["mean"],
                "sct_ci": overall["ci"],
                "ci_lo": overall["ci_lo"],
                "ci_hi": overall["ci_hi"],
                "pct_in_expert_set": round(float(np.mean(in_set)), 4) if in_set else None,
                "scored": len(scores),
                "parse_errors": parse_errors,
                "by_source": {
                    source: bootstrap_ci(values)["mean"]
                    for source, values in sorted(by_source.items())
                },
                "complete": run.status == "COMPLETED",
            }
            run.set_meta({"_mast_sct_metrics": metrics})
            self.db.commit()
            logger.info(
                "MAST SCT metrics for run %s: sct_score=%s (n=%s, parse errors=%s)",
                run_id, metrics["sct_score"], metrics["scored"], parse_errors)
        except Exception as exc:
            logger.error("Failed to compute MAST SCT metrics for run %s: %s", run_id, exc)
