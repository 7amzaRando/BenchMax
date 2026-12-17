"""Canonical parsing/classification of Result JSON text columns.

Every consumer of ``scoring_details`` / ``sample_meta_json`` goes through this
module so the fallback policy is identical everywhere: malformed or non-object
JSON reads as an empty dict and never raises.

The skipped-sample predicates also live here, with the SQL expression sitting
next to the Python predicate it must agree with. Changing one without the other
is visible in a single diff instead of hiding in four re-implementations.
"""

import json

from sqlalchemy import func as sa_func, or_ as sa_or


# ── JSON parsing ────────────────────────────────────────────────────────────

def parse_json_dict(raw) -> dict:
    """Parse a JSON-object column value; malformed/non-object values -> {}.

    Accepts an already-parsed dict (ORM values are sometimes dicts), None,
    JSON text, or garbage. Never raises.
    """
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


# ── Skipped-sample semantics ───────────────────────────────────────────────

def is_skipped_details(details) -> bool:
    """True when parsed ``scoring_details`` marks the sample as skipped."""
    return bool(isinstance(details, dict) and details.get("skipped"))


def is_skipped_raw(raw) -> bool:
    """True when a raw ``scoring_details`` value marks the sample as skipped."""
    return is_skipped_details(parse_json_dict(raw))


def skipped_sql(column):
    """SQL twin of :func:`is_skipped_details` for a JSON-text column.

    ``scoring_details`` is JSON text without a guaranteed key order, so both
    the compact and the pretty separators are matched. NULL normalises to ""
    so the expression is never NULL (NULL would falsify the ``not`` wrappers).
    """
    sd = sa_func.coalesce(column, "")
    return sa_or(sd.like('%"skipped": true%'),
                 sd.like('%"skipped":true%'))


# Legacy skip markers (pre-v3 rows): a row with these values was an aborted
# sample, not a grade. Used only by the schema-v3 dedupe migration.
LEGACY_SKIP_ERROR_CATEGORIES = frozenset({"repetition", "timeout", "error"})
LEGACY_SKIP_FINISH_REASONS = frozenset({"repetition", "error"})
LEGACY_SKIP_ERROR_PREFIXES = ("Repetition detected", "Stream timed out")


def is_legacy_skipped_result(row) -> bool:
    """True when a legacy Result row represents a skipped, not graded, sample."""
    category = (getattr(row, "error_category", None) or "").strip().lower()
    finish = (getattr(row, "finish_reason", None) or "").strip().lower()
    message = (getattr(row, "error_message", None) or "").strip()
    return (category in LEGACY_SKIP_ERROR_CATEGORIES
            or finish in LEGACY_SKIP_FINISH_REASONS
            or message.startswith(LEGACY_SKIP_ERROR_PREFIXES))


def is_non_gradeable(row: dict, *, allow_docker_skipped: bool = False) -> bool:
    """True when a stored row was never graded (replay must not promote it).

    ``allow_docker_skipped`` is the explicit opt-in that re-grades Docker-
    unavailable skips: the model answer is stored, it was simply never graded.
    Repetition/halted rows stay excluded either way, and a skip without an
    explicit ``docker_unavailable`` reason is still never promoted.
    """
    details = parse_json_dict(row.get("scoring_details"))
    if details.get("repetition") or details.get("halted"):
        return True
    if details.get("skipped"):
        if not (allow_docker_skipped
                and details.get("skip_reason") == "docker_unavailable"):
            return True
    if row.get("finish_reason") == "repetition" or row.get("error_category") == "repetition":
        return True
    err = (row.get("error_message") or "").strip()
    if err.startswith("Skipped:"):
        return not (allow_docker_skipped and "docker" in err.lower())
    return err.startswith(("Repetition detected", "Halted"))
