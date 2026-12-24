# BM-AUD-020c â€” Frozen packaging for dataset fetching

**Severity:** High
**Source:** 2026-12-23 project-wide audit (finding H7), plan ticket BM-AUD-020
**Status:** Fixed (2026-12-23)

## Issue Description

Even with an in-process fetcher registry, the packaged app must find its data
directories, its HuggingFace token, and the registry modules inside the onefile build.
`benchmax.spec` does not bundle any fetch code today.

## Scope

- Resolve install/read paths through `backend/paths.py` only (`dataset_install_dir()`,
  `dataset_load_dirs()`, `records_dir()` for the HF token); never `_MEIPASS` for writes and
  never `Path.cwd()`.
- Add the `backend.datasets_fetch.*` modules to `benchmax.spec` `hiddenimports` (they are
  reached only through the registry dict, so static analysis cannot see them).
- Add a startup/smoke invariant that every registered fetcher is importable in a frozen
  build; missing optional deps surface as a clear message, not a crash.
- Frozen-build clean-profile test: install at least one full dataset end-to-end.

## Acceptance Criteria

- A clean frozen install can install at least one full dataset end-to-end.
- Unsupported fetchers say why (missing optional dependency) instead of failing obscurely.
- Source and frozen layouts resolve to the same documented paths.

## Notes

Depends on BM-AUD-020a/020b. Design spike: `BenchMax_Audit_Ticket_Plan_2026-12-23.md`
(BM-AUD-020).

## SWE Comment (2026-12-23)

- **What was wrong:** even with in-process fetchers, the packaged app needed
  correct install/read paths, the HF token location, and the registry
  modules inside the onefile build; `benchmax.spec` bundled no fetch code.
- **What was changed:** all install/scan/readiness/HF-token resolution now
  goes through `backend/paths.py` (`dataset_install_dir()`,
  `dataset_search_dirs()` via `_candidate_paths()`, `records_dir()` for
  `.hf_token`) — no `_MEIPASS` writes, no `Path.cwd()` in the installer,
  no ROOT-relative candidates in `dataset_install.py`/`datasets.py`.
  `benchmax.spec` gained `hiddenimports` for `backend.datasets_fetch` and
  every fetcher module (registry-dict reachability). Startup (main.py
  lifespan) runs `check_fetchers()` and logs fetchers unavailable due to
  missing optional deps instead of crashing; `fetcher_availability()` gives
  the per-benchmark `{registered, available, missing, message}` report the
  installer surfaces as a clear 400 ("needs optional package(s) not present
  in this build: datasets …").
- **Verification:** `tests/test_datasets_fetch_registry.py` asserts every
  registry module appears in `benchmax.spec` hiddenimports, the registry
  imports cleanly with no optional deps loaded, and a fetcher with a missing
  requirement reports unavailable with a named message (the frozen-build
  shape for `datasets`-based fetchers). Source-layout resolution is covered
  by the existing scan/readiness tests.
- **Frozen clean-profile verification (2026-12-24):** built
  `BenchMax.exe` with PyInstaller from `benchmax.spec` (into a scratch
  dist dir, because the previously built `dist\BenchMax.exe` was locked by
  a running instance) and ran it with `LOCALAPPDATA` pointed at a fresh
  empty profile from an empty working directory. Startup smoke logged the
  `datasets`-based fetchers as unavailable; `POST /api/datasets/install/
  HumanEval` completed end-to-end (job `completed`, 164 rows written under
  the clean profile's `data/`, scan reports HumanEval installed);
  `POST /api/datasets/install/MMLU-Pro` correctly returned 400 naming the
  missing `datasets` package. The scratch build/profile were removed after
  the test; rebuild via `build.bat` (close any running BenchMax.exe first)
  for a distributable binary.
