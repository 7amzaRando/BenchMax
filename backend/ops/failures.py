"""Single-source failure classification for failed Result rows.

Both the retry-by-failure-type filter (``ops.lifecycle``) and the
``failure_breakdown`` shown in run details (``ops.stats``) must agree on what
"a repetition failure" or a "Docker-skipped sample" is, so the mapping lives
here — importing this module from either side cannot create a cycle (it has no
BenchMax imports at all).

The bucket names are stable API values: they are what
``POST /api/run/{id}/retry-failed`` accepts in ``failure_types`` and what
``GET /api/runs/{id}`` returns in ``failure_breakdown``. Do not rename them.
"""

import json

from backend.config import AGGREGATE_TASK_IDS  # noqa: F401  (re-export: one literal set in config.py)

# Stable, ordered bucket list (also the documented set of valid `failure_types`).
FAILURE_TYPES = (
    "repetition",
    "skipped",
    "no_answer",
    "extraction",
    "execution",
    "wrong_answer",
    "other",
)

# Public category values written to ``results.error_category``. The observability
# surface predates the canonical taxonomy and has one extra bucket (``transport``)
# while the canonical classifier has one extra (``skipped``). This is the
# explicit, one-way mapping between them — surfaces must agree through it, not
# by re-implementing the matching rules a second time.
ERROR_CATEGORIES = frozenset({
    "repetition", "skipped", "no_answer", "extraction",
    "execution", "wrong_answer", "transport", "other",
})

# Canonical failure bucket -> stable public ``error_category`` value.
# ``skipped`` maps to ``execution`` for legacy compatibility: older runs and
# exports already use that value for Docker-unavailable samples, so changing it
# would silently break filters. The canonical classifier keeps its own
# ``skipped`` bucket for retry selection (see FAILURE_TYPES).
ERROR_CATEGORY_BY_FAILURE = {
    "repetition": "repetition",
    "skipped": "execution",
    "no_answer": "no_answer",
    "extraction": "extraction",
    "execution": "execution",
    "wrong_answer": "wrong_answer",
    "other": "other",
}

# Module-level invariant: every canonical bucket has exactly one stable public
# value, and every mapped value is a declared public category. Importing this
# module therefore fails loudly if a future taxonomy edit forgets a mapping.
assert set(ERROR_CATEGORY_BY_FAILURE) == set(FAILURE_TYPES)
assert set(ERROR_CATEGORY_BY_FAILURE.values()) <= ERROR_CATEGORIES


def error_category_for_failure(bucket: str) -> str:
    """Canonical failure bucket -> stable ``results.error_category`` value."""
    return ERROR_CATEGORY_BY_FAILURE.get(bucket, "other")

# Matching strings below are lowercased, substring matches on error_message.
_REPETITION_MARKERS = ("repetition detected",)
_DOCKER_MARKERS = (
    "docker daemon is not running",
    "docker image not available",
    "docker execution failed",
    "docker aider execution failed",
)
_NO_ANSWER_MARKERS = (
    "no answer",
    "empty response",
    "cut off mid-thinking",
)
_EXTRACTION_MARKERS = (
    "no valid code extracted",
    "no code extracted",
    "no valid python code extracted",
    "code preparation failed",
    "could not parse",
    "unparseable",
)
_EXECUTION_MARKERS = (
    "timed out",
    "timeout",
    "execution failed",
    "execution error",
    "sandbox",
    "unittest",
    "assertionerror",
    "compile failed",
    "syntax error",
    "exit 1",
    "traceback",
)


def _parse_details(scoring_details) -> dict:
    """Best-effort parse of the ``Result.scoring_details`` JSON column."""
    if isinstance(scoring_details, dict):
        return scoring_details
    try:
        parsed = json.loads(scoring_details or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def classify_failure(scoring_details, error_message) -> str:
    """Map one failed Result row to exactly one :data:`FAILURE_TYPES` bucket.

    Precedence is fixed (first match wins) because a single row can look like
    several classes at once — a repetition abort also has no answer text, and a
    skipped row often carries a Docker error string:

    1. ``repetition`` — ``scoring_details.repetition`` is truthy, or the error
       contains ``"repetition detected"`` (the anti-loop guard's message).
    2. ``skipped`` — ``scoring_details.skipped`` is truthy, or the error
       contains one of ``"docker daemon is not running"``,
       ``"docker image not available"``, ``"docker execution failed"``,
       ``"docker aider execution failed"``.
    3. ``no_answer`` — the error contains ``"no answer"`` (covers
       ``NO_ANSWER_ERROR``), ``"empty response"``, or ``"cut off mid-thinking"``.
    4. ``extraction`` — the error contains ``"no valid code extracted"``,
       ``"no code extracted"``, ``"no valid python code extracted"``,
       ``"code preparation failed"``, ``"could not parse"``, or
       ``"unparseable"``.
    5. ``execution`` — the error contains ``"timed out"``, ``"timeout"``,
       ``"execution failed"``, ``"execution error"``, ``"sandbox"``,
       ``"unittest"``, ``"assertionerror"``, ``"compile failed"``,
       ``"syntax error"``, ``"exit 1"``, or ``"traceback"``.
    6. ``wrong_answer`` — no error message at all: the model answered and the
       sample was graded ``correct=False``.
    7. ``other`` — anything left (legacy or unrecognised error strings).

    ``scoring_details`` may be the raw JSON string from the DB or an already
    parsed dict; malformed JSON is treated as ``{}``.
    """
    details = _parse_details(scoring_details)
    err = (error_message or "").strip()
    low = err.lower()

    if details.get("repetition") or any(m in low for m in _REPETITION_MARKERS):
        return "repetition"
    if details.get("skipped") or any(m in low for m in _DOCKER_MARKERS):
        return "skipped"
    if any(m in low for m in _NO_ANSWER_MARKERS):
        return "no_answer"
    if any(m in low for m in _EXTRACTION_MARKERS):
        return "extraction"
    if any(m in low for m in _EXECUTION_MARKERS):
        return "execution"
    if not err:
        return "wrong_answer"
    return "other"


def normalize_failure_types(failure_types, only_skipped: bool = False) -> list[str]:
    """Normalise/validate a requested failure-type selection.

    Returns a de-duplicated, order-preserving list of valid bucket names.
    ``only_skipped=True`` contributes ``"skipped"`` (the legacy flag is exactly
    the single-type selection). Unknown names raise ``ValueError`` — callers
    translate that into their typed 409 so no run is mutated on a typo.
    """
    requested: list[str] = []
    for raw in failure_types or []:
        name = str(raw).strip().lower()
        if name and name not in requested:
            requested.append(name)
    if only_skipped and "skipped" not in requested:
        requested.append("skipped")
    unknown = [name for name in requested if name not in FAILURE_TYPES]
    if unknown:
        raise ValueError(
            f"Unknown failure type(s): {', '.join(unknown)}. "
            f"Valid types: {', '.join(FAILURE_TYPES)}."
        )
    return requested
