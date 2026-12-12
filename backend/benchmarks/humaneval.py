import logging
import re
import textwrap
from typing import Dict, Any, List
from sqlalchemy.orm import Session

from backend.benchmarks import humaneval_shared
from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import answer_text, NO_ANSWER_ERROR
from backend.lm_studio.client import LMStudioClient
from backend.sandbox.safe_executor import (
    SandboxUnavailableError,
    check_correctness_humaneval,
)

logger = logging.getLogger(__name__)

def extract_python_code(raw_text: str, entry_point: str) -> str:
    """Extract Python code from model output. Multi-stage: fence → contiguous lines → raw fallback."""
    if not raw_text or not raw_text.strip():
        return ""

    # Stage 1: ```python fences (last block wins: a model often shows a first
    # attempt and then the corrected solution)
    matches = re.findall(r"\s*```python\s*(.*?)\s*```", raw_text, re.DOTALL | re.IGNORECASE)
    if matches:
        code = textwrap.dedent(matches[-1]).strip()
        if code:
            return code

    # Stage 2: generic fences
    matches = re.findall(r"\s*```\w*\s*(.*?)\s*```", raw_text, re.DOTALL)
    if matches:
        code = textwrap.dedent(matches[-1]).strip()
        if code:
            return code

    # Stage 3: contiguous code lines
    lines = raw_text.split('\n')
    code_lines = []

    def _looks_like_code(stripped):
        if any(stripped.startswith(kw) for kw in ['def ', 'class ', 'for ', 'if ', 'while ',
                                                    'return ', 'import ', 'from ', 'assert ',
                                                    'print(', 'raise ', 'yield ', 'del ',
                                                    '[', ']', '{', '}', ':', 'self.', 'try',
                                                    'except ', 'finally ', 'with ', 'elif ']):
            return True
        if re.search(r'^[A-Za-z_]\w*\s*[+\-*/%&|^]?=', stripped):
            return True
        if re.search(r'^[A-Za-z_][\w.]*\(', stripped):
            return True
        return False

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        if _looks_like_code(stripped):
            code_lines.append(line)
        else:
            if code_lines and len(code_lines) > 1:
                return textwrap.dedent('\n'.join(code_lines)).strip()

    return textwrap.dedent(raw_text).strip()


def _validate_and_prepare_code(extracted_code: str, entry_point: str, prompt: str) -> tuple[str, bool]:
    """Validate extracted code and prepare runnable version."""
    if not extracted_code or not extracted_code.strip():
        return "", False

    has_definition = bool(re.search(rf'def\s+{re.escape(entry_point)}\s*\(', extracted_code))

    if has_definition:
        return extracted_code.strip(), True

    sig_line = None
    for ln in prompt.splitlines():
        if re.match(rf'def\s+{re.escape(entry_point)}\s*\(', ln):
            sig_line = ln
            break
    if sig_line:
        dedented = textwrap.dedent(extracted_code)
        runnable_code = f"{sig_line}\n{textwrap.indent(dedented, '    ')}".rstrip()
        return runnable_code.strip(), True

    return "", False


class HumanEvalBenchmark(BaseBenchmark):
    # Subclasses (HumanEval+) tune these instead of duplicating the extraction
    # and grading pipeline; the base keeps its original scoring behavior.
    DATASET_FILE = "humaneval_full.json"
    CATEGORY = "HumanEval"
    EVAL_TIMEOUT = 10.0
    USE_CODE_SIZE_TIMEOUT = True

    def __init__(self, db: Session, client: LMStudioClient, quick_test: bool = False):
        super().__init__(db, client, quick_test)
        self._he_pair_token: str | None = None
        self._he_pair_role: str | None = None

    async def _paired_generation(self, sample: Dict[str, Any], params: Dict[str, Any],
                                 model_name: str, prompt: str) -> dict:
        """Generate once per paired task; the companion reuses that generation.

        Only runs whose parameters carry ``_he_pair_token`` participate. The
        cache key includes the question's entry point and generation config,
        so a genuinely different question or changed settings never reuses a
        stale answer. Anti-loop state travels with the generation: a sample the
        primary aborted must be aborted (and scored identically) in the peer.
        """
        token = humaneval_shared.pair_token(params)
        if token:
            self._he_pair_token = token
            self._he_pair_role = params.get("_he_pair_role")
        key = humaneval_shared.entry_key(
            sample.get("task_id", ""), sample.get("entry_point", ""),
            humaneval_shared.config_digest(params))
        cached = humaneval_shared.get(token, key)
        if cached is not None:
            # No generation runs here, so mirror the primary's anti-loop state
            # explicitly (a stale flag from the previous sample would otherwise
            # mark this sample as a repetition).
            self.client._repetition_detected = bool(cached.get("repetition"))
            self.client._rep_trigger = cached.get("rep_trigger") or {}
            return cached["generation"]

        generation = await self._generate(
            prompt, params, model_name, stop_tokens=["\nif __name__"])
        if token:
            humaneval_shared.store(token, key, {
                "generation": generation,
                "repetition": bool(getattr(self.client, "_repetition_detected", False)),
                "rep_trigger": getattr(self.client, "_rep_trigger", None),
            })
        return generation

    def cleanup(self) -> None:
        # The companion is the last consumer of a pair's cached generations.
        # A primary that ran alone (companion halted/deleted) leaves them to
        # the cache's TTL eviction.
        if self._he_pair_role == "secondary":
            humaneval_shared.clear(self._he_pair_token)

    def load_dataset(self) -> List[Dict[str, Any]]:
        path = self._resolve_dataset(self.DATASET_FILE, fetch_hint="Run 'scripts/fetch_humaneval.py' to download it.")
        return self._load_json_cached(path)

    def _timeout_for(self, code_size: int) -> float:
        """Cap by code size for classic HumanEval; expanded suites need a flat budget."""
        if self.USE_CODE_SIZE_TIMEOUT:
            return min(self.EVAL_TIMEOUT, max(5.0, 3.0 + (code_size / 500)))
        return self.EVAL_TIMEOUT

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        prompt = sample.get("prompt", "")
        entry_point = sample.get("entry_point", "")
        test_suite = sample.get("test", "")
        _task_id = sample.get("task_id", "")

        generation = await self._paired_generation(sample, params, model_name, prompt)

        # Grade only the think-stripped answer — never the reasoning stream,
        # even as a fallback (an empty answer must fail, not resuscitate
        # fenced code from the think block).
        answer_content, no_answer = answer_text(generation)
        extracted_code = extract_python_code(answer_content, entry_point)

        runnable_code, is_valid = _validate_and_prepare_code(extracted_code, entry_point, prompt)

        if not is_valid:
            return self._result(prompt, generation, extracted_code=extracted_code,
                                error_message=NO_ANSWER_ERROR if no_answer else "Code preparation failed: empty or invalid response",
                                scoring_details={"category": self.CATEGORY})

        try:
            timeout = self._timeout_for(len(runnable_code))
            result = check_correctness_humaneval(
                entry_point=entry_point,
                prompt=prompt,
                completion=runnable_code,
                test_suite=test_suite,
                timeout=timeout,
            )
            correct = result["passed"]
            error_msg = None if result["passed"] else result["result"]
            if error_msg:
                error_msg = error_msg[:1500]
        except SandboxUnavailableError as e:
            # Docker unreachable mid-run (or never up): the sample was never
            # graded — record it as skipped (excluded from correctness/token
            # averages, re-runnable via retry-failed), not as a wrong answer.
            logger.warning("%s %s: Docker unavailable mid-run (%s) — skipping", self.CATEGORY, _task_id, e)
            return self._result(prompt, generation, extracted_code=extracted_code,
                                error_message=f"Skipped: {e}",
                                scoring_details={"category": self.CATEGORY, "skipped": True,
                                                 "skip_reason": "docker_unavailable"})
        except Exception as e:
            return self._result(prompt, generation, extracted_code=extracted_code,
                                error_message=f"Execution error: {str(e)[:500]}",
                                scoring_details={"category": self.CATEGORY})

        return self._result(prompt, generation, extracted_code=extracted_code,
                            correct=correct, error_message=error_msg,
                            scoring_details={"category": self.CATEGORY})

    def generate_diff(self, sample: dict, result_data: dict) -> str:
        import difflib
        from html import escape
        prompt = sample.get("prompt", "")
        entry_point = sample.get("entry_point", "")
        canonical = (prompt + "\n" + sample.get("canonical_solution", "")).splitlines()
        generated = (result_data.get("extracted_code") or "").splitlines()
        if entry_point not in (result_data.get("extracted_code") or ""):
            generated = (prompt + "\n" + (result_data.get("extracted_code") or "")).splitlines()
        canonical = [escape(line) for line in canonical]
        generated = [escape(line) for line in generated]
        diff_html = difflib.HtmlDiff(wrapcolumn=90).make_table(
            canonical, generated,
            fromdesc="✅ Ground-Truth Solution",
            todesc="❌ Model Generated Code",
            context=False
        )
        # Styling lives in frontend/src/index.css (.diff-table-wrap) so the
        # table follows the active theme instead of a hardcoded dark palette.
        return f"""
<div class="diff-table-wrap">
{diff_html}
</div>"""
