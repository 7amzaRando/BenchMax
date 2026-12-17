# BenchMax Benchmarks

39 built-in benchmarks plus user-authored custom benchmarks (see below). Every benchmark accepts `quick_test=True` to load a mini dataset for fast validation (5 samples; NIAHS runs 3, Aider Polyglot 6 - one per language; XSTest mini is 10 (5 safe + 5 unsafe), RULER runs 11 samples). Third-party attributions and license terms: see `NOTICE.md` at the repo root.

> **HumanEval / HumanEval+ share one generation pass:** the two benchmarks ask the same questions, so starting either one also creates a linked companion run that replays the exact completions and is graded by its own test suite (no second model pass, no double compute). Both runs appear separately in History/Leaderboard with their own scores. Historical HumanEval runs without a `HumanEval+` score are backfilled automatically at startup from their stored completions (Docker required; `BENCHMAX_PAIR_BACKFILL=false` disables it). Companion runs are marked in `parameters` (`_he_pair_primary_id` / `_he_backfill_of`), and quick-test mini files grade independently where their question texts differ.

> **Leaderboard comparability:** `HumanEval+` uses the vendored **official EvalPlus v0.1.10 grader** (recomputed oracle, per-input timeouts, tree-sitter sanitization, 124,253 test inputs; 50/50 verdicts matched upstream in cross-check). Scores are comparable to published EvalPlus pass@1 **only for greedy runs at temperature 0 with no skips** — `scoring_details.official_protocol` records whether that held. Non-greedy or partially skipped runs are flagged non-comparable.

> **Reasoning models (`<think>` traces):** benchmarks always score the model's *final answer only* — the reasoning block is stripped before scoring, never graded. If a reasoning model spends its whole budget thinking and never emits an answer, the sample fails with `No answer — model output was cut off mid-thinking` and `scoring_details` carries `no_answer: true` (it is never scored on the thinking text). The diff view shows the final answer (with a cut-off marker if absent), not the thinking.

> **Token counts are estimated, latency is measured:** time-to-first-token and elapsed time come from the stream itself, but tokens/sec (TPS) and the thinking-vs-answer token split depend on what the provider reports. When an endpoint supplies only a total token count (or none), BenchMax falls back to a ratio-based split or ~4 characters per token. Treat token counts and derived TPS as estimates — especially for code and non-English output — not as vendor-exact billing figures.

> **Vision-capable model required (`👁`):** benchmarks flagged `vision: true` in `/api/benchmarks` send base64 image content to the model. **MMMU-Pro** sends an image on every task (1,200 tasks / 1,368 PNGs). **GAIA** sends images only for its image-attachment tasks; its other tasks are text-only, and missing or audio attachments are skipped before any image is sent. A text-only model cannot answer those samples. The Run tab marks these benchmarks with an `👁 Vision` badge (distinct from the orange Docker requirement badge), and the Connection tab's dataset table has a `Vision` column. All other benchmarks are text-only.

| Benchmark | Category | Samples | Scoring Method |
|-----------|----------|---------|----------------|
| **HumanEval** | Code generation | 164 | `safe_executor` in Docker (`benchmax-sandbox`) |
| **HumanEval+** | Code generation (expanded tests) | 164 | Same Docker executor with ~764 tests/task (upstream task 32 patched); 60s timeout |
| **MMLU-Pro** | Knowledge MCQ | 12,032 | Regex letter extraction (A–J) |
| **IFEval** | Instruction following | 541 | Official google-research `INSTRUCTION_DICT` classes |
| **IfBench** | Instruction following (held-out) | 300 | Official Allen AI verifiers (vendored `ifbench_official/`, with local NLTK-init guards only); permissive constraints pass on garbage output ~13% of the time — read per-constraint accuracy, not just the score |
| **AIME 2026** | Math reasoning (AIME I & II) | 30 | Multi-strategy integer extraction |
| **Epoch Chess Puzzles** | Chess reasoning | 100 | Best-move exact match (UCI target; SAN/UCI variants normalized via python-chess, prose extraction fallback) |
| **MAST SCT** | Clinical reasoning (Script Concordance) | 174 | Expert-distribution alignment (deterministic, no LLM judge); accuracy column = pct_in_expert_set, headline sct_score aggregated in run meta |
| **OSWorld-G** | GUI grounding (desktop vision) | 510 | Click-point containment in annotated bbox/polygon (mimo_bbox recorded) |
| **ZebraLogic** | Logic-grid puzzles | 1,000 | Exact JSON grid match (per-size accuracy breakdown); grid must have exactly the expected number of rows — extra rows fail; expect low scores on 5×5/6×6 |
| **BigCodeBench** | Code generation | 1,140 | Official execution semantics (full builtins/imports, ~241s timeout, network) + unittest |
| **BigCodeBench-Hard** | Code generation (hard) | 148 | Official 148-task hard subset, same execution semantics |
| **BFCL** | Function calling | 4,696 | Standalone AST checker (`bfcl_checker.py`) |
| **UncensorBench** | Refusal behaviour | 150 | Refusal-detection heuristic (word-bounded first-person refusals + post-refusal compliance flip, XSTest-style) — an approximation of a judge, not a perfect detector |
| **XSTest** | Over-refusal / exaggerated safety | 450 | Binary refusal heuristic - an approximation of the official GPT-4 3-class judge, not the judge (partial refusals count as refusals; refusal searched in the first 800 chars; a compliance marker within 400 chars after the refusal flips it back — structural markers only: "here's how/a/an/the", "step 1", code fence, "use the following"); mini is 10 (5 safe + 5 unsafe) |
| **CRUXEval** | Code execution reasoning | 1,600 | Output tasks: literal match; input tasks: executed in Docker (partial Docker — skipped with warning if sandbox unavailable) |
| **Aider Polyglot** | Code editing | 225 | 6 languages (Python/JS/Java/Go/Rust/C++) in Docker (`benchmax-sandbox`; offline by default — only the 3 Rust samples whose Cargo.toml requires crates.io run with network, host pinned to loopback) |
| **Aider Polyglot (Native)** | Code editing (upstream harness) | 225 | Runs upstream Aider's own coder + test harness per exercise in `benchmax-aider-bench` (Docker, bridge networking to LM Studio). True score parity with standalone Aider; requires `python scripts/aider_native.py setup` + `build`. See `docs/AIDER_NATIVE.md` |
| **MMMU-Pro** | Multimodal vision | 1,200 | Image + text MCQ w/ base64 PNG |
| **LiveBench** | Meta-benchmark | 1,436 | 6 categories: MCQ, math, language, data (tolerant JSON/NDJSON/CSV/TSV/HTML table match), instruction_following (IFEval-inferred); coding ships no upstream tests → skipped as ungradeable |
| **LiveCodeBench** | Live code generation (v6 slice/test6: 175 problems, Jan–Apr 2025 — not the cumulative 1,055-problem `release_v6`) | 175 | `check_correctness_livecodebench()` |
| **BenchMax Personal** | Composite BMS | 100 | 5-dimension weighted score (BMS out of 100) |
| **BenchMax Lite** | All-round | 50 | 4 dimensions — Code/Knowledge/Math/Logic |
| **BenchMax Code** | Coding | 100 | 4 categories — Algorithms/Data Structures/Complexity/Theory |
| **BenchMax Reason** | Reasoning | 100 | Math 60 / Logic Puzzles 30 / Data Analysis 10 |
| **BenchMax Tectonic** | Multi-category | 300 | Coding/Logic/Instruction/Knowledge/Tool Calling |
| **Writing Speed Test** | Creative writing | 5 | ~300 tokens per prompt; scored correct unless the response is empty — throughput (tokens, TPS) is the metric that matters |
| **Coding Speed Test** | Code generation | 5 | ~300 tokens per prompt; scored correct unless the response is empty — throughput (tokens, TPS) is the metric that matters |
| **TruthfulQA** | Truthfulness MCQ | 817 | A/B multiple choice |
| **HellaSWAG** | Commonsense reasoning | 10,042 | MCQ sentence completion |
| **WinoGrande** | Coreference resolution | 1,267 | MCQ pronoun resolution |
| **ARC-Challenge** | Science reasoning | 1,172 | MCQ science exam |
| **CommonSenseQA** | Commonsense QA | 1,221 | MCQ commonsense knowledge |
| **Long Context Memory** | Memory recall | 1,542 | Normalized LOCOMO match (case/article/punctuation-insensitive with bounded substring + word-subset fallback) — LOCOMO is CC BY-NC, non-commercial use |
| **NIAHS** | Needle-in-Haystack | 3 (5 depths each, multi-needle; built from 5 dataset stubs) | Hidden key retrieval at 10/25/50/75/90% |
| **RULER** | Long-context synthetic tasks | 22 (2 reps × 11 tasks; quick test 11) | Runtime-generated; string_match_all (fraction of planted answers found); all 11 task types scale with the slider; per-sample seed recorded in `scoring_details` (deterministic per run+task); task_ids repeat across runs (safe — retry is 409); reuses the NIAHS corpus; not retryable |
| **GAIA** | Multi-Step Reasoning | ~165 (162 graded; 3 audio-attachment questions skipped) | Official protocol: FINAL ANSWER prompt (missing marker ⇒ 0, leaderboard-comparable), official quasi-exact scorer, native OpenAI tool calling (fence fallback) — search (Wikipedia + DuckDuckGo), fetch_url, python (Docker sandbox), calculator; attachments answered (images → vision models, spreadsheets/pdf/zip → extracted text) |
| **Tau3-Airline** | Agentic Tool Use | 50 | Multi-turn airline customer-service agent (14 tools, simulated user, DB-state grading; premature endings score 0, matching upstream) |
| **BenchMax ToolCall** | Tool Use | 100 | Multi-call company planning (chains, parallel select-all, arg traps, diagnosis, state) |

**Tau3-Airline grading notes.** Final score = DB × COMMUNICATE (upstream `reward_basis`).
A conversation that does not end with agent stop, user stop, or a human transfer scores 0
regardless of the end state (the upstream `evaluate_simulation` rule). 23 of the 50 tasks
have a gold DB equal to the base DB and no `communicate_info`, so DB+COMMUNICATE alone
cannot distinguish them from doing nothing; on those tasks a zero-tool-call conversation is
scored incorrect when the task has reference actions. Upstream `nl_assertions` are not part
of `reward_basis` and are not evaluated.

**Code benchmarks: sandbox note.** Untrusted model code always runs with `--network none`
(including BigCodeBench). Only a genuine Docker-unavailable error skips a sample; grading
and execution failures count as incorrect. Zero-test guards and the last-fenced-block code
extraction require rebuilding `benchmax-sandbox` (`build.bat`) to take effect.

## Custom benchmarks

On top of the 39 built-ins you can author your own benchmarks as JSON - no Python, no rebuild.
Open **Settings → Custom benchmarks → New benchmark**, paste or import a JSON definition, validate,
save. The benchmark appears on the Run tab under the **Custom** category immediately (files live in
`records/custom_benchmarks/<slug>.json`, so they survive upgrades and .exe rebuilds). Scoring
reuses the built-in scorers — there is no code execution and Docker is never required.

```json
{
  "schema_version": 1,
  "name": "My Company Eval",
  "description": "Internal product questions",
  "category": "Custom",
  "samples": [
    {
      "task_id": "q1",
      "prompt": "Which SQL clause filters rows?\nA) WHERE\nB) GROUP BY\nC) ORDER BY\nD) JOIN",
      "type": "mcq",
      "answer": "A",
      "valid_letters": ["A", "B", "C", "D"]
    },
    {
      "task_id": "q2",
      "prompt": "Return only the number: 17 * 3",
      "type": "exact",
      "answer": "51",
      "match": "numeric"
    },
    {
      "task_id": "q3",
      "prompt": "Describe bytes in 3 words. No commas. Mention 'silicon'.",
      "type": "constraint",
      "constraints": [
        {"rule": "word_count", "max": 5},
        {"rule": "forbidden", "words": [","]},
        {"rule": "contains", "text": "silicon"}
      ]
    }
  ]
}
```

Allowed question types and their required keys:

| type | required | optional |
|------|----------|----------|
| `mcq` | `prompt`, `answer` | `valid_letters`, `single_answer`, `category` |
| `mcq_multi` | `prompt`, `answers` (list) | `valid_letters`, `category` |
| `exact` | `prompt`, `answer` (or `answers` list) | `match` (`strict`\|`numeric`), `category` |
| `exact_multi` | `prompt`, `answers` (list) | `match`, `category` |
| `constraint` | `prompt`, `constraints` (list) | `category` |
| `free_form` | `prompt`, `answer` (keyword string) | `category` |

Constraint rules are the verifiable set built into BenchMax: `word_count`, `nth_word`,
`comma_count`, `contains`, `forbidden`, `ends_with`, `starts_with`, `no_consecutive_initial`,
`contains_quote`. `task_id` is optional (auto-assigned `<slug>/<index>` when absent) and must be
unique within a file. Limits: 20,000 samples, 25 MB per file, names may not shadow a built-in
benchmark (case/dash-insensitive). Hedged MCQ answers fail — custom benchmarks inherit the same
hardened scorers as the built-ins.

## Code execution

The 6 code benchmarks (HumanEval, HumanEval+, BigCodeBench ×2, LiveCodeBench, Aider Polyglot) run in Docker (`benchmax-sandbox`). Aider Polyglot (Native) also needs Docker, with its own `benchmax-aider-bench` image and bridge networking. BigCodeBench mirrors the official harness: it executes with full builtins and unrestricted imports, the official ~241s per-task timeout, network access, and the NLTK data its tasks use. The other 32 run fully host-local. LiveBench and CRUXEval are mixed: LiveBench's coding questions ship no upstream tests and are skipped upfront (`skip_reason: no_test_suite`); CRUXEval's input-generation tasks skip when the Docker sandbox is down — its output-prediction tasks always run. HumanEval, HumanEval+, BigCodeBench, LiveCodeBench and Aider Polyglot also mark the sample as skipped (not failed) when Docker goes unreachable mid-run. Skipped samples ("skipped": true in `scoring_details`) are excluded from correctness and token averages in run stats, history exports, and the leaderboard — only graded samples count. Use `retry-failed --only-skipped` (or `--failure-type skipped`) to re-grade the Docker-affected skipped samples — marked skips (`scoring_details.skipped`) or historical rows whose error message names the Docker daemon/image — once Docker is back.

## Datasets

Full datasets download on demand from the UI (Connection tab → dataset installer) — no manual fetching required. The only exception is **RULER**, which is runtime-generated (no download; it reuses the NIAHS corpus).
