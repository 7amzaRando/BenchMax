# BM-AUD-020c — Frozen packaging for dataset fetching

**Severity:** High
**Source:** 2026-12-23 project-wide audit (finding H7), plan ticket BM-AUD-020
**Status:** Open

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
