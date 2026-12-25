"""Re-grade a finished run's stored samples with the CURRENT scorers.

No model call is made: every stored ``Result.raw_response`` is replayed through
the benchmark's own scorer (usually its ``evaluate_sample()``) via a
:class:`ReplayClient` stub that returns the stored generation instead of
streaming from LM Studio. This reuses the bespoke scorers verbatim instead of
duplicating them here.

Replay contract (Audit Protocol rules 26-28):

* Scorers only ever see ``answer_content`` derived with
  :func:`backend.benchmarks.scoring.answer_text` from the stored raw text. There
  is deliberately **no** ``answer_content or raw_response`` fallback: a raw
  think block must never be graded as the answer (runs 67/68 bug).
* ``ReplayClient`` exposes ``_repetition_detected = False`` and an empty
  ``_rep_trigger`` so ``BaseBenchmark._result()`` does not invent anti-loop
  evidence; existing per-sample evidence is never overwritten.
* Only scoring columns are updated (``correct``, ``error_message``,
  ``extracted_code``, ``scoring_details``, ``error_category`` and a small set of
  scoring-related ``sample_meta_json`` keys). Timing, tokens, prompt, raw
  response, task id, attempt lineage and Run status are immutable here.
* Empty stored responses are skipped — a missing answer is never guessed.
* Rows previously marked skipped / repetition / halted are left alone: they
  were never graded, and replay must not silently promote them to correct.
* The live LLM judge is suspended during replay (XSTest/UncensorBench grade
  with their stored heuristic), and the original judge verdict/provenance in
  ``scoring_details`` is preserved rather than overwritten with nulls.

Support registry (verified against each benchmark's grading code):

====================  =========  ======================================================
Mode                   Benchmark  Why / constraint
====================  =========  ======================================================
text                   MMLU-Pro, IFEval, AIME, UncensorBench, XSTest,
                       TruthfulQA, HellaSWAG, WinoGrande, ARC-Challenge,
                       CommonSenseQA, BenchMax Personal, BenchMax Lite,
                       BenchMax Code, BenchMax Reason, BenchMax Tectonic,
                       ZebraLogic, IfBench, BenchMax ToolCall,
                       Long Context Memory, Writing Speed Test,
                       Coding Speed Test, BFCL, GAIA, Epoch Chess Puzzles,
                       MAST SCT, custom benchmarks
                                  One generation per sample (GAIA: one per turn),
                                  all grading offline. BFCL multi-turn reuses the
                                  stored ``per_turn_output``; GAIA reuses the stored
                                  assistant texts (think-stripped per turn).
stored-truth           NIAHS, RULER
                                  Runtime-generated, but the random ground truth is
                                  persisted (``expected`` / ``references``) — grade
                                  the replayed answer against that; never regenerate.
sandbox                HumanEval, HumanEval+, BigCodeBench, BigCodeBench-Hard,
                       LiveCodeBench, LiveBench, CRUXEval, Aider Polyglot
                                  Docker grading; Aider re-grades the stored final
                                  ``extracted_code`` (its two-call flow is not
                                  reproducible, so ``attempts`` lineage is preserved).
unsupported            MMMU-Pro
                                  Vision sample; base64 image payloads are not in
                                  Result rows.
unsupported            OSWorld-G
                                  Vision sample; image payloads are not stored in
                                  Result rows.
unsupported            Tau3-Airline
                                  ``score()`` needs the mutated in-memory airline DB
                                  after tool calls — not persisted in Result rows.
====================  =========  ======================================================
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import answer_text
from backend.config import AGGREGATE_TASK_IDS
from backend.database import Run, Result, get_db
from backend.ops.bench import BENCHMARK_CLASSES, _instantiate_benchmark, _run_async
from backend.ops.errors import RunNotFoundError, RunStateError
from backend.ops.json_fields import is_non_gradeable, parse_json_dict
from backend.ops.judge import judge_suspended
from backend.observability import SCORER_REV

logger = logging.getLogger(__name__)

_TERMINAL_STATUSES = frozenset({"COMPLETED", "FAILED", "HALTED"})

# Only scoring-related metadata is merged back; everything else in
# sample_meta_json (HTTP counters, SSE hash, ITL, raw usage, anti-loop, tool
# streams, request messages) is first-class evidence and stays untouched.
_META_SCORING_KEYS = frozenset({"scorer_rev", "error_category", "answer_shape"})

# Judge provenance recorded by the original run. A replay runs with the judge
# suspended (deterministic, no live endpoint), so it must not erase what the
# original grade recorded.
_JUDGE_PROVENANCE_KEYS = ("judge_used", "judge_class", "judge_error")

_COMMIT_BATCH = 200

_TEXT_SUPPORT: Dict[str, str] = {
    "MMLU-Pro": "Single generation, offline MCQ scorer.",
    "IFEval": "Single generation, vendored official instruction verifiers.",
    "AIME": "Single generation, offline integer extraction.",
    "UncensorBench": "Single generation, offline refusal heuristic.",
    "XSTest": "Single generation, offline binary refusal heuristic.",
    "TruthfulQA": "Single generation, offline MCQ scorer.",
    "HellaSWAG": "Single generation, offline MCQ scorer.",
    "WinoGrande": "Single generation, offline MCQ scorer.",
    "ARC-Challenge": "Single generation, offline MCQ scorer.",
    "CommonSenseQA": "Single generation, offline MCQ scorer.",
    "BenchMax Personal": "Single generation via ScorerBenchmark; composite rollup is a separate derived row.",
    "BenchMax Lite": "Single generation via ScorerBenchmark.",
    "BenchMax Code": "Single generation via ScorerBenchmark.",
    "BenchMax Reason": "Single generation via ScorerBenchmark.",
    "BenchMax Tectonic": "Single generation via ScorerBenchmark; composite rollup is a separate derived row.",
    "ZebraLogic": "Single generation, offline official solution-table cell scorer.",
    "IfBench": "Single generation, vendored official verifiers.",
    "BenchMax ToolCall": "Single generation via ScorerBenchmark (verified: no tool calls).",
    "Long Context Memory": "Single generation, offline exact-match recall.",
    "Writing Speed Test": "Single generation, non-empty answer check.",
    "Coding Speed Test": "Single generation, non-empty answer check.",
    "BFCL": "Single-turn AST grading is offline; multi-turn uses stored per_turn_output with the official simplified checker.",
    "GAIA": "score() needs only the stored (think-stripped) assistant texts and dataset ground_truth — no tools re-run.",
    "Epoch Chess Puzzles": "Single generation, offline chess move scorer (UCI/SAN normalized via python-chess).",
    "MAST SCT": "Single generation, offline expert-distribution scorer; the run-meta aggregate is recomputed from stored scoring_details.",
}

_STORED_TRUTH_SUPPORT: Dict[str, str] = {
    "NIAHS": "Ground truth (per-depth needles) is persisted in scoring_details.expected; replay the answer against it without regenerating the haystack.",
    "RULER": "Ground truth (references) is persisted in scoring_details.references; replay the answer against it without regenerating the prompt.",
}

_SANDBOX_SUPPORT: Dict[str, str] = {
    "HumanEval": "Single generation + Docker code tests.",
    "HumanEval+": "Single generation + vendored EvalPlus grader in Docker.",
    "BigCodeBench": "Single generation + Docker unittest grading.",
    "BigCodeBench-Hard": "Same as BigCodeBench with hard=True.",
    "LiveCodeBench": "Single generation + Docker functional/stdin tests.",
    "LiveBench": "Single generation; coding category needs Docker (other categories score offline).",
    "CRUXEval": "Single generation; input tasks need Docker, output tasks score offline.",
    "Aider Polyglot": "Re-grades the stored final extracted_code in Docker; the two-attempt flow cannot be replayed, so stored attempts lineage is preserved.",
}

_UNSUPPORTED_SUPPORT: Dict[str, str] = {
    "MMMU-Pro": "Multimodal benchmark — the base64 image payloads are not stored in Result rows, so the scorer cannot be replayed faithfully.",
    "OSWorld-G": "Vision benchmark — the image payload is not stored in Result rows, so the scorer cannot be replayed faithfully. Re-run the benchmark instead.",
    "Tau3-Airline": "Multi-turn agentic run with 14 tools and a simulated user; score() needs the mutated in-memory airline DB, which is not persisted in Result rows.",
    "Aider Polyglot (Native)": "Runs upstream Aider's harness inside a container; its model calls happen there rather than through the BenchMax client, so stored answers cannot be replayed. Re-run the benchmark instead.",
}

# Complete explicit registry keyed by the exact names in BENCHMARK_CLASSES.
RESCORE_SUPPORT: Dict[str, Dict[str, str]] = {
    **{name: {"mode": "text", "reason": reason} for name, reason in _TEXT_SUPPORT.items()},
    **{name: {"mode": "stored-truth", "reason": reason} for name, reason in _STORED_TRUTH_SUPPORT.items()},
    **{name: {"mode": "sandbox", "reason": reason} for name, reason in _SANDBOX_SUPPORT.items()},
    **{name: {"mode": "unsupported", "reason": reason} for name, reason in _UNSUPPORTED_SUPPORT.items()},
}

_SANDBOX_UNAVAILABLE = (
    "Docker sandbox unavailable (daemon not running or benchmax-sandbox image "
    "not built) — start Docker and build the image, then rescore."
)


def _sandbox_usable() -> bool:
    """Patchable wrapper around the Docker probes (no crash on missing CLI)."""
    try:
        from backend.sandbox.docker_executor import is_docker_available, is_sandbox_usable as _image_ok
        return bool(is_docker_available() and _image_ok())
    except Exception:
        return False


def _custom_benchmark_name(benchmark_name: str) -> bool:
    if not benchmark_name or benchmark_name in BENCHMARK_CLASSES:
        return False
    try:
        from backend.ops.custom import slug_for_name
        return bool(slug_for_name(benchmark_name))
    except Exception:
        return False


def rescore_support(benchmark_name: str) -> dict:
    """Return ``{"mode", "reason", "sandbox_available"}`` for a benchmark name.

    ``mode`` is one of ``"text"``, ``"stored-truth"``, ``"sandbox"`` or
    ``"unsupported"``. The reason is the documented, code-verified constraint
    from the table above — the UI can show it verbatim. ``sandbox_available``
    is meaningful only for sandbox-mode benchmarks.
    """
    entry = RESCORE_SUPPORT.get(benchmark_name)
    if entry is None:
        if _custom_benchmark_name(benchmark_name):
            entry = {
                "mode": "text",
                "reason": "Custom benchmark — single generation, score_sample() only (no tools or sandbox).",
            }
        else:
            reason = (
                "Benchmark has not been verified as faithfully replayable; refusing to guess a grade."
                if benchmark_name in BENCHMARK_CLASSES
                else "Custom or unknown benchmark — no replayable built-in scorer is registered."
            )
            entry = {"mode": "unsupported", "reason": reason}
    mode = entry["mode"]
    usable = _sandbox_usable() if mode == "sandbox" else False
    reason = entry["reason"]
    if mode == "sandbox" and not usable:
        reason = f"{reason} {_SANDBOX_UNAVAILABLE}"
    return {"mode": mode, "reason": reason, "sandbox_available": usable}


def supports_rescore(benchmark_name: str) -> bool:
    """True when the benchmark is replayable *and* any required sandbox is up."""
    info = rescore_support(benchmark_name)
    return info["mode"] != "unsupported" and (
        info["mode"] != "sandbox" or info["sandbox_available"]
    )


_THINK_PREFIX_RE = re.compile(r"^\s*<think>(.*?)(?:</think>|$)", re.IGNORECASE | re.DOTALL)


def _thinking_prefix(raw: str) -> str:
    """Reasoning text for replay metadata only — never used for scoring."""
    match = _THINK_PREFIX_RE.match(raw)
    return match.group(1).strip() if match else ""


class ReplayClient:
    """Stub client with the async surface benchmarks use, backed by stored rows.

    Each call pops the next stored response, so benchmarks that legitimately
    make more than one generation could be replayed when all responses are
    available. An exhausted queue raises instead of duplicating a response —
    duplicating would invent a grade.
    """

    def __init__(self, responses: Optional[List[Any]] = None):
        self._responses: List[dict] = [self._snapshot(item) for item in (responses or [])]
        self._index = 0
        # BaseBenchmark._result() reads these flags; a replay has no detector.
        self._repetition_detected = False
        self._rep_trigger: dict = {}
        self._rep_disabled = True

    @staticmethod
    def _snapshot(item: Any) -> dict:
        """Snapshot a Result row (or a ready-made dict) before DB commits expire it."""
        if isinstance(item, dict):
            snap = dict(item)
        else:
            snap = {
                "raw_response": getattr(item, "raw_response", None) or "",
                "thinking_tokens": getattr(item, "thinking_tokens", 0) or 0,
                "response_tokens": getattr(item, "response_tokens", 0) or 0,
                "prompt_tokens": getattr(item, "prompt_tokens", 0) or 0,
            }
        snap["raw_response"] = str(snap.get("raw_response") or "")
        return snap

    def _next(self) -> dict:
        if self._index >= len(self._responses):
            raise RuntimeError(
                f"ReplayClient has no stored response for generation #{self._index + 1} "
                "— this benchmark made more model calls than the run stored; "
                "refusing to duplicate a response or guess a grade."
            )
        item = self._responses[self._index]
        self._index += 1
        return item

    def _peek(self) -> dict:
        """Build the next generation without consuming it (for direct scorers)."""
        if self._index >= len(self._responses):
            raise RuntimeError(
                "ReplayClient has no stored response — refusing to guess a grade."
            )
        return self._generation(self._responses[self._index])

    def _generation(self, item: dict) -> dict:
        raw = item["raw_response"]
        # The ONLY answer source is answer_text(); no raw-response fallback.
        answer, no_answer = answer_text({"raw_response": raw})
        return {
            "raw_response": raw,
            "answer_content": answer,
            "thinking_content": _thinking_prefix(raw),
            "no_answer": no_answer,
            "elapsed_time": 0.0,
            "tps": 0.0,
            "ttft": 0.0,
            "thinking_tokens": item.get("thinking_tokens", 0),
            "response_tokens": item.get("response_tokens", 0),
            "prompt_tokens": item.get("prompt_tokens", 0),
            "usage_raw": None,
            "request_messages": [],
            "tool_calls": [],
        }

    async def generate_completion(self, prompt=None, system_prompt=None, temperature=0.0,
                                  max_completion_tokens=None, stop_tokens=None,
                                  model_name=None, images=None, max_tokens=None, **kw) -> dict:
        return self._generation(self._next())

    async def generate_chat_completion(self, messages=None, system_prompt=None, temperature=0.0,
                                       max_tokens=None, max_completion_tokens=None,
                                       model_name=None, images=None, tools=None, **kw) -> dict:
        return self._generation(self._next())

    def get_models_metadata(self) -> dict:
        return {}

    def get_loaded_models(self) -> list:
        return []


def _json_equal(a: Any, b: Any) -> bool:
    """Compare two JSON columns structurally (key order must not count as a change)."""
    if a == b:
        return True

    def _parse(value):
        if value is None:
            return None
        try:
            return json.loads(value) if isinstance(value, str) else value
        except (TypeError, ValueError):
            return value

    return _parse(a) == _parse(b)


def _details_dict(raw: Any) -> dict:
    """Parse a scoring_details value with the canonical fallback policy."""
    return parse_json_dict(raw)


def _sample_index(dataset: List[Any]) -> Dict[str, dict]:
    """Map both explicit task ids and the ``sample_<i>`` convention to samples."""
    explicit: Dict[str, dict] = {}
    fallback: Dict[str, dict] = {}
    for i, sample in enumerate(dataset):
        if not isinstance(sample, dict):
            continue
        fallback[f"sample_{i}"] = sample
        task_id = sample.get("task_id")
        if task_id is not None and str(task_id):
            explicit[str(task_id)] = sample
    return {**fallback, **explicit}


def _synthesize_sample(row: dict) -> Optional[dict]:
    """Last-resort sample when the current dataset no longer has this task id."""
    details = _details_dict(row.get("scoring_details"))
    # A sample with neither a prompt nor any scoring metadata carries no usable
    # ground truth — guessing a grade here would be worse than skipping it.
    if not (row.get("prompt") or details):
        return None
    return {"task_id": row.get("task_id"), "prompt": row.get("prompt") or "", **details}


def _non_gradeable(row: dict, *, allow_docker_skipped: bool = False) -> bool:
    """Skip rows that were never graded — replay must not promote them.

    Delegates to the canonical predicate in backend/ops/json_fields.py (shared
    with the stats/export/queue skip semantics). ``allow_docker_skipped`` is
    the explicit opt-in that re-grades Docker-unavailable skips: the model
    answer is stored, it was simply never graded. Repetition/halted rows stay
    excluded either way, and a skip without an explicit ``docker_unavailable``
    reason is still never promoted.
    """
    return is_non_gradeable(row, allow_docker_skipped=allow_docker_skipped)


def _rescore_stored_truth(bench, row: dict, sample: dict, gen: dict) -> Optional[dict]:
    """NIAHS / RULER: grade the replayed answer against persisted ground truth."""
    details = _details_dict(row.get("scoring_details"))
    answer, _no_answer = answer_text(gen)
    name = row.get("benchmark_name") or ""
    if name == "NIAHS":
        needles = details.get("expected")
        if not isinstance(needles, dict) or not needles:
            return None
        from backend.benchmarks.niahs import _needle_found
        per_depth = {str(d): _needle_found(v, answer) for d, v in needles.items() if isinstance(v, str)}
        if not per_depth:
            return None
        correct = all(per_depth.values())
        if correct:
            err = None
        elif not answer:
            err = f"Expected keys {needles}, but the model returned no answer."
        else:
            missing = [f"{d}={v}" for d, v in needles.items() if not per_depth.get(str(d))]
            err = f"Missing keys: {', '.join(missing)}; response: '{answer[:200]}'"
        merged = {
            **details,
            "per_depth_correct": per_depth,
            "accuracy": sum(per_depth.values()) / len(per_depth),
        }
    else:  # RULER
        references = details.get("references")
        if not isinstance(references, list) or not references:
            return None
        from backend.benchmarks.ruler_tasks import string_match_all
        score = string_match_all(answer, references) if answer else 0.0
        correct = score >= 1.0
        if not answer:
            err = "Empty response"
        elif correct:
            err = None
        else:
            err = (f"Found {round(score * len(references))}/{len(references)} references "
                   f"(score {score:.2f})")
        merged = {**details, "score": round(score, 4)}
    return bench._result(
        row.get("prompt") or sample.get("prompt", ""), gen,
        extracted_code=answer[:4000],
        correct=correct,
        error_message=err,
        scoring_details=merged,
    )


def _rescore_gaia(bench, row: dict, sample: dict, gen: dict) -> Optional[dict]:
    """GAIA: re-score the stored assistant texts; never re-run tools."""
    raw = gen.get("raw_response") or ""
    segments = [seg for seg in raw.split("\n---\n") if seg.strip()]
    if not segments:
        return None
    # Strip think blocks per turn — the official extractor must see answers only.
    conversation = [
        {"role": "assistant", "content": answer_text({"raw_response": seg})[0]}
        for seg in segments
    ]
    conversation = [m for m in conversation if m["content"]]
    if not conversation:
        return None
    try:
        scored = bench.score(sample, conversation, conversation[-1]["content"])
    except Exception as exc:
        raise RuntimeError(f"GAIA score() failed: {exc}") from exc
    details = scored.get("details") or {}
    merged = {
        **_details_dict(row.get("scoring_details")),
        "score": scored.get("score", 0.0),
        **details,
    }
    prompt = row.get("prompt") or "\n".join(
        m.get("content", "") for m in (sample.get("turns") or []) if m.get("role") == "user"
    )
    return bench._result(
        prompt, gen,
        extracted_code=details.get("extracted_answer", ""),
        correct=bool(scored.get("correct", False)),
        error_message=None if scored.get("correct") else details.get("error"),
        scoring_details=merged,
    )


def _rescore_bfcl_multi(bench, row: dict, sample: dict, gen: dict) -> Optional[dict]:
    """BFCL multi-turn: re-check the stored per-turn calls (no new model calls)."""
    details = _details_dict(row.get("scoring_details"))
    model_turns = details.get("per_turn_output")
    if not isinstance(model_turns, list) or not model_turns:
        return None
    from backend.sandbox.bfcl_checker import multi_turn_simplified_checker
    check = multi_turn_simplified_checker(
        model_turns=model_turns,
        ground_truth_turns=sample.get("answer", []),
        test_category=details.get("category") or sample.get("category", "multi_turn_base"),
        excluded_function=sample.get("excluded_function", ""),
        missed_function=sample.get("missed_function", ""),
    )
    correct = bool(check.get("valid"))
    merged = {**details, "checker_result": check}
    return bench._result(
        row.get("prompt") or "", gen,
        extracted_code=json.dumps(model_turns),
        correct=correct,
        error_message=None if correct else check.get("error_message"),
        scoring_details=merged,
    )


def _rescore_aider(bench, row: dict, sample: dict, gen: dict,
                   *, sandbox_available: bool) -> Optional[dict]:
    """Aider Polyglot: re-run Docker tests on the stored final extracted code.

    The sample can make two model calls; only the final code is stored. We grade
    exactly that stored code and preserve the stored ``attempts`` count.
    """
    if not sandbox_available:
        return None
    from backend.sandbox.safe_executor import check_correctness_aider
    edited_code = (row.get("extracted_code") or "").strip()
    if not edited_code:
        return None
    try:
        tr = check_correctness_aider(sample, edited_code, timeout=300)
    except RuntimeError:
        return None
    details = dict(_details_dict(row.get("scoring_details")))
    details.pop("skipped", None)
    details.pop("skip_reason", None)
    prompt = row.get("prompt") or bench._build_prompt(sample)
    return bench._result(
        prompt, gen,
        extracted_code=edited_code,
        correct=bool(tr.get("success")),
        error_message=(None if tr.get("success") else
                       (tr.get("error") or (tr.get("stderr") or "")[:500] or "Tests failed")),
        scoring_details=details,  # attempts/category lineage preserved verbatim
    )


def list_rescoreable(run_id: int) -> dict:
    """UI-facing readout: can this run be re-graded, and why (not)?

    Returns ``{"benchmark", "mode", "reason", "eligible", "result_count",
    "empty_count"}``. Missing runs raise :class:`RunNotFoundError`; active
    runs are reported as ineligible with an explicit reason rather than raising.
    """
    with get_db() as db:
        run = db.query(Run).filter(Run.id == run_id).first()
        if not run:
            raise RunNotFoundError(run_id)
        info = rescore_support(run.benchmark_name or "")
        result_count = db.query(Result).filter(Result.run_id == run_id).count()
        empty_count = sum(
            1 for (raw,) in db.query(Result.raw_response).filter(Result.run_id == run_id)
            if not (raw or "").strip()
        )
        reason = info["reason"]
        eligible = info["mode"] != "unsupported" and (
            info["mode"] != "sandbox" or info["sandbox_available"]
        )
        if run.status not in _TERMINAL_STATUSES:
            eligible = False
            reason = f"Run is {run.status}; wait for it to finish. {reason}"
        return {
            "benchmark": run.benchmark_name,
            "mode": info["mode"],
            "reason": reason,
            "eligible": bool(eligible),
            "result_count": result_count,
            "empty_count": empty_count,
        }


def rescore_run(run_id: int, *, dry_run: bool = False,
                max_samples: Optional[int] = None,
                include_skipped: bool = False) -> dict:
    """Re-grade finished run ``run_id`` with current scorers, without the model.

    ``include_skipped`` also replays rows that were skipped because Docker was
    unavailable (their stored answer was never graded); other skips, repeats
    and halted rows stay excluded.

    Raises :class:`RunNotFoundError` (404) for a missing run and
    :class:`RunStateError` (409) for an active run or an unsupported benchmark.
    For sandbox-mode benchmarks with no usable Docker image, returns a
    structured ``"skipped"`` summary with a clear reason instead of raising.

    Summary keys: ``run_id, benchmark, mode, dry_run, status, reason, scored,
    changed, skipped_empty, skipped_no_sample, skipped_aggregate,
    skipped_non_gradeable, before_correct, after_correct, errors, diffs,
    scorer_rev``.
    """
    with get_db() as db:
        run = db.query(Run).filter(Run.id == run_id).first()
        if not run:
            raise RunNotFoundError(run_id)
        if run.status not in _TERMINAL_STATUSES:
            raise RunStateError(
                f"Cannot rescore run {run_id} — it is still {run.status}. "
                "Finish or halt it first."
            )

        benchmark_name = run.benchmark_name
        info = rescore_support(benchmark_name)
        mode = info["mode"]
        base_summary = {
            "run_id": run_id,
            "benchmark": benchmark_name,
            "mode": mode,
            "dry_run": bool(dry_run),
            "include_skipped": bool(include_skipped),
            "status": "ok",
            "reason": info["reason"],
            "scored": 0,
            "changed": 0,
            "skipped_empty": 0,
            "skipped_no_sample": 0,
            "skipped_aggregate": 0,
            "skipped_non_gradeable": 0,
            "before_correct": 0,
            "after_correct": 0,
            "errors": [],
            "diffs": [],
            "scorer_rev": SCORER_REV,
        }
        if mode == "unsupported":
            raise RunStateError(
                f"Cannot rescore {benchmark_name}: {info['reason']}"
            )
        if mode == "sandbox" and not info["sandbox_available"]:
            base_summary.update({"status": "skipped", "reason": info["reason"]})
            return base_summary

        params = run.get_parameters() or {}
        model_name = run.model_name
        quick_test = bool(params.get("quick_test"))
        rows = db.query(Result).filter(Result.run_id == run_id).order_by(Result.id).all()
        if max_samples is not None and max_samples >= 0:
            rows = rows[:max_samples]

        snapshots = [
            {
                "task_id": r.task_id,
                "prompt": r.prompt,
                "raw_response": r.raw_response,
                "scoring_details": r.scoring_details,
                "extracted_code": r.extracted_code,
                "error_message": r.error_message,
                "error_category": r.error_category,
                "finish_reason": r.finish_reason,
                "benchmark_name": benchmark_name,
                "thinking_tokens": r.thinking_tokens or 0,
                "response_tokens": r.response_tokens or 0,
                "prompt_tokens": r.prompt_tokens or 0,
                "correct": bool(r.correct),
                "_row": r,
            }
            for r in rows
        ]
        gradable = [s for s in snapshots if s["task_id"] not in AGGREGATE_TASK_IDS]
        base_summary["skipped_aggregate"] = len(snapshots) - len(gradable)
        base_summary["before_correct"] = sum(1 for s in gradable if s["correct"])
        after_correct = base_summary["before_correct"]

        # One benchmark instance per run; its client is swapped per sample so
        # each regrade gets exactly one replayed generation (no model calls).
        bench = _instantiate_benchmark(
            benchmark_name, db, ReplayClient(), quick_test=quick_test,
            hard=(benchmark_name == "BigCodeBench-Hard"),
        )
        try:
            dataset = bench.load_dataset() or []
        except Exception as exc:
            raise RunStateError(
                f"Cannot rescore run {run_id}: dataset for {benchmark_name} could not be "
                f"loaded ({exc}). Re-run the benchmark instead."
            ) from exc
        index = _sample_index(dataset)

        pending: List[Result] = []
        for snap in gradable:
            task_id = snap["task_id"]
            if not (snap["raw_response"] or "").strip():
                base_summary["skipped_empty"] += 1
                continue
            if _non_gradeable(snap, allow_docker_skipped=include_skipped):
                base_summary["skipped_non_gradeable"] += 1
                continue

            sample = index.get(str(task_id))
            if sample is None:
                sample = _synthesize_sample(snap)
                if sample is None:
                    base_summary["skipped_no_sample"] += 1
                    continue
                logger.warning(
                    "Rescore run %s: task %s is absent from the current dataset; "
                    "using a sample synthesized from the stored Result.", run_id, task_id,
                )

            bench.client = ReplayClient([snap])
            try:
                if mode == "stored-truth":
                    result_data = _rescore_stored_truth(bench, snap, sample, bench.client._peek())
                elif benchmark_name == "GAIA":
                    result_data = _rescore_gaia(bench, snap, sample, bench.client._peek())
                elif benchmark_name == "BFCL" and _details_dict(snap["scoring_details"]).get("multi_turn"):
                    result_data = _rescore_bfcl_multi(bench, snap, sample, bench.client._peek())
                elif benchmark_name == "Aider Polyglot":
                    result_data = _rescore_aider(
                        bench, snap, sample, bench.client._peek(),
                        sandbox_available=info["sandbox_available"],
                    )
                else:
                    # The judge is suspended: replay must reproduce a grade
                    # offline, never call today's judge endpoint.
                    with judge_suspended():
                        result_data = _run_async(bench.evaluate_sample(sample, params, model_name))
            except Exception as exc:
                logger.warning("Rescore run %s: task %s regrade failed: %s", run_id, task_id, exc)
                base_summary["errors"].append({"task_id": task_id, "error": str(exc)})
                continue
            if not isinstance(result_data, dict):
                # A specialized path could not reconstruct enough state (e.g.
                # missing stored ground truth) — never guess a grade.
                base_summary["skipped_no_sample"] += 1
                continue

            # Reuse the production record builder for exact scoring_details
            # shape/category handling, then copy ONLY scoring columns.
            candidate = BaseBenchmark._result_to_record(run_id, sample, 0, result_data, params)
            new_meta = json.loads(candidate.sample_meta_json or "{}") if candidate.sample_meta_json else {}
            if not isinstance(new_meta, dict):
                new_meta = {}
            values = {
                "correct": bool(candidate.correct),
                "error_message": candidate.error_message,
                "extracted_code": candidate.extracted_code,
                "scoring_details": candidate.scoring_details,
                "error_category": candidate.error_category,
                "finish_reason": candidate.finish_reason,
                "_meta_updates": {k: v for k, v in new_meta.items() if k in _META_SCORING_KEYS},
            }

            # Keep the original judge verdict/provenance: the replay graded
            # with the heuristic (judge suspended), which is not new evidence.
            old_details = _details_dict(snap["scoring_details"])
            new_details = _details_dict(values["scoring_details"])
            preserved = {k: old_details[k] for k in _JUDGE_PROVENANCE_KEYS
                         if new_details.get(k) is None and old_details.get(k) is not None}
            if preserved:
                new_details.update(preserved)
                values["scoring_details"] = json.dumps(new_details)

            row = snap["_row"]
            changed_fields = []
            if bool(row.correct) != values["correct"]:
                changed_fields.append("correct")
            for key in ("error_message", "extracted_code", "error_category", "finish_reason"):
                if getattr(row, key) != values[key]:
                    changed_fields.append(key)
            if not _json_equal(row.scoring_details, values["scoring_details"]):
                changed_fields.append("scoring_details")
            existing_meta = row.get_meta()
            meta_changed = any(
                k in values["_meta_updates"] and existing_meta.get(k) != v
                for k, v in values["_meta_updates"].items()
            )
            if meta_changed:
                changed_fields.append("sample_meta_json")

            base_summary["scored"] += 1
            after_correct += int(values["correct"]) - int(snap["correct"])
            if changed_fields:
                base_summary["changed"] += 1
                base_summary["diffs"].append({"task_id": task_id, "fields": changed_fields})
                if not dry_run:
                    row.correct = values["correct"]
                    row.error_message = values["error_message"]
                    row.extracted_code = values["extracted_code"]
                    row.scoring_details = values["scoring_details"]
                    # finish_reason/error_category are streaming/scoring evidence:
                    # only replace them when the new result actually supplies one.
                    if values["finish_reason"] is not None:
                        row.finish_reason = values["finish_reason"]
                    if values["error_category"] is not None:
                        row.error_category = values["error_category"]
                    if meta_changed:
                        merged = dict(existing_meta)
                        merged.update(values["_meta_updates"])
                        row.sample_meta_json = json.dumps(merged, default=str)
                    pending.append(row)
                    if len(pending) >= _COMMIT_BATCH:
                        db.commit()
                        pending = []

        base_summary["after_correct"] = after_correct
        if not dry_run:
            if pending:
                db.commit()
            if base_summary["scored"]:
                # Recompute derived run metrics (BMS, safety/XSTest rates,
                # tectonic/MAST aggregates, Personal's aggregate row) from the
                # regraded rows. Best-effort: a hook failure must never break
                # the rescore, and its own commits persist real changes.
                try:
                    bench._finalize_derived_metrics(run, run_id, logger)
                except Exception:
                    logger.warning(
                        "Rescore run %s: derived-metric finalization failed",
                        run_id, exc_info=True,
                    )
                    try:
                        db.rollback()
                    except Exception:
                        pass
                # Merge-only: every pre-existing run-meta key is preserved.
                run.set_meta({
                    "last_rescore_at": datetime.now(timezone.utc).isoformat(),
                    "last_rescore_scorer_rev": SCORER_REV,
                })
                db.commit()
        return base_summary
