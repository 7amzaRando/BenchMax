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
- **EvalPlus grading core** (`backend/benchmarks/evalplus_official/`) — from
  evalplus/evalplus (Apache-2.0; see that directory's `NOTICE.md` for file-level
  provenance). The HumanEval+ dataset is the official v0.1.10 release.
- **GAIA scorer** (`backend/benchmarks/gaia_scorer.py`) — a quasi-exact-match
  port of the official GAIA leaderboard scorer (GAIA authors, Apache-2.0).
- **BFCL AST checker** (`backend/sandbox/bfcl_checker.py`) — adapted from the
  function-call checker in `bfcl-eval` (Gorilla team, University of California
  Berkeley, Apache-2.0). Extraction is reduced to a standalone AST comparison
  with no external API client dependencies; see the module header for details.
- **OSWorld-G benchmark** (`backend/benchmarks/osworld_g.py`,
  `data/osworld_g_full.json`, `data/osworld_g_images/`) — from
  xlang-ai/OSWorld-G (XLANG Lab, The University of Hong Kong, Apache-2.0;
  dataset mirror MMInstruction/OSWorld-G). The public mirror ships the 510
  positive grounding samples; the official 564-sample set additionally has 54
  refusal samples.
- **IFBench verifiers** run under NLTK (Apache-2.0) for tokenization.

The full Apache-2.0 license text is preserved in `licenses/Apache-2.0.txt`.

## MIT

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
- **MAST SCT dataset and scorer** (`data/mast_sct_full.json`,
  `backend/benchmarks/mast_sct.py`) — ARISE Network / MAST
  (ARISENetwork/mast), MIT; the open 174-item subset of the 750-item
  Script Concordance Test benchmark (SCT-Bench corpus, McCoy et al., NEJM AI 2025).
- **Mermaid** (`docs/mermaid.min.js`) — Mermaid contributors (MIT), v13.0.0
  unmodified minified browser build, vendored only to render the diagrams in
  `docs/PROJECT_MAP.html`; not loaded by the BenchMax app itself.

## License unverified

- **Epoch AI Chess Puzzles** (`data/chess_puzzles_full.json`) — Epoch AI,
  epoch-research/chess-puzzles-mirror. The mirror ships no LICENSE file;
  redistribution terms are unverified, so `scripts/fetch_chess_puzzles.py`
  is the canonical source.

## Elsewhere in the stack

- The Python/npm dependencies are unmodified upstream packages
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
  CommonSenseQA, MMMU-Pro, LOCOMO, GAIA, IFEval
  (google-research), Safety/UncensorBench (Paul/XSTest authors, see above).

If you believe this file is incomplete or inaccurate, please open an issue.
