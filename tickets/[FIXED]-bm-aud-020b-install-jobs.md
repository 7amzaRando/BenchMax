# BM-AUD-020b â€” In-process install jobs (progress, cancel, atomic replace)

**Severity:** High
**Source:** 2026-12-23 project-wide audit (finding H7), plan ticket BM-AUD-020
**Status:** Fixed (2026-12-23)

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

## SWE Comment (2026-12-23)

- **What was wrong:** installation was a blocking subprocess call with no
  progress, no cancellation, no job state, and no atomic replacement (a
  mid-download failure could leave a partial/truncated dataset in place).
- **What was changed:** in-process install jobs (`backend/ops/state.py`:
  `_install_jobs` + per-job cancel events, one active at a time;
  `backend/ops/dataset_install.py`: job engine). API: `POST
  /api/datasets/install/{name}` and `install-all` return
  `202 {job_id, status}` (400 unknown/unavailable fetcher, 409 busy);
  `GET /api/datasets/install-status` returns the active job + recent jobs
  with progress and per-benchmark items; `POST
  /api/datasets/install/{job_id}/cancel` signals cancellation (404 unknown
  job). Atomic install: fetch into `data/.staging/<benchmark>-<job_id>/`,
  validate every declared output (existence + JSON check, size-aware),
  move existing finals aside under the staging `.backup`, `os.replace` the
  staged outputs in, restore originals on any failure; staging is always
  removed and stale staging dirs are swept at startup
  (`sweep_stale_staging`). A per-benchmark watchdog keeps the
  `BENCHMAX_DATASET_FETCH_TIMEOUT` bound. Readiness reports an
  install-in-progress benchmark as not ready. install-all stays sequential
  and skips installed datasets. Frontend Connection tab polls
  install-status (per-row Installing state + progress, aggregate banner,
  Cancel); CLI install commands poll to a terminal state. The old
  synchronous `install_dataset`/`install_all_missing` remain as
  compatibility wrappers over the same engine.
- **Verification:** `tests/test_dataset_install_jobs.py` (8 tests): job
  completes and replaces; fetch failure keeps the old dataset byte-identical
  and reports the error on the job; cancel discards staging and keeps the
  old dataset; second job rejected while one is active; install-all skips
  installed datasets and runs sequentially; readiness gate; unknown-job
  cancel; stale-staging sweep. `tests/test_dataset_install_atomic.py`
  retargeted to the staging engine (success/timeout/invalid/missing/failure
  all preserve the previous files). API contract tests updated to the 202
  job shape + status/cancel routes; frontend job-flow test added.
- **Residual:** cancellation is cooperative — a fetcher must poll its cancel
  event (all ported fetchers do, in row/chunk/download loops); a blocked
  native download can delay cancellation until its next poll point. The
  per-item watchdog sets the same event at the fetch timeout.
