"""Typed service-layer errors for BenchMax operations.

Why this module exists (architecture audit M6): ``backend/operations.py``
control-plane functions historically returned plain strings
(``"Run not found."``, ``"Cannot pause …"``), so the API layer could only
return HTTP 200 with error text. New code raises these typed errors;
``backend/api.py`` maps them to HTTP status codes (404/409/400), while the
legacy string-returning functions are kept for back-compat and translated
by message content at the API boundary.
"""


class BenchMaxError(Exception):
    """Base class for all BenchMax service errors."""


class RunNotFoundError(BenchMaxError, ValueError):
    """Raised when a run ID does not exist.

    Also a ValueError for back-compat: service code historically raised
    ``ValueError("Run … not found")`` and callers/tests pin that contract.
    """

    def __init__(self, run_id) -> None:
        super().__init__(f"Run {run_id} not found.")
        self.run_id = run_id


class RunStateError(BenchMaxError):
    """Raised when an operation is invalid for the run's current status."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


class NoValidIdsError(BenchMaxError):
    """Raised when a bulk-ID parameter contains no usable run IDs."""

    def __init__(self, message: str = "No valid run IDs provided.") -> None:
        super().__init__(message)


class NothingToExportError(BenchMaxError):
    """Raised when an export has no rows to write (maps to HTTP 404)."""

    def __init__(self, message: str = "Nothing to export.") -> None:
        super().__init__(message)


class RunControlError(BenchMaxError):
    """Unexpected control-plane outcome (maps to HTTP 500 via the API decorator)."""


class ScheduleNotFoundError(BenchMaxError, ValueError):
    """Raised when a scheduled-run ID does not exist (maps to HTTP 404)."""

    def __init__(self, schedule_id) -> None:
        super().__init__(f"Schedule {schedule_id} not found.")
        self.schedule_id = schedule_id


class ScheduleStateError(BenchMaxError):
    """Raised when a schedule operation is invalid (maps to HTTP 409)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


def normalize_run_control_result(result, run_id=None) -> str:
    """Normalize a run-control outcome to a success string, or raise a typed error.

    Run-control helpers historically returned prose strings ("Run not found.",
    "Cannot pause — status is …", "Run 12 paused."). They are being migrated to
    raise the typed errors above. This helper accepts BOTH shapes so the API
    boundary can map either form to 404/409/500 without decoding prose itself:

    * a typed exception (raised or returned) is re-raised as-is;
    * a legacy status string is converted to ``RunNotFoundError`` /
      ``RunStateError`` / ``RunControlError``;
    * a successful legacy status string is returned unchanged.

    When lifecycle.py finishes its migration, callers only need to pass the
    exception through — the same API mapping continues to work.
    """
    if isinstance(result, BenchMaxError):
        raise result
    if isinstance(result, Exception):
        raise result
    if not isinstance(result, str):
        raise RunControlError(
            f"Unexpected run-control result for run {run_id}: {result!r}"
        )
    text = result.strip()
    if text == "Run not found.":
        raise RunNotFoundError(run_id)
    if text.startswith("Cannot ") or "could not resume" in text.lower():
        raise RunStateError(text)
    if text.startswith("Run "):
        return result
    # Unknown prose means the service hit an unexpected failure — never a 200.
    raise RunControlError(text or f"Empty run-control result for run {run_id}")
