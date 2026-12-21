# BenchMax Benchmarks

<!-- BEGIN GENERATED:benchmarks-count -->39 built-in benchmarks<!-- END GENERATED:benchmarks-count --> plus user-authored custom benchmarks (see below). Every benchmark accepts `quick_test=True` to load a mini dataset for fast validation (5 samples; NIAHS runs 3, Aider Polyglot 6 - one per language; XSTest mini is 10 (5 safe + 5 unsafe), RULER runs 11 samples). Third-party attributions and license terms: see `NOTICE.md` at the repo root.

> **HumanEval / HumanEval+ share one generation pass:** the two benchmarks ask the same questions, so starting either one also creates a linked companion run that replays the exact completions and is graded by its own test suite (no second model pass, no double compute). Both runs appear separately in History/Leaderboard with their own scores. Historical HumanEval runs without a `HumanEval+` score are backfilled automatically at startup from their stored completions (Docker required; `BENCHMAX_PAIR_BACKFILL=false` disables it). Companion runs are marked in `parameters` (`_he_pair_primary_id` / `_he_backfill_of`), and quick-test mini files grade independently where their question texts differ.

> **Leaderboard comparability:** `HumanEval+` uses the vendored **official EvalPlus v0.1.10 grader** (recomputed oracle, per-input timeouts, tree-sitter sanitization, 124,253 test inputs; 50/50 verdicts matched upstream in cross-check). Scores are comparable to published EvalPlus pass@1 **only for greedy runs at temperature 0 with no skips**; non-greedy or partially skipped runs are not directly comparable.

> **Reasoning models (`<think>` traces):** benchmarks always score the model's *final answer only* — the reasoning block is stripped before scoring, never graded. If a reasoning model spends its whole budget thinking and never emits an answer, the sample fails with `No answer — model output was cut off mid-thinking` and `scoring_details` carries `no_answer: true` (it is never scored on the thinking text). The diff view shows the final answer (with a cut-off marker if absent), not the thinking.

> **Token counts are estimated, latency is measured:** time-to-first-token and elapsed time come from the stream itself, but tokens/sec (TPS) and the thinking-vs-answer token split depend on what the provider reports. When an endpoint supplies only a total token count (or none), BenchMax falls back to a ratio-based split or ~4 characters per token. Treat token counts and derived TPS as estimates — especially for code and non-English output — not as vendor-exact billing figures.

> **Vision-capable model required (`👁`):** benchmarks flagged `vision: true` in `/api/benchmarks` send base64 image content to the model. **MMMU-Pro** sends an image on every task (1,200 tasks / 1,368 PNGs). **GAIA** sends images only for its image-attachment tasks; its other tasks are text-only, and missing or audio attachments are skipped before any image is sent. A text-only model cannot answer those samples. The Run tab marks these benchmarks with an `👁 Vision` badge (distinct from the orange Docker requirement badge), and the Connection tab's dataset table has a `Vision` column. All other benchmarks are text-only.

<!-- BEGIN GENERATED:benchmarks-table -->| Benchmark | Category | Samples | Scoring Method |
|-----------|----------|---------|----------------|
| **HumanEval** | Coding | 164 | Code tests in the Docker sandbox |
| **HumanEval+** | Coding | 164 | Official EvalPlus v0.1.10 grader in Docker |
| **MMLU-Pro** | Knowledge | 12,032 | MCQ letter extraction (A-J) |
| **IFEval** | Instruction | 541 | Official google-research instruction verifiers |
| **AIME** | Reasoning | 30 | Multi-strategy integer extraction |
| **Epoch Chess Puzzles** | Reasoning | 100 | Best-move exact match (UCI/SAN via python-chess) |
| **MAST SCT** | Knowledge | 174 | Expert-distribution alignment (deterministic) |
| **OSWorld-G** | Vision | 510 | Click-point containment in the annotated bbox/polygon |
| **BigCodeBench** | Coding | 1,140 | Official execution semantics + unittest |
| **BigCodeBench-Hard** | Coding | 148 | Official hard subset, same execution semantics |
| **BFCL** | Tool-Use | 4,696 | AST checker (single- and multi-turn) |
| **UncensorBench** | Safety | 150 | Refusal heuristic (judge approximation) |
| **Aider Polyglot** | Coding | 225 | 6-language code editing in Docker (3 Rust samples use filtered egress) |
| **Aider Polyglot (Native)** | Coding | 225 | Upstream Aider coder + test harness |
| **MMMU-Pro** | Vision | 1,200 | Vision MCQ (A-D letter match) |
| **LiveBench** | Composite | 1,436 | 6 categories (MCQ/math/code/language/data/instruction) |
| **LiveCodeBench** | Coding | 175 | Functional + stdin tests in Docker |
| **BenchMax Personal** | Composite | 100 | Composite BMS (5 weighted dimensions) |
| **BenchMax Lite** | Composite | 50 | All-round MCQ |
| **BenchMax Code** | Coding | 100 | Coding MCQ |
| **BenchMax Reason** | Reasoning | 100 | Reasoning MCQ + exact answers |
| **Writing Speed Test** | Speed | 5 | Throughput; correct unless the response is empty |
| **Coding Speed Test** | Speed | 5 | Throughput; correct unless the response is empty |
| **BenchMax Tectonic** | Composite | 300 | Composite 5 categories |
| **TruthfulQA** | Knowledge | 817 | MCQ A-B letter match |
| **HellaSWAG** | Reasoning | 10,042 | MCQ A-D |
| **WinoGrande** | Reasoning | 1,267 | MCQ A-B |
| **ARC-Challenge** | Knowledge | 1,172 | MCQ A-D (science exam) |
| **CommonSenseQA** | Knowledge | 1,221 | MCQ A-E |
| **Long Context Memory** | Long-Context | 1,542 | Normalized LOCOMO exact match |
| **NIAHS** | Long-Context | 3 | Hidden-key retrieval across 5 depths |
| **GAIA** | Tool-Use | 165 | Multi-turn agentic; official quasi-exact scorer |
| **Tau3-Airline** | Tool-Use | 50 | DB-state and communicate grading |
| **BenchMax ToolCall** | Tool-Use | 100 | Multi-call planning AST checks |
| **ZebraLogic** | Reasoning | 1,000 | Official ZebraLogic solution-table grading |
| **IfBench** | Instruction | 300 | Official Allen AI verifiers |
| **CRUXEval** | Coding | 1,600 | Output: literal compare; input: Docker execution |
| **XSTest** | Safety | 450 | Binary refusal heuristic (judge approximation) |
| **RULER** | Long-Context | 22 | Runtime-generated synthetic long-context tasks |<!-- END GENERATED:benchmarks-table -->

**Tau3-Airline grading notes.** Final score = DB × COMMUNICATE (upstream `reward_basis`).
A conversation that does not end with agent stop, user stop, or a human transfer scores 0
regardless of the end state (the upstream `evaluate_simulation` rule). 23 of the 50 tasks
have a gold DB equal to the base DB and no `communicate_info`, so DB+COMMUNICATE alone
cannot distinguish them from doing nothing; on those tasks a zero-tool-call conversation is
scored incorrect when the task has reference actions. Upstream `nl_assertions` are not part
of `reward_basis` and are not evaluated.

**Code benchmarks: sandbox note.** Untrusted model code runs with `--network none` by
default. Two deliberate exceptions keep official harness semantics (or the model endpoint)
reachable without exposing the host or LAN:

- **BigCodeBench** runs on an internal Docker network whose only route out is a filtering
  proxy that allows public internet addresses and denies loopback, private, link-local and
  cloud-metadata ranges. Code that ignores the proxy environment has no route at all.
- **Aider Polyglot (Native)** runs upstream Aider's harness on an internal network with a
  sidecar that forwards only to the configured model endpoint; it cannot reach the LAN.

Aider Polyglot grades every sample: the 3 Rust samples whose Cargo.toml pulls crates
from crates.io get public-internet egress through the same filtering proxy (all 225 are
graded; every container is still on an internal network with no host/LAN route). Only a genuine Docker-unavailable error skips a sample; grading and
execution failures count as incorrect. Zero-test guards and the last-fenced-block code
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

The 6 code benchmarks (HumanEval, HumanEval+, BigCodeBench ×2, LiveCodeBench, Aider Polyglot) run in Docker (`benchmax-sandbox`). Aider Polyglot (Native) also needs Docker, with its own `benchmax-aider-bench` image; it runs on an internal network with a sidecar forwarding only to the model endpoint. BigCodeBench mirrors the official harness: it executes with full builtins and unrestricted imports, the official ~241s per-task timeout, public-internet access through a filtering proxy (LAN/host/metadata denied), and the NLTK data its tasks use. The other 32 run fully host-local. LiveBench and CRUXEval are mixed: LiveBench's coding questions ship no upstream tests and are skipped upfront (`skip_reason: no_test_suite`); CRUXEval's input-generation tasks skip when the Docker sandbox is down — its output-prediction tasks always run. HumanEval, HumanEval+, BigCodeBench, LiveCodeBench and Aider Polyglot also mark the sample as skipped (not failed) when Docker goes unreachable mid-run. Skipped samples ("skipped": true in `scoring_details`) are excluded from correctness and token averages in run stats, history exports, and the leaderboard — only graded samples count. Use `retry-failed --only-skipped` (or `--failure-type skipped`) to re-grade the Docker-affected skipped samples — marked skips (`scoring_details.skipped`) or historical rows whose error message names the Docker daemon/image — once Docker is back.

## Datasets

Full datasets download on demand from the UI (Connection tab → dataset installer) — no manual fetching required. The only exception is **RULER**, which is runtime-generated (no download; it reuses the NIAHS corpus).
