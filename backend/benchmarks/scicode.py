"""SciCode (SciCode1/SciCode) — multi-step scientific coding.

80 problems / 341 sub-steps, generated one call per sub-step (multistep setting
from the official repo). Grading is Docker-only via the sandbox executor and
requires data/scicode_test_data.h5 (Google Drive, ~1 GB) — without it nothing
can be graded. The three steps with no test cases (upstream-skipped) are
reported as skipped, never as failures.
"""
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import NO_ANSWER_ERROR, answer_text

logger = logging.getLogger(__name__)

# Multistep prompt template, based on github.com/scicode-bench/SciCode
# (eval/data/multistep_template.txt, MIT) with one disclosed addition: the
# PROBLEM DESCRIPTION section is now populated with the problem's description,
# input/output spec and (when present) background, and every step carries its
# own background block. Upstream expects the background knowledge to be in
# context; omitting it understates official SciCode scores.
MULTISTEP_TEMPLATE = """PROBLEM DESCRIPTION:
{problem_description}

You will be provided with problem steps along with background knowledge necessary for solving the problem. Your task will be to develop a Python solution focused on the next step of the problem-solving process.

PROBLEM STEPS AND FUNCTION CODE:
Here, you'll find the Python code for the initial steps of the problem-solving process. This code is integral to building the solution.

{problem_steps_str}

NEXT STEP - PROBLEM STEP AND FUNCTION HEADER:
This part will describe the next step in the problem-solving process. A function header will be provided, and your task is to develop the Python code for this next step based on the provided description and function header.

{next_step_str}

DEPENDENCIES:
Use only the following dependencies in your solution. Do not include these dependencies at the beginning of your code.

{dependencies}

RESPONSE GUIDELINES:
Now, based on the instructions and information provided above, write the complete and executable Python program for the next step in a single block.
Your response should focus exclusively on implementing the solution for the next step, adhering closely to the specified function header and the context provided by the initial steps.
Your response should NOT include the dependencies and functions of all previous steps. If your next step function calls functions from previous steps, please make sure it uses the headers provided without modification.
DO NOT generate EXAMPLE USAGE OR TEST CODE in your response. Please make sure your response python code in format of ```python```.
"""

_FENCE_RE = re.compile(r"```(?:python)?\s*\n(.*?)```", re.DOTALL)


def _extract_python_block(text: str) -> str:
    """Extract the last fenced python block; fall back to raw def/class code."""
    blocks = _FENCE_RE.findall(text or "")
    if blocks:
        return blocks[-1].strip()
    s = (text or "").strip()
    for needle in ("def ", "class "):
        idx = s.find(needle)
        if idx != -1:
            return s[idx:].strip()
    return ""


class SciCodeBenchmark(BaseBenchmark):
    def __init__(self, db, client, quick_test=False):
        super().__init__(db, client, quick_test)
        self._docker_ok_cache: Optional[bool] = None

    def load_dataset(self) -> List[Dict[str, Any]]:
        path = self._resolve_dataset(
            "scicode_full.json", mini_name="scicode_mini.json",
            fetch_hint="Run 'scripts/fetch_scicode.py' to download it (problems + ~1 GB test_data.h5).",
        )
        data = self._load_json_cached(path)
        for item in data:
            item["task_id"] = str(item.get("task_id", f"scicode/{item.get('problem_id', 'unknown')}"))
        return data

    # ── Prompt construction ──────────────────────────────────────────

    @staticmethod
    def _problem_description_str(problem: Dict[str, Any]) -> str:
        parts = []
        if problem.get("description"):
            parts.append(str(problem["description"]).rstrip())
        if problem.get("io"):
            parts.append("Input/Output:\n" + str(problem["io"]).rstrip())
        if problem.get("background"):
            parts.append("Background:\n" + str(problem["background"]).rstrip())
        return "\n\n".join(parts)

    @staticmethod
    def _problem_steps_str(problem: Dict[str, Any], num_steps: int, code_so_far: List[str]) -> str:
        lines = []
        for i in range(num_steps - 1):
            step = problem["sub_steps"][i]
            lines.append(step["description"])
            bg = (step.get("background") or "").strip()
            if bg:
                lines.append(f"Background:\n{bg}")
            if i < len(code_so_far):
                lines.append(code_so_far[i])
            lines.append("------")
        return "\n\n".join(lines[:-1]) if lines else ""

    @staticmethod
    def _next_step_str(problem: Dict[str, Any], num_steps: int) -> str:
        step = problem["sub_steps"][num_steps - 1]
        header = step["function_header"]
        bg = (step.get("background") or "").strip()
        bg_block = f"Background:\n{bg}\n\n" if bg else ""
        return (
            f"{step['description']}\n\n{bg_block}{header}\n\n{step.get('return_line', '')}"
        )

    @classmethod
    def _build_prompt(cls, problem: Dict[str, Any], num_steps: int, code_so_far: List[str]) -> str:
        return MULTISTEP_TEMPLATE.format(
            problem_description=cls._problem_description_str(problem),
            problem_steps_str=cls._problem_steps_str(problem, num_steps, code_so_far),
            next_step_str=cls._next_step_str(problem, num_steps),
            dependencies=problem.get("dependencies", ""),
        )

    # ── Benchmark ────────────────────────────────────────────────────

    def _preflight_skip(self, sample: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Return a skip result when the sample cannot be graded at all.

        Generating N steps of code that nothing can execute wastes minutes per
        problem, so the H5 targets and the Docker sandbox are checked before
        the first model call. Isolated as a method so unit tests can bypass
        the environment probe and exercise grading with a mocked sandbox.
        """
        h5_path = str(Path(__file__).parents[2] / "data" / "scicode_test_data.h5")
        if not Path(h5_path).is_file():
            return self._result(
                "", {},
                extracted_code="",
                correct=False,
                error_message=(
                    f"Skipped: SciCode numeric test data (H5, ~1 GB) not found at {h5_path}. "
                    "Run scripts/fetch_scicode.py or use the dataset installer before running SciCode."
                ),
                scoring_details={"category": sample.get("category"), "skipped": True,
                                 "skip_reason": "h5_missing"},
            )
        if self._docker_ok_cache is None:
            try:
                from backend.sandbox.docker_executor import is_sandbox_usable
                self._docker_ok_cache = bool(is_sandbox_usable())
            except Exception:
                self._docker_ok_cache = False
        if not self._docker_ok_cache:
            return self._result(
                "", {},
                extracted_code="",
                correct=False,
                error_message=(
                    "Skipped: Docker sandbox unavailable (daemon not running or "
                    "benchmax-sandbox image not built) — SciCode grades inside Docker."
                ),
                scoring_details={"category": sample.get("category"), "skipped": True,
                                 "skip_reason": "docker_unavailable"},
            )
        return None

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        steps = sample.get("sub_steps", [])
        dependencies = sample.get("dependencies", "")
        problem_id = str(sample.get("problem_id", ""))

        skip = self._preflight_skip(sample)
        if skip is not None:
            return skip

        code_so_far: List[str] = []
        prompts: List[str] = []
        total_elapsed = 0.0
        total_thinking = 0
        total_response = 0
        total_prompt_tokens = 0
        first_ttft = 0.0
        last_gen: Optional[Dict[str, Any]] = None

        for num_steps in range(1, len(steps) + 1):
            prompt = self._build_prompt(sample, num_steps, code_so_far)
            prompts.append(prompt)
            gen = await self._generate(prompt, params, model_name)
            last_gen = gen
            if num_steps == 1:
                first_ttft = gen.get("ttft", 0.0)
            total_elapsed += gen.get("elapsed_time", 0.0)
            total_thinking += int(gen.get("thinking_tokens", 0))
            total_response += int(gen.get("response_tokens", 0))
            total_prompt_tokens += int(gen.get("prompt_tokens", 0))
            answer, no_answer = answer_text(gen)
            if not answer.strip():
                # An empty/cut-off generation cannot produce a valid step.
                return self._result(
                    prompt, gen,
                    extracted_code="",
                    correct=False,
                    error_message=(NO_ANSWER_ERROR if no_answer else "Empty response"),
                    scoring_details={"category": sample.get("category"), "skipped": False,
                                     "skip_reason": "empty_answer"},
                )
            code = _extract_python_block(answer)
            code_so_far.append(code)

        # Accumulate dependencies + code through each step for grading.
        accumulated: List[str] = []
        running = dependencies.rstrip() + "\n"
        for i, code in enumerate(code_so_far):
            running += "\n\n" + code
            accumulated.append(running)

        steps_payload = [
            {
                "step_id": steps[i].get("step_number"),
                "code": accumulated[i],
                "test_cases": steps[i].get("test_cases", []),
            }
            for i in range(len(steps))
        ]

        h5_path = str(Path(__file__).parents[2] / "data" / "scicode_test_data.h5")
        from backend.sandbox.safe_executor import check_correctness_scicode
        try:
            result = check_correctness_scicode(problem_id, dependencies, steps_payload, h5_path)
        except Exception as e:
            # Mid-run Docker failure (daemon died after the pre-flight probe):
            # the sample was never graded — record it as skipped (excluded from
            # correctness/token averages), like CRUXEval/HumanEval do, instead
            # of scoring it as a wrong answer and burning the consecutive-
            # failure budget that auto-fails the run.
            logger.warning("SciCode grading failed for %s — skipping: %s", problem_id, e)
            return self._result(
                prompts[0] if prompts else "", last_gen or {},
                extracted_code="",
                correct=False,
                error_message=f"Skipped: Docker grading failed ({str(e)[:300]})",
                scoring_details={"category": sample.get("category"), "skipped": True,
                                 "skip_reason": "docker_unavailable"},
            )
        step_results = result.get("steps", [])

        gradeable = [s for s in step_results if s.get("passed") is not None]
        passed = [s for s in gradeable if s.get("passed")]
        skipped = [s for s in step_results if s.get("passed") is None]
        steps_passed = len(passed)
        steps_total = len(gradeable)
        correct = steps_total > 0 and steps_passed == steps_total

        if last_gen is None:
            gen = {}
        else:
            gen = dict(last_gen)
            gen["elapsed_time"] = total_elapsed
            gen["response_tokens"] = total_response
            gen["thinking_tokens"] = total_thinking
            gen["prompt_tokens"] = total_prompt_tokens
            gen["ttft"] = first_ttft
            total_completion = total_thinking + total_response
            gen["tps"] = (total_completion / total_elapsed) if total_elapsed > 0 else 0.0

        if not gradeable:
            error_message = "No test cases for this problem"
        elif correct:
            error_message = None
        else:
            error_message = f"{steps_total - steps_passed}/{steps_total} steps failed"

        return self._result(
            prompts[0] if prompts else "",
            gen,
            extracted_code="\n\n".join(code_so_far),
            correct=correct,
            error_message=error_message,
            scoring_details={
                "category": sample.get("category", "Scientific"),
                "problem_id": problem_id,
                "problem_name": sample.get("problem_name"),
                "steps_passed": steps_passed,
                "steps_total": steps_total,
                "steps_skipped": len(skipped),
                "per_step": [
                    {"step_id": s.get("step_id"),
                     "passed": s.get("passed"),
                     "error": (s.get("error") or "")[:300]}
                    for s in step_results
                ],
            },
        )
