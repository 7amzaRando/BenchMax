"""CRUXEval (cruxeval-org/cruxeval, Meta, MIT) — code execution reasoning.

800 functions x 2 tasks = 1,600 prompts: output prediction (scored on the host
with a stricter literal comparison than the official harness, which uses
``eval()`` — so values like ``1+1`` do NOT score even when equal) and input
generation (Docker-only, graded inside the benchmax-sandbox image). When
Docker is unavailable the input half is skipped with a warning — never fails
the run, and skipped samples are excluded from correctness/token stats.
"""
import ast
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import answer_text

logger = logging.getLogger(__name__)

_ANSWER_RE = re.compile(r"\[ANSWER\](.*?)\[/ANSWER\]", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"^```(?:python|json)?\s*|\s*```$")


class CRUXEvalBenchmark(BaseBenchmark):
    def __init__(self, db, client, quick_test=False):
        super().__init__(db, client, quick_test)
        self._docker_usable_cache: bool | None = None

    def _docker_usable(self) -> bool:
        """Probe once per run whether the Docker sandbox can grade input tasks."""
        if self._docker_usable_cache is None:
            try:
                from backend.sandbox.docker_executor import is_sandbox_usable
                self._docker_usable_cache = bool(is_sandbox_usable())
            except Exception:
                self._docker_usable_cache = False
        return self._docker_usable_cache

    def load_dataset(self) -> List[Dict[str, Any]]:
        path = self._resolve_dataset(
            "cruxeval_full.json", mini_name="cruxeval_mini.json",
            fetch_hint="Run 'scripts/fetch_cruxeval.py' to download it.",
        )
        data = self._load_json_cached(path)
        for item in data:
            item["task_id"] = str(item.get("task_id", f"cruxeval/{item.get('task', '?')}/{item.get('sample_id', 'unknown')}"))
        return data

    # ── Answer extraction ──────────────────────────────────────────

    @staticmethod
    def _extract_answer(text: str) -> str:
        blocks = _ANSWER_RE.findall(text or "")
        candidate = blocks[-1].strip() if blocks else None
        if candidate is None:
            lines = [l for l in (text or "").splitlines() if l.strip()]
            candidate = lines[-1].strip() if lines else ""
        candidate = _FENCE_RE.sub("", candidate).strip()
        candidate = re.sub(r"\s*#\s*done\s*$", "", candidate, flags=re.IGNORECASE).strip()
        return candidate

    @staticmethod
    def _split_f_call(s: str) -> Tuple[Optional[str], str]:
        """Split a string at the first balanced ``f(...)`` call.

        Returns (args_src, rest) where args_src is the balanced contents of
        the first `f(...)` call (or None), rest is the remainder after the
        closing paren.
        """
        m = re.search(r"\bf\s*\(", s)
        if not m:
            return None, s
        depth = 0
        in_str: Optional[str] = None
        escape = False
        start = m.end()
        for i in range(start, len(s)):
            ch = s[i]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == in_str:
                    in_str = None
                continue
            if ch in "'\"":
                in_str = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                if depth == 0:
                    return s[start:i], s[i + 1:]
                depth -= 1
        return None, s

    @staticmethod
    def _strip_output_prefix(answer: str) -> str:
        """Drop the `assert f(...) ==` prefix; return the literal expression."""
        s = (answer or "").strip()
        args, rest = CRUXEvalBenchmark._split_f_call(s)
        if args is None:
            return s
        rest = rest.strip()
        m = re.match(r"^==\s*", rest)
        if m:
            return rest[m.end():].strip()
        return rest

    # ── Scoring ────────────────────────────────────────────────────

    @staticmethod
    def _score_output(answer: str, expected_src: str) -> Tuple[bool, Optional[str]]:
        expr = CRUXEvalBenchmark._strip_output_prefix(answer)
        try:
            got = ast.literal_eval(expr)
        except Exception:
            # Fallback: the prefix-stripper can mangle a literal that itself
            # contains an `f(...)` substring (e.g. a string like "i f (x) {y = 1;}").
            # Accept the raw answer as a bare literal — still structural, still
            # requires exact equality, so no vacuous pass.
            try:
                got = ast.literal_eval((answer or "").strip())
            except Exception:
                return False, "non-literal answer"
        try:
            expected = ast.literal_eval(expected_src)
        except Exception:
            return False, "non-literal expected output (dataset error)"
        if got == expected:
            return True, None
        return False, f"expected {expected_src!r}, got {expr!r}"

    @staticmethod
    def _extract_input_args(answer: str) -> str:
        """Keep only the argument list of the f(...) call."""
        s = (answer or "").strip()
        args, _ = CRUXEvalBenchmark._split_f_call(s)
        if args is not None:
            return args.strip()
        # Model answered with the bare argument list — use as-is; the
        # sandbox literal_evals it and fails closed on non-literals.
        return s

    # ── Benchmark ──────────────────────────────────────────────────

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        prompt = sample.get("prompt", "")
        task = sample.get("task", "output")
        sample_id = sample.get("sample_id", "")
        base_details = {"category": task, "task": task, "sample_id": sample_id}

        if task == "input" and not self._docker_usable():
            # Skip BEFORE generation: no LLM time/tokens on an ungradeable sample.
            return self._result(
                prompt, {},
                extracted_code="",
                correct=False,
                error_message=(
                    "Skipped: Docker sandbox unavailable (daemon not running or "
                    "benchmax-sandbox image not built) — start Docker Desktop and "
                    "build the image to grade input-generation questions."
                ),
                scoring_details={**base_details, "skipped": True, "skip_reason": "docker_unavailable"},
            )

        gen = await self._generate(prompt, params, model_name)
        response, _no_answer = answer_text(gen)
        answer = self._extract_answer(response)
        details = {**base_details, "answer": answer[:500], "expected": sample.get("output")}

        if not answer:
            return self._result(
                prompt, gen,
                extracted_code="",
                correct=False,
                error_message="Empty response",
                scoring_details=details,
            )

        if task == "output":
            correct, err = self._score_output(answer, sample.get("output", ""))
        else:
            args = self._extract_input_args(answer)
            from backend.sandbox.safe_executor import (
                SandboxUnavailableError,
                check_correctness_cruxeval,
            )
            try:
                res = check_correctness_cruxeval(sample.get("code", ""), args, sample.get("output", ""))
            except SandboxUnavailableError as e:
                # Daemon died after the per-run probe (or was never up for this
                # sample): skip, don't fail — the documented Docker-absent path.
                logger.warning("CRUXEval %s: Docker unavailable mid-run (%s) — skipping", sample.get("sample_id"), e)
                return self._result(
                    prompt, gen,
                    extracted_code=answer[:4000],
                    correct=False,
                    error_message=f"Skipped: {e}",
                    scoring_details={**base_details, "skipped": True, "skip_reason": "docker_unavailable"},
                )
            correct = bool(res.get("passed"))
            err = None if correct else res.get("result", "failed")
            details["args"] = args[:500]

        return self._result(
            prompt, gen,
            extracted_code=answer[:4000],
            correct=correct,
            error_message=err,
            scoring_details=details,
        )
