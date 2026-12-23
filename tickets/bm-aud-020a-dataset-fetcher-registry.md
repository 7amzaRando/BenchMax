# BM-AUD-020a — In-process dataset fetcher registry

**Severity:** High
**Source:** 2026-12-23 project-wide audit (finding H7), plan ticket BM-AUD-020
**Status:** Open

## Issue Description

In a frozen `.exe` build, `backend/ops/dataset_install.py` looks for fetch scripts under
`ROOT/scripts` (not bundled) and runs them with `[sys.executable, script]` where
`sys.executable` is `BenchMax.exe` (which starts another server, not Python). Full-dataset
installation from the packaged app is broken end-to-end; only mini datasets ship.

## Scope

- Create `backend/datasets_fetch/` with a `Fetcher` protocol (`name`, `requires`,
  `outputs`, `fetch(target_dir, hf_token, progress, cancel)`) and a `FETCHERS` registry
  keyed by benchmark name (matching `config.DATASETS`).
- Migrate fetch scripts one at a time, smallest first (HumanEval, MAST-SCT, chess, TruthfulQA,
  long-context memory, NIAHS corpus, Tau3-Airline, BFCL, LiveBench, CRUXEval, Aider, HumanEval+,
  LiveCodeBench, MMMU-Pro, GAIA, then the `datasets`-based remainder).
- Each `scripts/fetch_*.py` becomes a thin CLI wrapper over its fetcher in the same commit,
  so source-checkout behavior never changes.
- Fetchers never import optional deps at module import time; `requires` declares them and the
  installer reports a clear per-context message when one is missing.

## Acceptance Criteria

- Every `DATASETS` entry with a fetch script has a registered fetcher (invariant test).
- Source-checkout installs keep working through both the script and the app.
- Fetch logic has one implementation shared by app, CLI and scripts.

## Notes

Design spike (2026-12-23) is recorded in `BenchMax_Audit_Ticket_Plan_2026-12-23.md`
(BM-AUD-020). Do not bundle `datasets` into the `.exe`; report it as unsupported instead.
