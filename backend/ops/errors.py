"""Typed service-layer errors for BenchMax operations.

Why this module exists (architecture audit M6): ``backend/operations.py``
control-plane functions historically returned plain strings
(``"Run not found."``, ``"Cannot pause …"``), so the API layer could only
return HTTP 200 with error text. Service code now raises these typed errors;
``backend/api.py`` maps them to HTTP status codes (404/409/400) through
``handle_api_errors``/``_map_service_error``.

Migration status (2026-12-15): ``cancel_queued_resume``,
``move_queued_resume``, ``retry_failed_samples``, ``update_run_notes`` and
``pause_run`` / ``resume_run`` / ``halt_run`` all raise typed errors. The
string classifier that used to decode legacy prose at the API boundary is
gone; success paths still return their human-readable status strings.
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
    """Unexpected control-plane failure (maps to HTTP 500).

    Run-control helpers wrap unexpected exceptions in this class after
    logging them, so the API still answers with the generic 500 instead of
    leaking raw exception text.
    """


class ScheduleNotFoundError(BenchMaxError, ValueError):
    """Raised when a scheduled-run ID does not exist (maps to HTTP 404)."""

    def __init__(self, schedule_id) -> None:
        super().__init__(f"Schedule {schedule_id} not found.")
        self.schedule_id = schedule_id


class ScheduleStateError(BenchMaxError):
    """Raised when a schedule operation is invalid (maps to HTTP 409)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


class DatasetInstallError(BenchMaxError, ValueError):
    """Raised for an unknown/unavailable dataset install (maps to HTTP 400)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)


class InstallBusyError(RunStateError):
    """Raised when an install job is already active (maps to HTTP 409)."""


class InstallJobNotFoundError(BenchMaxError, ValueError):
    """Raised when an install job id does not exist (maps to HTTP 404)."""

    def __init__(self, job_id) -> None:
        super().__init__(f"Install job {job_id} not found.")
        self.job_id = job_id
