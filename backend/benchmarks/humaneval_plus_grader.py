"""Official-protocol scoring layer for HumanEval+ (EvalPlus dataset v0.1.10).

This module never reuses the classic HumanEval ``test``/``check()`` suite. It
reproduces the official ``evalplus.evaluate`` pipeline:

1. expected outputs are recomputed from ``canonical_solution`` with the
   vendored ``trusted_exec`` (cached by dataset hash, as upstream does with its
   pickle cache);
2. the model completion is cleaned with the official tree-sitter sanitizer;
3. base and plus inputs are graded with the vendored ``untrusted_check``
   (per-input timeout, exact type/length/np.allclose comparison, special
   HumanEval/32 oracle, 4 GB reliability guard);
4. a sample passes only when BOTH base and plus suites pass — the official
   HumanEval+ pass@1 criterion (``evaluate.py`` counts ``base == plus == pass``).

Production grading runs inside the Docker sandbox (see
``safe_executor.check_correctness_humaneval_plus``); ``grade_locally`` uses the
same vendored scorer directly and exists for tests / offline verification.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.benchmarks.evalplus_official import DATASET_VERSION, UPSTREAM_COMMIT
from backend.benchmarks.evalplus_official.eval import (
    DEFAULT_GT_TIME_LIMIT_FACTOR,
    DEFAULT_MIN_TIME_LIMIT,
    FAIL,
    PASS,
    untrusted_check,
)
from backend.benchmarks.evalplus_official.gen.util import trusted_exec
from backend.benchmarks.evalplus_official.sanitize import sanitize
from backend.paths import dataset_load_dirs
from backend.sandbox.safe_executor import check_correctness_humaneval_plus

_DATASET_FILES = {False: "humaneval_plus_full.json", True: "humaneval_plus_mini.json"}

# Pin the exact upstream dataset: the HF snapshot had 125,033 inputs and
# patched tasks 1/28/32, which are NOT comparable to official v0.1.10.
EXPECTED_TASKS = 164
EXPECTED_MINI_TASKS = 5
EXPECTED_TOTAL_INPUTS = 124_253
# SHA-256 over the canonical JSON of the official v0.1.10 rows. compute_expected
# exec()s canonical_solution in-process, so the dataset must be proven official
# before any exec (a swapped file in data/ would otherwise be code execution).
OFFICIAL_ROWS_SHA256 = {
    False: "edd9bfd59385b63ba39f42debc31465a1a2ecddf8c95ea5ad1f2e8cf64f2a631",
    True: "876cbf16311b7571eb3187f9cc4f18a8a5d2954c05f150cd3d055f7969789670",
}
VERIFIER_ID = f"evalplus-master-{UPSTREAM_COMMIT}/dataset-{DATASET_VERSION}"

_dataset_cache: Dict[Any, List[Dict[str, Any]]] = {}
_hash_cache: Dict[Any, str] = {}
_expected_cache: Dict[Any, Dict[str, Any]] = {}


def _file_key(path: Path) -> Any:
    st = path.stat()
    return (str(path), st.st_mtime_ns, st.st_size)


def dataset_path(quick_test: bool = False) -> Path:
    """Resolve the official dataset across bundled and persistent folders.

    In a PyInstaller build only the mini dataset is bundled (in _MEIPASS); the
    full dataset lives in the persistent install folder, so a single hardcoded
    data root would make full runs fail in the .exe.
    """
    name = _DATASET_FILES[quick_test]
    for data_dir in dataset_load_dirs():
        candidate = data_dir / name
        if candidate.exists():
            return candidate
    # Nothing installed: return the source-checkout location so the caller's
    # FileNotFoundError names a real, actionable path.
    return Path(__file__).parents[2] / "data" / name


def dataset_hash(quick_test: bool = False) -> str:
    """MD5 of the dataset file (cache key for recomputed expected outputs)."""
    path = dataset_path(quick_test)
    key = _file_key(path)
    if key not in _hash_cache:
        _hash_cache[key] = hashlib.md5(path.read_bytes()).hexdigest()
    return _hash_cache[key]


def load_problems(quick_test: bool = False) -> List[Dict[str, Any]]:
    """Load the official v0.1.10 rows, validating shape and input totals."""
    path = dataset_path(quick_test)
    key = _file_key(path)
    if key in _dataset_cache:
        return _dataset_cache[key]

    problems = json.loads(path.read_text(encoding="utf-8"))
    expected_n = EXPECTED_MINI_TASKS if quick_test else EXPECTED_TASKS
    if len(problems) != expected_n:
        raise ValueError(f"{path.name}: expected {expected_n} tasks, got {len(problems)}")
    required = {
        "task_id", "prompt", "canonical_solution", "entry_point",
        "base_input", "plus_input", "atol",
    }
    for problem in problems:
        missing = required - set(problem)
        if missing:
            raise ValueError(f"{problem.get('task_id')}: missing official fields {sorted(missing)}")
        if not isinstance(problem["base_input"], list) or not isinstance(problem["plus_input"], list):
            raise ValueError(f"{problem['task_id']}: base_input/plus_input must be lists")
    if not quick_test:
        total = sum(len(p["base_input"]) + len(p["plus_input"]) for p in problems)
        if total != EXPECTED_TOTAL_INPUTS:
            raise ValueError(
                f"{path.name}: official v0.1.10 has {EXPECTED_TOTAL_INPUTS} inputs, got {total}"
            )
        t32 = next(p for p in problems if p["task_id"] == "HumanEval/32")
        if t32["atol"] != 1e-4 or len(t32["base_input"]) + len(t32["plus_input"]) != 888:
            raise ValueError("HumanEval/32 oracle inputs/atol do not match official v0.1.10")

    canonical = hashlib.sha256(json.dumps(
        problems, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")).hexdigest()
    if canonical != OFFICIAL_ROWS_SHA256[bool(quick_test)]:
        raise ValueError(
            f"{path.name}: dataset rows are not the official v0.1.10 rows "
            f"(content hash {canonical}); refusing to execute them"
        )

    _dataset_cache[key] = problems
    return problems


def _official_problem(problem: Dict[str, Any], quick_test: bool) -> Dict[str, Any]:
    """Return the hash-validated official row for ``problem["task_id"]``.

    ``compute_expected`` exec()s ``canonical_solution`` in the host process, so
    a caller-supplied dict must never reach ``trusted_exec``: resolving the row
    through ``load_problems`` makes the ``OFFICIAL_ROWS_SHA256`` gate
    structural instead of a check that can be bypassed by building the dict
    directly.
    """
    task_id = problem.get("task_id")
    for row in load_problems(quick_test):
        if row["task_id"] == task_id:
            return row
    raise ValueError(f"{task_id}: not an official v0.1.10 task — refusing to execute")


def compute_expected(problem: Dict[str, Any], quick_test: bool = False) -> Dict[str, Any]:
    """Official ``get_groundtruth`` for one task, cached by dataset hash."""
    official = _official_problem(problem, quick_test)
    key = (dataset_hash(quick_test), official["task_id"])
    if key in _expected_cache:
        return _expected_cache[key]

    code = official["prompt"] + official["canonical_solution"]
    entry_point = official["entry_point"]
    base, base_time = trusted_exec(code, official["base_input"], entry_point, record_time=True)
    plus, plus_time = trusted_exec(code, official["plus_input"], entry_point, record_time=True)
    oracle = {
        "base": base, "base_time": base_time,
        "plus": plus, "plus_time": plus_time,
    }
    _expected_cache[key] = oracle
    return oracle


def time_limits_for(expected: Dict[str, Any]) -> List[float]:
    """Official: max(4s, 4 x canonical_runtime) for every input."""
    return [
        max(DEFAULT_MIN_TIME_LIMIT, DEFAULT_GT_TIME_LIMIT_FACTOR * t)
        for t in expected["base_time"] + expected["plus_time"]
    ]


def suite_timeout_for(expected: Dict[str, Any], fast_check: bool = True) -> float:
    """Official: min(60s, sum(per-input limits)) + 1 (+1 when collecting details)."""
    timeout = min(60, sum(time_limits_for(expected))) + 1
    if not fast_check:
        timeout += 1
    return float(timeout)


def sanitize_completion(problem: Dict[str, Any], completion: str) -> str:
    """Official ``sanitize.py`` path: prompt + completion, entrypoint-aware."""
    return sanitize(problem["prompt"] + (completion or ""), entrypoint=problem["entry_point"])


def _summary(
    problem: Dict[str, Any],
    base: Tuple[str, List[bool]],
    plus: Tuple[str, List[bool]],
    code: str,
    expected: Dict[str, Any],
    fast_check: bool,
    backend: str,
    error: Optional[str] = None,
) -> Dict[str, Any]:
    base_status, base_details = base
    plus_status, plus_details = plus
    return {
        # An empty base suite would make untrusted_check pass vacuously.
        "correct": bool(problem.get("base_input")) and base_status == PASS and plus_status == PASS,
        "base_status": base_status,
        "plus_status": plus_status,
        "base_failed": sum(1 for ok in base_details if not ok),
        "plus_failed": sum(1 for ok in plus_details if not ok),
        "base_inputs": len(problem["base_input"]),
        "plus_inputs": len(problem["plus_input"]),
        "atol": problem["atol"],
        "dataset_version": DATASET_VERSION,
        "dataset_hash": dataset_hash(_is_mini(problem)),
        "verifier": VERIFIER_ID,
        "min_time_limit": DEFAULT_MIN_TIME_LIMIT,
        "gt_time_limit_factor": DEFAULT_GT_TIME_LIMIT_FACTOR,
        "suite_timeout": suite_timeout_for(expected, fast_check),
        "fast_check": fast_check,
        "backend": backend,
        "sanitized_code": code,
        "error": error,
    }


def _is_mini(problem: Dict[str, Any]) -> bool:
    """Mini tasks use the same IDs as full; hash choice follows the caller."""
    return bool(problem.get("_mini", False))


def _empty_result(
    problem: Dict[str, Any], code: str, expected: Dict[str, Any],
    fast_check: bool, backend: str, reason: str,
) -> Dict[str, Any]:
    return _summary(
        problem,
        (FAIL, []), (FAIL, []), code, expected, fast_check, backend,
        error=reason,
    )


def grade_locally(
    problem: Dict[str, Any],
    completion: str,
    fast_check: bool = True,
    quick_test: bool = False,
) -> Dict[str, Any]:
    """Run the vendored official scorer on the host (tests/offline verification)."""
    problem = dict(problem)
    problem["_mini"] = quick_test
    expected = compute_expected(problem, quick_test)
    code = sanitize_completion(problem, completion)
    if not code.strip():
        return _empty_result(problem, code, expected, fast_check, "vendored-local",
                             "empty or unsanitizable completion")
    base = untrusted_check(
        "humaneval", code, problem["base_input"], problem["entry_point"],
        expected=expected["base"], atol=problem["atol"],
        ref_time=expected["base_time"], fast_check=fast_check,
        min_time_limit=DEFAULT_MIN_TIME_LIMIT,
        gt_time_limit_factor=DEFAULT_GT_TIME_LIMIT_FACTOR,
    )
    plus = untrusted_check(
        "humaneval", code, problem["plus_input"], problem["entry_point"],
        expected=expected["plus"], atol=problem["atol"],
        ref_time=expected["plus_time"], fast_check=fast_check,
        min_time_limit=DEFAULT_MIN_TIME_LIMIT,
        gt_time_limit_factor=DEFAULT_GT_TIME_LIMIT_FACTOR,
    )
    return _summary(problem, base, plus, code, expected, fast_check, "vendored-local")


def grade_in_docker(
    problem: Dict[str, Any],
    completion: str,
    fast_check: bool = True,
    quick_test: bool = False,
) -> Dict[str, Any]:
    """Run the vendored official scorer inside benchmax-sandbox (production)."""
    problem = dict(problem)
    problem["_mini"] = quick_test
    expected = compute_expected(problem, quick_test)
    code = sanitize_completion(problem, completion)
    if not code.strip():
        return _empty_result(problem, code, expected, fast_check, "vendored-docker",
                             "empty or unsanitizable completion")

    result = check_correctness_humaneval_plus(
        problem=problem,
        code=code,
        expected=expected,
        atol=problem["atol"],
        fast_check=fast_check,
        suite_timeout=suite_timeout_for(expected, fast_check),
        min_time_limit=DEFAULT_MIN_TIME_LIMIT,
        gt_time_limit_factor=DEFAULT_GT_TIME_LIMIT_FACTOR,
    )
    error = result.get("error")
    base = result.get("base") or (FAIL, [])
    plus = result.get("plus") or (FAIL, [])
    return _summary(problem, base, plus, code, expected, fast_check, "vendored-docker", error)


def grade(
    problem: Dict[str, Any],
    completion: str,
    use_docker: bool = True,
    fast_check: bool = True,
    quick_test: bool = False,
) -> Dict[str, Any]:
    """Grade one HumanEval+ sample with the official protocol."""
    if use_docker:
        return grade_in_docker(problem, completion, fast_check, quick_test)
    return grade_locally(problem, completion, fast_check, quick_test)
