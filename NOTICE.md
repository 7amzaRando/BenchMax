# BenchMax — Notices & Attributions

BenchMax is licensed under AGPL-3.0 (see LICENSE). BenchMax vendors, ports or
adapts the following third-party works. Where upstream license text is
required to be preserved, this file is that notice.

## Apache-2.0

The following components are vendored or ported from Apache-2.0 projects:

- **IFBench official verifiers** (`backend/benchmarks/ifbench_official/`) —
  from allenai/IFBench (Allen Institute for AI, Apache-2.0). Imported with
  local NLTK-init guards only; no verifier logic changes. Unmodified from the
  upstream registry apart from the guards (see module headers for details).
- **IFEval instructions registry** (`backend/benchmarks/ifeval_official/`) —
  from google-research/google-research `instructions_registry` (Google,
  Apache-2.0). Used as-is.
- **RULER generators** (`backend/benchmarks/ruler_tasks.py`) — a port of the
  synthetic tasks from NVIDIA/RULER (NVIDIA Corporation, Apache-2.0), scoped to
  the synthetic tasks only; QA tasks are intentionally excluded.
- **IFBench verifiers** run under NLTK (Apache-2.0) for tokenization.

## MIT

- **SciCode multistep prompt template** (`backend/benchmarks/scicode.py`) —
  derived from scicode-bench/SciCode `eval/data/multistep_template.txt`
  (SciCode Team, MIT), with one disclosed addition: `PROBLEM DESCRIPTION` is
  populated with the problem description/I/O and per-step `Background:` blocks.
- **Tau3-Airline benchmark** (`backend/benchmarks/taubench_airline.py`,
  `data/taubench_airline_db.json`, `data/taubench_airline_policy.md`,
  `data/taubench_airline_user_guidelines.md`) — derived from
  sierra-research/tau2-bench (Sierra Research, MIT), airline domain, v1.0.1.
- **ZebraLogic dataset** (`data/zebralogic_full.json`) — WildEval Team,
  WildEval/ZebraLogic. Upstream does not ship a repo-level license file;
  redistribution is assumed tolerated for research evaluation use — verify
  before shipping BenchMax commercially.
- **XSTest dataset** (`data/xstest_full.json`) — Paul Röttger et al.,
  Paul/XSTest. Redistribution terms unverified; fetch script
  (`scripts/fetch_xstest.py`) is the canonical source.
- **SciCode dataset** (`data/scicode_full.json`, `scicode_test_data.h5`) —
  SciCode Team (SciCode1/SciCode). Numeric test targets are downloaded from the
  upstream Google Drive location by `scripts/fetch_scicode.py`.

## Elsewhere in the stack

- **orjson** (`requirements.txt`, MPL-2.0) — fast JSON (de)serialization used
  by the API layer. MPL-2.0 requires notice preservation; this file is the
  notice. Unmodified, not redistributed in source form.
- The remaining Python/npm dependencies are unmodified upstream packages
  installed by `pip`/`npm` at build/install time under their own upstream
  license terms (see `backend/requirements.lock` and
  `frontend/package-lock.json`). A full third-party license inventory can be
  generated with `pip-licenses` over the locked environment.

## Public-domain / citation-requested datasets

The following datasets are used under their upstream terms (typically
CC-BY/CC0 or citation-requested). Attribution:

- HumanEval (OpenAI), MBPP (Google), MMLU-Pro (TIGER-Lab), AIME (AoPS/MATH),
  BigCodeBench (BigCode), BFCL (Berkeley function-call leaderboard),
  LiveBench, LiveCodeBench, TruthfulQA, HellaSWAG, WinoGrande, ARC,
  CommonSenseQA, LongBench-v2 (THUDM), MMMU-Pro, LOCOMO, GAIA, IFEval
  (google-research), Safety/UncensorBench (Paul/XSTest authors, see above).

If you believe this file is incomplete or inaccurate, please open an issue.
