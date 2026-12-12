# Anti-Loop Detection Research — Loop Lab Findings

> **Generated:** 2026-11-30
> **Status:** Complete — labeling, datasets, sweeps, mutation analysis, and one production change done.
> **Related:** `looplab/README.md`, `looplab/NOTES.md`, `looplab/data/reports/`, `looplab/data/reports_merged/`, `looplab/data/reports_ext/`
>
> **Note:** the Loop Lab is a local-only research workspace (git-excluded), so the `looplab/...` paths and corpus counts below are not present in a public checkout. This document records the findings; it is not required to run BenchMax.

---

## 1. Objective

Build labeled datasets (clean / loop / mixed + review pool) of LLM generation traces and use detector sweeps to find anti-loop configuration settings that achieve:
- Fewest false positives (FP)
- Highest detection rate (recall)
- Fastest detection (least tokens/time wasted)

## 2. Corpus

| Item | Count |
|---|---:|
| Detection-off traces (main corpus) | 3,037 |
| Old-detector-aborted suspects | 297 (296 judged + 1 excluded model) |
| Excluded models | qwen3.5-0.8b, qwen_qwen3.5-0.8b, lfm2.5-vl-450m |
| Merged corpus (main + suspects) | 3,333 |

**Judging:** 296 suspects judged by `opencode/beam-free` on **full, untruncated** trace files (15 batches of ~20). Calibration: 3 independent judges (low/medium/high variants) on 20 traces, 19/20 agreement with human reference. Final verdicts: **121 loop / 137 uncertain / 38 clean**.

## 3. Datasets (rebuilt)

| File | Count | Notes |
|---|---:|---|
| `clean.jsonl` | 2,733 | Complete non-looping answers (detection-off) |
| `loop.jsonl` | 133 | 12 auto-labeled + 121 promoted from suspects via human label |
| `mixed.jsonl` | 2,866 | clean + loop |
| `loop_candidates.jsonl` | 175 | Remaining unreviewed suspects (uncertain/clean) |

## 4. Production Detector (before)

`backend/lm_studio/client.py::_check_repetition()` — 5 strategies:
- **A** (tail-in-body): 200-char tail appears in body. Reasoning needs 3 occurrences, content needs 1.
- **B** (adjacent similarity): ≥95% similar adjacent 200-char blocks. Reasoning only (disabled by default).
- **C** (fragment count): 150-char tail fragment appears 3+ times.
- **D** (shingle frequency): 8-word shingle appears 5+ times. Disabled in reasoning.
- **P** (period repeat): ≥3 consecutive near-identical 300–800 char blocks.

Confirmation: consecutive hits must reach 3 (reasoning) / 4 (content).

## 5. Sweep Results

### Original sweep (12 configs, 3,037 traces)
- Chosen: `confirm2` (tie-break; holdout had 0 loop positives — meaningless)

### Merged sweep (12 configs, 3,333 traces)
- Chosen: `reasoning_D_on` (tune F1 0.909, 0 FP on tune, holdout recall 0.25)

### Extended sweep (29 configs, 3,333 traces)

| Config | Holdout Recall | FP (per 1000) | Score-flip FPs | F1 |
|---|---:|---:|---:|---:|
| `loose_all` | 1.00 | 63.1 | 301 | 0.519 |
| `amin1_D` | 1.00 | 44.4 | 60 | 0.606 |
| `amin1` | 0.90 | 32.4 | 31 | 0.632 |
| `D_on_dmin3` | 0.90 | 59.7 | — | 0.493 |
| `confirm2` | 0.10 | 13.7 | 0 | 0.133 |
| `AC`/`A_only` | 0.10 | 6.8 | 0 | 0.154 |
| `D_on` (original) | 0.25 | 25.6 | 35 (full corpus) | 0.250 |

## 6. Key Findings

### 6.1 Strategy D in reasoning causes score-flip FPs
Enabling D in reasoning raises recall to 0.25–1.00 but introduces **35–60 score-flip FPs** (correct answers aborted). The retrospective (2026-11-24) was correct: D fires on enumeration traces. **Not shippable.**

### 6.2 A, C, P are clean; D is noisy
- **C and P: 0 hits in all 2,781 cleans** — perfectly clean, can be used aggressively.
- **A: 0 hits in 90% of cleans** — very clean; outliers are code/enumeration.
- **D: fires in 10% of cleans** — the FP source.

### 6.3 Legitimate repetition is indistinguishable from loops
False positives are all legitimate repetition: songs (cumulative), code (scaffolding), enumeration (case analysis). No pattern signal (zlib, n-gram, char-run, distinct-line-ratio) cleanly separates them. The clean traces that fire have zlib 0.12–0.42 (overlapping with loops at 0.17–0.32).

### 6.4 0% FP with high recall is not achievable
| Target | Best achievable | Config |
|---|---|---|
| 0% FP (any) | recall 4% | `P_only` |
| 0% score-flip FP | recall 10% | `confirm2` |
| 75%+ recall | 3.2% FP, 31 score-flip FPs | `amin1` |
| 100% recall | 4.4% FP, 60 score-flip FPs | `amin1_D` |

## 7. Production Change Made

**`backend/lm_studio/client.py`**: lowered `_rep_required_reasoning` and `_rep_required_content` from 3/4 to **2/2** (confirm2 config).

Rationale: doubles detection recall (0.10 vs 0.05) at the same FP rate (13.65/1000) with zero score-flip FPs. Strategy D stays disabled in reasoning.

Updated 5 affected test assertions in `tests/test_client.py`. All 1393 tests pass.

## 8. Recommendations

1. **Ship confirm2** (done) — safest improvement, 2× recall, 0 score-flip FPs.
2. **Do NOT ship reasoning_D_on** — 35 score-flip FPs corrupt benchmark accuracy.
3. **For higher recall**, options:
   - Accept `amin1` (90% recall, 3.2% FP, 31 score-flip FPs) — requires accepting score-flip risk.
   - Add a **semantic guard** — classify repetition as "legitimate" (song/code/enumeration) vs "loop" using a classifier or LLM judge. The Loop Lab can't evaluate this yet.
   - **Post-hoc detection** — let the model finish, then classify the complete trace using global features. ~90%+ recall, low FP, but 0 tokens saved (no early abort).
4. **The 75%/0% target is not achievable** with online pattern matching on this dataset. It requires either accepting FP tradeoffs or a fundamentally different detection approach.

## 10. Mutation Analysis (extended)

### 10.1 Strategy-level recall/FP (all 133 loops, all 2,781 cleans)

| Strategy | Recall | FP (per 1000) | Notes |
|---|---:|---:|---|
| A (a_min=2, req=3) | 76.7% | 14.1 | Best single strategy; FPs are songs/code/enumeration |
| A (a_min=2, req=2) | 79.7% | 15.0 | Marginal gain, marginal FP increase |
| A+C (req=3) | 78.9% | 14.1 | C adds little (C fires on 0% of cleans) |
| A+C+P (req=3) | 78.9% | 14.4 | P adds nothing (P fires on 0% of cleans) |
| D (d_min=5, req=3) | 25.0% | 25.6 | High FP, 35 score-flip FPs |
| char_run (≥40) | 0.8% | 0.3 | Near-perfect precision, negligible recall |
| C alone | ~0% | 0.0 | Fires on 0% of cleans but also 0% of loops |
| P alone | ~0% | 0.0 | Same as C |

### 10.2 Combined rules tested

| Rule | Recall | FP (per 1000) |
|---|---:|---:|
| ACP mc≥2 | 94.7% | 51.3 |
| ACP mc≥2 AND zlib<0.35 | 90.2% | 46.9 |
| ACP mc≥3 | 91.7% | 44.1 |
| ACP mc≥5 | 83.5% | 33.4 |
| ACP mc≥2 AND distinct<0.85 | 48.1% | 32.2 |
| ACP mc≥2 OR maxrun≥20 | 94.7% | 87.8 |
| maxA_r≥3 OR maxA_c≥3 | 3.8% | 0.3 |

### 10.3 Key mutation insight

The 46-50 FPs of A/C/P are all **legitimate repetition**:
- **Songs** (db-32998, db-33041, db-33080, db-33086, db-33124): cumulative repetition by design
- **Code** (db-33074, db-33310, db-33351): repeated scaffolding/boilerplate
- **Enumeration** (db-33790): case analysis re-stating approach
- **Valid solutions** (db-35048, db-35767): legitimate repeated grids

These have zlib 0.12–0.42 (overlapping with loops at 0.17–0.32). No global feature cleanly separates them.

### 10.4 Content-phase vs reasoning-phase

| Phase | Loops with content | FPs with content |
|---|---:|---:|
| Reasoning only (content=0) | 32 | 2 |
| Content phase (content>0) | 101 | 44 |

If aborting were restricted to reasoning-phase only (content==0), FPs would drop to 2 but recall would lose 101/133 loops (76%). Not acceptable.

### 10.5 Conclusion of mutation analysis

No combination of existing online strategies achieves 0% FP with >10% recall. The fundamental barrier is that legitimate repetition (songs, code, enumeration) triggers the same pattern signals as loops. The information needed to distinguish them (semantic intent) is not available in per-check pattern features. Achieving 75%/0% requires either:
- A semantic/LLM-based classifier (post-hoc or inline)
- Accepting the FP tradeoff (amin1: 90% recall, 3.2% FP, 31 score-flip FPs)
- A different problem framing (e.g., only detect loops in non-creative, non-code benchmarks)

## 9. Artifacts

| Artifact | Path |
|---|---|
| Merged corpus | `looplab/data/corpus_merged.sqlite3` (3,333 traces) |
| Experiments (original) | `looplab/data/experiments.sqlite3` |
| Experiments (merged) | `looplab/data/experiments_merged.sqlite3` |
| Experiments (extended) | `looplab/data/experiments_ext.sqlite3` |
| Report (original) | `looplab/data/reports/` |
| Report (merged) | `looplab/data/reports_merged/` |
| Report (extended) | `looplab/data/reports_ext/` |
| Suspect recordings | `looplab/data/recordings_suspect/` (297) |
| Judge verdicts | `looplab/data/datasets/judge_full/all_verdicts.json` (296) |
| Judge batches | `looplab/data/datasets/judge_full/batches/` (15) |
| Judge traces | `looplab/data/datasets/judge_full/traces/` (296, untruncated) |
| Calibration | `looplab/data/datasets/judge_calibration.json`, `looplab/data/reports/judge_calibration.md` |
| Extended grid | `looplab/data/extended_grid.json` (29 configs) |
| Datasets | `looplab/data/datasets/{clean,loop,mixed,loop_candidates}.jsonl` |
| Journal | `JOURNAL.md` (root), `looplab/JOURNAL.md` |

---

## 11. Deferred-Abort Guard and the v5 Switch (2026-12-05)

### 11.1 Data expansion
The corpus holds **9 model families** (not the 6 the split policy assumed): `qwen3.6-35b-a3b-reap-48-v2` (1,127), `qwen3.5-14b-a3b-claude` (626), `ornith-1.5-9b` (332), `gemma-4-e4b-uncensored` (223), `gemma-4-12b-agentic-fable5` (167), `gemma-4-26b-a4b-it` (162), `gpt-oss-20b` (160), `groot-19b-a3b` (145), `google/gemma-4-12b-qat` (95). All are now assigned explicitly in `looplab/eval/splits.py`.

**Label accounting**: `auto_label` alone shows 12 loops, but `COALESCE(human_label, auto_label)` shows **322** (gemma-4-12b-agentic-fable5 alone: 113; qwen3.5-14b: 157). Always count the COALESCE.

### 11.2 Guard results (holdout, merged corpus, 3,691 traces)
| Config | Recall | FP/1000 | Score flips | Tokens saved |
|---|---:|---:|---:|---:|
| f24 + guard | **79.5%** | 2.04 | 0 | 51,754 |
| g05 + guard | 76.8% | 2.04 | 0 | 40,518 |
| g01 + guard | 46.3% | 2.04 | 0 | 44,708 |
| previous prod | 64.7% | 3.06 | 0 | 24,675 |

Tune: f24 41.2% / 0 FP vs prod 23.5% / 0 FP.

### 11.3 Refinement search (remove remaining FPs, keep recall)
| Rule | Train FPs removed | Holdout recall | Verdict |
|---|---|---|---|
| natural stream end | all | 0% | rejects everything |
| short sentence answer | 0/6 | 79.5% | no-op |
| prompt-echo reasoning | 0/6 | 79.5% | no-op |
| longer lookahead | 0/6 | 79.5% | no-op |
| novel answer tail | 1/6 | 66.3% | below 70% |
| tiny answer tail (≤60) | 6/6 | 58.9% | below 70% |
| non-repetitive post tail | 3/6 | 7.4% | destroys recall |
| ensemble with prod | 6/6 | 63.2% | only 0-FP-everywhere option |
| fragment recurrence | 2/6 | 13.2% | bad |
| reasoning-only recurrence | 2/6 | 66.3% | below 70% |

The remaining FPs are verification-boilerplate traces that finish normally — not mislabeled, and structurally identical to aborted loops. The boundary is semantic, not structural.

### 11.4 Production change (v5)
`backend/lm_studio/client.py`:
- f24 parameters: `_rep_min_buf` 400→200, `_rep_grace_content` 150→100, `_rep_a_reasoning_min` 2→1, `_rep_c_min` 3→2, `_rep_shingle_enabled`=False (D off), `_rep_p_enabled`=False (P off); confirmation stays 2/2.
- **Deferred abort**: on detection, consume up to 2,000 answer chars (6,000 total). Cancel the abort if the answer tail closes a fence (>80 chars ending ```` ``` ````) or a done marker appears in the reasoning tail with a punctuated answer; otherwise confirm. Detection is muted for the rest of that generation after a cancel. Stream end while pending confirms the abort.
- Tests: `tests/test_client.py::TestDeferredAbort` (4 new), updated D/P/grace/cadence/tool pins and `tests/test_anti_loop_fixtures.py` to the f24 contract.

