# Project Phoenix

> **Historical:** this plan was executed as v3.0.0 (released 2026-12-13). The counts below are the 2026-11-19 snapshot; see `PROJECT_MAP.md` for current numbers.

**Reviving BenchMax: landing two months of uncommitted work as one release.**

| | |
|---|---|
| Status | Plan — nothing committed yet |
| Drafted | 2026-11-19 |
| Base | `main` @ `3dd34db` — v2.0.3, 2026-09-19 |
| Target | `v3.0.0`, built on a `phoenix/v3.0.0` branch |
| Working tree | 251 paths · 163 modified · 6 deleted · 82 new · +18,115 / −7,689 lines |
| Health today | 1,251 backend tests, 212 frontend tests, 17/17 project invariants green |

_Counts audited on 2026-11-19. The new-file set now also contains `NOTICE.md` (un-ignored during
preflight) and this document._

---

## 1. The situation

The public repo has been dormant since **v2.0.3 (2026-09-19)**. Meanwhile the working tree has
accumulated the entire body of work since then:

| Area | Paths | What landed |
|---|---:|---|
| Backend benchmarks | 35 | 6 new evals, every existing module touched by the scoring sweep |
| Backend ops / infra | ~20 | per-run telemetry, unified run queue, in-place retry, custom registry, webhooks, auth hardening |
| Tests | 49 | 29 new files; suite now 1,233 |
| Data | 21 | 12 new datasets, 6 refreshed |
| Frontend | ~43 | full redesign, 7 themes, command palette, per-run charts |
| Marketing site | 17 | docs/stats/features refresh |
| Scripts | 25 | 6 new fetchers + setup fixes |
| Docs | 6 | API, benchmarks, configuration, troubleshooting, new project map |

**There is no intermediate git history.** Every slice below is a synthetic reconstruction of work
that already exists in the tree. That is fine — the tree is the source of truth — but it means:

- Slices are a *narrative for reviewers*, not a bisectable history. Some files legitimately span
  slices (`api.py`, `config.py`, `ops/bench.py`); stage hunks with `git add -p` rather than chasing
  perfect per-commit buildability.
- The enforced contract is: **every milestone tip is green, and the final tree is green.**
- Nothing is pushed until the backup tag exists off-machine.

---

## 2. Goals and non-goals

**Goals**

1. Get 100% of the working tree into `main` without losing or silently altering any work.
2. Keep the release shippable: CI green, `BenchMax.exe` built, site correct, docs truthful.
3. Make the history legible — 12 themed commits grouped into 5 milestones.
4. Leave the repo in a state where the next change is a normal PR, not another two-month pile.

**Non-goals**

- No new features, refactors, or "while I'm here" fixes. Ship what exists.
- No restoring LongBench-v2 (removed deliberately in this backlog).
- No history rewrite of published commits, no force-push to `main`.
- No publishing of session-internal docs (journal, context cards, audits) — see D2.

---

## 3. Release blockers found during planning

All five are handled before the tag: B1–B3 were resolved while planning, B4 in slice 11, B5 at
every gate. The first three would otherwise surface *after* a tag was pushed — the worst possible
time.

### B1 — A 119 MB dataset would reject the push  *(resolved)*

`data/long_context_memory_full.json` was regenerated from full LOCOMO contexts: 1,542 samples ×
62 KB average = **119.1 MB**. GitHub rejects any file over 100 MB.

| Option | Result | Cost |
|---|---|---|
| **A. Untrack + ignore, fetch on demand** (chosen 2026-11-19) | Repo stays ~20 MB; local copy untouched; fresh clones install from Connection → Datasets | One-click install for users; the dataset stops being bundled |
| B. Gzip + teach the loader to read `.gz` | 37.0 MB in history, data ships | Code change in `_load_json_cached` + fetch script + `DATASETS` + tests; 37 MB cloned forever |
| C. Downsample contexts to fit | ~20 MB tracked | Changes benchmark semantics — not acceptable |

Verified: compact JSON is still 119.0 MB (formatting is not the problem), gzip is 37.0 MB.
`data/long_context_memory_mini.json` stays tracked; `benchmax.spec` only bundles mini datasets, so
the `.exe` is unaffected either way.

**Applied 2026-11-19:** `git rm --cached` (the 119.1 MB file remains on disk) and an ignore rule
under the large-datasets block. `git status` shows the staged removal; `git check-ignore` matches.

### B2 — `NOTICE.md` is git-ignored but the release workflow uploads it  *(resolved)*

`.gitignore` line ~146 ignores `*.md`, with exceptions only for `README.md`, `docs/*.md`, and
`docs/releases/*.md`. `NOTICE.md` is untracked — and `.github/workflows/release.yml` attaches
`LICENSE`, `NOTICE.md`, `THIRD_PARTY_LICENSES.json` to the GitHub Release. On a tag push the job
would fail *after* the tag is public.

**Applied 2026-11-19:** `!NOTICE.md` added to `.gitignore`; `git add -n NOTICE.md` now prints
`add 'NOTICE.md'` instead of the ignored-path error. `NOTICE.md` is a legal attribution file, not an
internal doc — see the dataset-policy note below for why it is the only tracked root document.

### B3 — CI would fail on the first Phoenix run  *(resolved)*

`tests/test_project_invariants.py` read `PROJECT_STATE.md` and `CHANGELOG.md` from the repo root.
Both are intentionally untracked, so a clean checkout raises `FileNotFoundError` — CI was last
green at v2.0.3, before this test existed.

**Resolution (2026-11-19):** the root docs stay private (D2), and the invariant was split in two:

- `test_shipped_version_sources_agree` — always runs in CI, compares `backend/version.py`,
  `frontend/package.json`, and `APP_VERSION` in `frontend/src/lib/version.ts`. This is the check
  that actually protects a release.
- `test_project_state_and_changelog_agree_on_latest_version` — still runs locally, and calls
  `pytest.skip(...)` when the two private files are absent.

Verified both ways: **18 passed** with the docs present, **17 passed / 1 skipped** with them
renamed away — which is exactly what CI will see.

### B4 — `CHANGELOG.md` `[Unreleased]` is structurally messy

It currently contains two `### Changed` and two `### Fixed` headings, plus an off-scheme
`### Difficulty Overhaul` heading. `test_project_invariants` only pins that `## [Unreleased]` and
`## v<latest>` exist, so tests pass — but the release notes are the public artifact. Consolidate
while cutting the v3.0.0 section.

### B5 — The local server is stale

`http://localhost:8000` answers `/api/health` with `"version": "2.0.3"` from a process started
before this work. Any smoke test must restart the server (and the SPA must be rebuilt), or it will
"verify" the old code.

### Dataset policy: should every dataset be untracked?

Asked 2026-11-19. Short answer: **no** — the plumbing supports it, but two things break.

Tracked data today is 60 files / **173.5 MB** uncompressed. That sounds heavy, but JSON compresses
roughly 9×: the entire repository pack is **19.6 MB**. Git size is not the reason to untrack.

| Policy | Tracked data | Files | Effect on a fresh clone |
|---|---:|---:|---|
| Keep all, untrack the 119 MB outlier (**current**) | 54.4 MB | 59 | 4 benchmarks install on demand |
| Also untrack everything ≥ 5 MB | 20.2 MB | 56 | 8 benchmarks install on demand |
| Untrack **every** full dataset (keep minis) | 4.3 MB | 51 | 35 of 35 need an install |

**Why "all" does not work**

1. **Eight benchmarks have no fetch script** — BenchMax Personal, Lite, Code, Reason, Tectonic,
   ToolCall, Writing Speed Test, Coding Speed Test. Their datasets are authored in this repo, not
   downloaded. Untrack them and they are permanently uninstallable, and
   `test_datasets_config_covers_every_benchmark_and_files_exist` fails on a clean checkout
   (missing file **and** no fetch script).
2. **The installer becomes the only path to a first run** — 27 fetchable datasets, including the
   ~1.3 GB MMMU-Pro images, and ~587 MB LiveCodeBench.
3. **Reproducibility gets worse, not better** — tracked files are frozen snapshots; fetch scripts
   pull whatever upstream serves today (LOCOMO and LiveBench are living datasets).

**Where untracking *is* defensible:** licensing, not size. `NOTICE.md` already flags ZebraLogic
(no repo-level license upstream) and XSTest (redistribution terms unverified) as assumptions.
Both have fetch scripts, both are tiny (2.17 MB + 0.09 MB). Untrack those two and the repo stops
redistributing data whose terms are unclear — without hurting the default experience.

### Not a blocker (checked, no action)

- `NOTICE.md` and `docs/PROJECT_MAP.md` are valid UTF-8; earlier "mojibake" was the Windows console
  rendering em dashes in cp1252. Only `archive/*.md` and four old tickets are non-UTF-8 — historical,
  never shipped.
- `requirements.lock` is complete: all 19 runtime requirements present, 139 locked packages,
  2,903 hashes.
- The tag filter `v[0-9]+.[0-9]+.[0-9]+` is valid GitHub filter syntax (`+` = one-or-more), so
  `v3.0.0` triggers the release workflow.

---

## 4. Decisions needed before the first commit

| # | Decision | Recommendation |
|---|---|---|
| **D1** | Version number | **`v3.0.0`** — a benchmark was removed, the DB gained a table and FK enforcement, and run-queue semantics changed (no concurrent runs). All three are major by the project's own rule 22. |
| **D2** | Which root docs become public | **Resolved 2026-11-19 — none.** `CHANGELOG.md`, `PROJECT_STATE.md`, `CODE_OF_CONDUCT.md`, `JOURNAL.md`, `SESSION_CONTEXT.md`, `AUDIT-2026-11-19.md` and `BenchMax_AI_Briefing.md` stay local and git-ignored. `NOTICE.md` is the single exception: it is a release artifact, not an internal doc (see below). |
| **D3** | The 119 MB dataset | **Resolved 2026-11-19 — untracked, ignored, fetched on demand.** Applied; the local file stays on disk. |
| **D4** | Screenshots | **Recapture the four README shots** at M4. The current PNGs are from 2026-09-05, before the icon rail, themes, and command palette. |
| **D5** | Site category count | **Fix `site/src/lib/site-stats.ts` (12 → 10)** before merge. `deploy-site.yml` publishes automatically when `site/**` changes. |
| **D6** | Codename | **Resolved 2026-11-19 — the geology theme is retired.** `v3.0.0` is **Phoenix**; `CODE_OF_CONDUCT.md` rule 23 now allows any descriptive one-word name, with no mandated vocabulary. |

---

## 5. Preflight (about 30 minutes)

```powershell
# 0. Stop the running server (releases the SQLite file and stale port)
#    then confirm the port is free:  Get-NetTCPConnection -LocalPort 8000

# 1. B1 — applied 2026-11-19 (kept here as the verification, not the action)
git check-ignore -v data/long_context_memory_full.json     # .gitignore:118 ...
git status --short data/long_context_memory_full.json      # "D " staged removal
Test-Path data\long_context_memory_full.json               # True — the local copy stays

# 2. B2 + scratch — applied 2026-11-19
#    .gitignore:  !NOTICE.md   and  .tmp_*  (covers files, not just dirs)
git add -n NOTICE.md                                       # must print "add 'NOTICE.md'"

# 3. Branch and snapshot
git switch -c phoenix/v3.0.0
git add -A
git diff --cached --name-only | Select-String -Pattern "hf_token|lan_password|lb_settings|benchmax\.db"
git diff --cached --stat | Select-Object -Last 1      # expect ~240 files, not 169k lines

# 4. Commit, tag, and push the backup BEFORE slicing history
git commit -m "wip: phoenix snapshot (pre-slice)"
git tag -a backup/pre-phoenix-2026-11-19 -m "Full working tree before Phoenix slicing"
git ls-tree -r -l backup/pre-phoenix-2026-11-19 | Sort-Object { [int](($_ -split '\s+')[3]) } -Descending | Select-Object -First 3
git push origin backup/pre-phoenix-2026-11-19

# 5. Drop back to v2.0.3 with the tree intact, then build slices
git reset --mixed HEAD~1
git rm --cached data/long_context_memory_full.json   # the mixed reset re-tracked it; slice 1 owns the removal
git status --short | Measure-Object -Line           # back to 251
```

**Must never be staged** (all git-ignored — verify, don't assume):

`records/benchmax.db*` · `.lan_password` · `.hf_token` ·
`.lb_settings` · `records/custom_benchmarks/` · `prompts/` · `frontend/dist/` · `site/out/` ·
`.venv/`

Sanity check before the snapshot: `git diff --cached --name-only | Select-String -Pattern "hf_token|lan_password|lb_settings|benchmax\.db"` must return nothing.

---

## 6. The commit sequence

Twelve commits, five milestones. File counts are approximate; some files span slices.

### Milestone M1 — Foundations (server boots, DB and API invariants hold)

| # | Commit | Contents | ~Files |
|---|---|---|---:|
| 1 | `Chore: repo hygiene, dependency locks, and CI/release plumbing` | `.gitignore` fixes, scratch removal, `NOTICE.md`, `pyproject.toml`, `requirements*.txt`/`.lock`, `benchmax.spec`, `build.bat`, `ci.yml`, `release.yml` | 11 |
| 2 | `Add: per-run telemetry, unified run queue, in-place retries` | `database.py`, `ops/{state,lifecycle,bench}.py`, `operations.py`, `main.py`, `logging_setup.py`, `telemetry/*` + 7 test files | 16 |
| 3 | `Add: API surface, LAN auth, reads/exports/webhooks` | `api.py`, `auth.py`, `ops/{reads,stats,exports,datasets,webhooks}.py` + 8 test files | 12 |

**Gate M1** — `python -c "from backend.main import app"` · `pytest tests/test_run_lifecycle.py
tests/test_api.py tests/test_lan_auth.py tests/test_run_telemetry.py tests/test_retry_failed.py -q`
· `ruff check .`

### Milestone M2 — Correctness (the reason this release matters)

| # | Commit | Contents | ~Files |
|---|---|---|---:|
| 4 | `Fix: score the answer, never the reasoning block` | `lm_studio/client.py`, `benchmarks/{base,scoring,mcq,scorer_base}.py`, think/audit/metric tests | 13 |
| 5 | `Refactor: Docker-only sandbox executor, digest-pinned image` | `sandbox/{safe_executor,container_runner,docker_executor,bfcl_checker}.py`, `docker/Dockerfile` + 3 test files | 8 |
| 6 | `Fix: benchmark scoring sweep across all existing evals` | 20 existing benchmark modules, refreshed datasets, 7 test files | 26 |

**Gate M2** — `pytest tests/test_think_scoring.py tests/test_audit_invariants.py
tests/test_benchmarks.py tests/test_benchmark_smoke.py -q` · Docker-marked tests skip if the image
is absent.

### Milestone M3 — Six new benchmarks and the automation surface

| # | Commit | Contents | ~Files |
|---|---|---|---:|
| 7 | `Add: ZebraLogic, IFBench, CRUXEval, XSTest, RULER` | 6 benchmark modules + `ifbench_official/` + `gaia_scorer.py`, `config.py` registry hunks, `ops/bench.py`, 12 datasets, 6 fetchers, 6 test files | 35 |
| 8 | `Add: custom benchmark registry, CLI, and MCP server` | `ops/custom.py`, `benchmarks/custom.py`, `cli.py`, `mcp_server.py` + 3 test files | 8 |

**Gate M3** — `pytest tests/test_project_invariants.py -q` (**17/17** — registry, datasets, routes,
version) · `pytest tests/test_zebralogic.py tests/test_ifbench.py tests/test_cruxeval.py
tests/test_xstest.py tests/test_ruler.py -q` · `py cli.py --help`

### Milestone M4 — Frontend

| # | Commit | Contents | ~Files |
|---|---|---|---:|
| 9 | `Add: design system, seven themes, command palette` | `components/*` + `ui/*`, `lib/{themes,motion}.ts`, `index.css`, `tailwind.config.js`, `App.tsx`, `index.html`, `public/fonts/`, `package.json`/lock, `tsconfig.json` + 11 test files | 40 |
| 10 | `Add: redesigned pages, live run telemetry charts, version wiring` | `pages/*` (7), `lib/{api,context,hooks,version}.ts`, `RunTelemetryCharts`, `GettingStarted` + 14 test files | 28 |

**Gate M4** — `npm ci` · `npm test -- --run` (**151**) · `npx tsc --noEmit` · `npm run build` ·
browser check of all six tabs against a restarted server.

### Milestone M5 — Docs, release, site

| # | Commit | Contents | ~Files |
|---|---|---|---:|
| 11 | `Docs: README, project map, and v3.0.0 changelog` | `README.md`, `docs/*.md` (5 updated + `PROJECT_MAP.md`), `CHANGELOG.md` restructure, `PROJECT_STATE.md` header, `docs/releases/v3.0.0.md`, version bumps | 13 |
| 12 | `Docs: marketing site refresh` | `site/**` (17 files), 10-category fix | 17 |

**Gate M5** — `pytest tests/test_project_invariants.py -q` (version agreement) · `cd site && npm ci
&& npm run build`.

---

## 7. Gates in detail

| Gate | When | Proves |
|---|---|---|
| **G0** | Before any commit | Imports resolve, invariants pass, no secret/large file staged |
| **G1** | End of each milestone | The milestone's own surface works; `ruff` clean |
| **G2** | Release candidate (end of M5) | Full parity with CI: 1,251 tests, coverage ≥ 55, Docker-marked tests, `ruff`, `pip-audit`, `npm audit --audit-level=high`, 212 frontend tests, both builds |
| **G3** | Before opening the PR | **Fresh clone** of `phoenix/v3.0.0` into `%TEMP%\opencode\phoenix-clone`, install from `requirements.lock --require-hashes`, run the suite. This is the gate that catches B1 and B3 — anything that depends on local-only files fails here. |
| **G4** | After the tag | Release workflow green; download `BenchMax.exe`; launch it; `/api/health` reports `3.0.0`; one Quick Test run completes |

`G2` commands, matching CI:

```powershell
.venv\Scripts\python -m pytest tests/ -q --timeout=60 --cov=backend --cov-fail-under=55
.venv\Scripts\python -m pytest tests/ -q -m docker
.venv\Scripts\python -m ruff check .
.venv\Scripts\python -m pip_audit -r backend\requirements.lock
cd frontend; npm ci; npm audit --audit-level=high; npm run test; npx tsc --noEmit; npm run build
cd ..\site; npm ci; npm run build
```

---

## 8. PR and release

1. **PR `phoenix/v3.0.0` → `main`** titled *"Project Phoenix: v3.0.0"*. Body = the 12 commit
   subjects + a link to this plan + the gate results. Use a **merge commit** (not squash) so the
   slices stay visible and the merge stays revertible.
2. **Merge.** `deploy-site.yml` and `ci.yml` both fire on `main`.
3. **Tag:** `git tag -a v3.0.0 -m "v3.0.0 — Phoenix"` then `git push origin v3.0.0`.
   `release.yml` builds the `.exe` on a Windows runner and attaches `BenchMax.exe`, `LICENSE`,
   `NOTICE.md`, `licenses/Apache-2.0.txt`, `THIRD_PARTY_LICENSES.json`.
4. **Verify (G4)** and only then announce.

Version bumps live in four places and are pinned by tests:
`backend/version.py` · `frontend/src/lib/version.ts` (`APP_VERSION`) · `frontend/package.json` ·
`PROJECT_STATE.md` header.

---

## 9. Rollback

| Failure | Action |
|---|---|
| CI red on the PR | Fix on the branch; never force-push `main` |
| Bad merge on `main` | `git revert -m 1 <merge-sha>` on a new branch → PR. No history rewrite |
| Bad release | Delete the GitHub Release and the tag (`git push --delete origin v3.0.0`), fix, re-tag |
| Local disaster at any point | `git reset --hard backup/pre-phoenix-2026-11-19` |

The backup tag is pushed **before** any slicing, so a botched `reset` costs minutes, not two months.

---

## 10. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| First real CI run surfaces something never exercised locally (new workflows, new tests, Linux Docker job) | High | G3 fresh-clone run of the exact CI commands before the PR |
| The 119 MB blob is staged by accident | High | B1 resolved in preflight; `git ls-files -s` spot check; G3 clone fails loudly if it slips |
| `npm audit` / `pip-audit` block on a new advisory | Medium | Run both at G2; upgrade or document a scoped exception in the PR |
| `requirements.lock` drifts from `requirements.txt` | Medium | G3 installs with `--require-hashes` in a clean venv |
| Docker image changes break the Linux CI job (Node 22, Rust) | Medium | Keep the Dockerfile diff minimal; that job is the only proof |
| Stale `frontend/dist` served after edits | Medium | Rebuild in G2/G4; confirm the version string in the UI, not just in source |
| Site publishes wrong stats (12 vs 10 categories) | Medium | D5 fixed and site built before merge; deploy is automatic |
| Session-internal docs published | Low | D2 fixes the exact allowlist |
| Slices are not individually bisectable | Low | Accepted; milestone gates plus the final tree are the contract |

---

## 11. Effort

| Phase | Estimate |
|---|---|
| Preflight + backup + blockers | 45 min |
| M1 foundations | 2 h |
| M2 correctness | 3 h |
| M3 new benchmarks + automation | 3 h |
| M4 frontend (incl. build, screenshots) | 3 h |
| M5 docs, changelog, site | 1.5 h |
| G2/G3 gates + PR/release | 2 h |
| **Total** | **~1 working day, realistically two sessions** |

The dominant cost is not editing — it is waiting on `pytest` (1,251 tests) and two `npm ci` runs.

---

## 12. Definition of done

- [ ] `main` contains every path from the pre-Phoenix snapshot, except the deliberate removals
      (LongBench-v2 files) and the untracked large dataset.
- [ ] No benchmark is left uninstallable: every full dataset is either tracked or has a fetch script.
- [ ] No local-only doc (`JOURNAL.md`, `PROJECT_STATE.md`, `SESSION_CONTEXT.md`, audit/briefing) is
      in the commit; `NOTICE.md` is.
- [ ] `git status` on `main` is clean; `git status --ignored` shows only expected local artifacts.
- [ ] CI green on `main`, including the Linux Docker job.
- [ ] 1,251 backend tests, 212 frontend tests, `ruff` clean, both audits clean (counts refreshed on release).
- [ ] `v3.0.0` release exists with `BenchMax.exe` + `NOTICE.md` + `licenses/Apache-2.0.txt` + `THIRD_PARTY_LICENSES.json`.
- [ ] The `.exe` launches, serves on :8000, reports `3.0.0`, and completes one Quick Test.
- [ ] Site shows 36 benchmarks / 42,797 samples / 10 categories and the new docs.
- [ ] README matches the shipped tree (counts, Docker split, test counts, links).
- [ ] Journal + changelog record the session.

---

## 13. Out of scope / not verified here

- **Linux Docker job**: the `benchmax-sandbox` image build (Python 3.11 + Node 22 + Go + Rust +
  image changes cannot be validated on this Windows machine. Only GitHub Actions proves it.
- **`BenchMax.exe` build**: PyInstaller output is only produced by `release.yml` (or `build.bat`)
  after the slices land; not exercised during planning.
- **Historic encoding damage**: `archive/*.md` and four `tickets/` files are not valid UTF-8. They
  are historical, untracked by design, and not shipped. Left alone.
- **Restoring LongBench-v2**, the HuggingFace downloader (#27), or any new benchmark work.
- **Per-commit bisectability**: explicitly traded away (see §1).

---

## 14. Post-release closure (2026-12-17)

The plan was executed as v3.0.0; this audit ran after v3.1.0. The section 12 checklist is
the 2026-11-19 snapshot and is left as history - these are the results per item:

| Item | Result |
|---|---|
| Local-only docs excluded from git | Verified: `git ls-files` contains no `JOURNAL.md`, `PROJECT_STATE.md`, `SESSION_CONTEXT.md`, audit or briefing file; `NOTICE.md` is tracked. |
| Every full dataset tracked or fetchable | Verified by `test_datasets_config_covers_every_benchmark_and_files_exist`. |
| CI green on Linux Docker job | The `docker-tests` job exists on `ubuntu-latest`; a full Linux backend-suite job was added next to it (2026-12-17). |
| README matches the shipped tree | Fixed: counts, tables and the site count are generated from `BENCHMARK_REGISTRY` (`scripts/gen_docs.py`) and drift-checked by `tests/test_project_invariants.py`. |
| ZebraLogic / XSTest redistribution | Both full and mini datasets stay tracked by operator decision (2026-12-17). `NOTICE.md` keeps the unverified-terms warning; the fetch scripts remain canonical. |
| 1,251 backend / 212 frontend tests | Historical snapshot, superseded - counts are refreshed on every release. |
| `git status` clean, release artifacts, `.exe` smoke test | Release-time items for v3.0.0; the project is now at v3.1.0. |
