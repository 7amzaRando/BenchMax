# BM-AUD-020b — In-process install jobs (progress, cancel, atomic replace)

**Severity:** High
**Source:** 2026-12-23 project-wide audit (finding H7), plan ticket BM-AUD-020
**Status:** Open

## Issue Description

Dataset installation is a blocking subprocess call with no progress, no cancellation, and
no in-process job state. It also has no guaranteed atomic replacement of an existing
dataset when a download fails midway.

## Scope

- In-memory job state in `backend/ops/state.py` (`_install_jobs`, one install at a time),
  matching the documented single-process architecture. No DB table.
- API: `POST /api/datasets/install/{name}` and `install-all` return `202 {job_id, status}`;
  `GET /api/datasets/install-status`; `POST /api/datasets/install/{job_id}/cancel`.
  Keep the existing readiness/scan endpoints.
- Atomic install: stage under `ROOT/data/.staging/<benchmark>-<job_id>/`, validate every
  expected output, then replace final files (`.bak` + `os.replace`, restore on failure) or
  rename a directory subtree. Cancel/failure removes staging and leaves the old dataset
  byte-identical. Sweep stale staging dirs at startup.
- Frontend Connection tab: per-row progress + Cancel, aggregate progress for install-all.
- Serialize installs and keep benchmark readiness "not ready" while a job is active.

## Acceptance Criteria

- Failed or cancelled installs never corrupt or partially replace an existing dataset.
- Progress and errors are visible through the API/UI.
- `install-all` stays sequential.

## Notes

Depends on BM-AUD-020a. Design spike: `BenchMax_Audit_Ticket_Plan_2026-12-23.md` (BM-AUD-020).
