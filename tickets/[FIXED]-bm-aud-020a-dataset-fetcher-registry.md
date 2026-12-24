# BM-AUD-020a â€” In-process dataset fetcher registry

**Severity:** High
**Source:** 2026-12-23 project-wide audit (finding H7), plan ticket BM-AUD-020
**Status:** Fixed (2026-12-23)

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

## SWE Comment (2026-12-23)

- **What was wrong:** the frozen app had no bundled fetch scripts and ran
  `[sys.executable, script]` (a second server in the .exe), so full-dataset
  installation was broken end-to-end in the packaged app.
- **What was changed:** created `backend/datasets_fetch/` — a `Fetcher`
  dataclass (`name`, `fetch`, `requires`, `outputs`, `script`) and a
  `FETCHERS` registry keyed by benchmark name (all 31 fetchable benchmarks,
  NIAHS/RULER sharing the corpus fetcher). All 29 legacy `scripts/fetch_*.py`
  were ported faithfully (transforms, guards, hash pins, mini selection,
  prompts) into one module each; optional deps (`datasets`, `pyarrow`,
  `chess`, `uncensorbench`, PIL, numpy) are imported lazily inside `fetch`
  and declared in `requires` — modules import with no optional dep present.
  Every `scripts/fetch_*.py` is now a thin CLI wrapper that inserts the repo
  root on sys.path, preserves the `_hf_token` bootstrap, and calls the
  registered fetcher with target=ROOT, so source-checkout behavior is
  unchanged. (`scripts/fetch_gaia_attachments.py` is a standalone utility,
  not a DATASETS fetcher, and was left as-is.)
- **Verification:** `tests/test_datasets_fetch_registry.py` — every
  DATASETS entry with a fetch script has a fetcher, outputs cover the
  DATASETS files (except the bundled `niahs_full.json`, which its script
  never wrote), fetch signatures match the documented contract, registry
  import leaks no optional deps (subprocess check), scripts are thin
  wrappers. Real smoke: the HumanEval fetcher downloaded the live dataset
  into a temp target (164 rows). `test_fetch_mmmu_pro` retargeted to the
  fetcher module.
- **Residual:** fetchers needing `datasets`/`pyarrow` are reported
  unsupported in the frozen build by design (020c) — the package is not
  bundled into the .exe.
