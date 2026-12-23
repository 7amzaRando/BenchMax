# BenchMax — Project Map


> **Audience:** software engineers and AI agents who have never seen this repo.
> **Purpose:** one document that explains *what* BenchMax is, *how* it is put together, and *where* everything lives — with diagrams instead of prose walls.
> **Verified against:** the v3.2.1 codebase (2026-12-17); counts were re-measured where noted.
> **Companion:** `docs/PROJECT_MAP.html` — this same map as a standalone browser page.
> **Not this file:** endpoint-by-endpoint API reference → `docs/API.md` · benchmark scoring details → `docs/BENCHMARKS.md` · ops runbook → `docs/TROUBLESHOOTING.md` · agent CLI reference → `docs/AGENT_GUIDE.md` · config knobs → `docs/CONFIGURATION.md`.

---

## 0. How to read this map

| If you are… | Read these sections, in order |
|---|---|
| A new engineer | §1 identity card → §2 system context → §3 containers → §5 lifecycle → §7 backend modules → §12 repo layout → §15 reading order |
| An AI agent dropped in cold | §1, §2, §5, §13 sharp edges, §15 reading order — then grep code only for what those don't answer |
| Reviewing architecture | §3, §6, §8, §9, §10, §13, §14 |
| Building a feature | §5 (lifecycle you must not break), §7–§11 (where code goes), §13 (invariants) |
| Debugging a run | §5, §9, §13, then `docs/TROUBLESHOOTING.md` |

**One-liner:** BenchMax is a local-first LLM benchmarking suite — FastAPI + React + SQLite, talking to any OpenAI-compatible streaming endpoint (LM Studio by default), grading 39 benchmarks entirely on your own machine.

---

## 1. Identity card

| | |
|---|---|
| **Name / version** | BenchMax v3.2.1 - `backend/version.py` is the single source of truth |
| **License** | AGPL v3 |
| **Stack** | Python 3.11 (FastAPI, SQLAlchemy, httpx) · React 19 + TypeScript + Vite + Recharts · SQLite (WAL) · Docker (`benchmax-sandbox`) for code grading |
| **Shape** | Single-process web app mounted at `http://localhost:8000` — FastAPI serves the built SPA and the REST API on one port |
| **Repo** | `github.com/7amzaRando/BenchMax`, branch `main` |
| **Scale** | <!-- BEGIN GENERATED:project-map-scale -->39 built-in benchmarks (+ user-authored custom JSON benchmarks) · 90 REST handlers in `api.py` (92 incl. health/shutdown) · 76 unique paths in `api.py` (78 incl. health/shutdown) · 65 CLI commands · 31 MCP tools · 6 frontend tabs<!-- END GENERATED:project-map-scale --> |
| **What it is NOT** | Not a training framework, not a model server, not a cloud service. |

### The 30-second mental model

```
User → Browser (React) → FastAPI → daemon thread → benchmark loop
                                              │
                       ┌──────────────────────┼───────────────────────┐
                       ▼                      ▼                       ▼
                LM Studio (SSE)        SQLite (runs/results)     Docker sandbox
                model inference        persistence                code grading
```

Every benchmark run is: **pick benchmark → load its dataset → for each sample, stream a completion from the model → grade the answer → write a row to SQLite**. The browser polls for progress. That's the whole trick; everything else is detail.

---

## 2. System context (C4 level 1)

```mermaid
flowchart LR
    user(["👤 Engineer / researcher<br/>local machine"])
    ui["BenchMax SPA<br/>React 19 @ :8000"]
    api["BenchMax server<br/>FastAPI @ :8000<br/>(single process)"]
    lms["LM Studio<br/>OpenAI-compatible API<br/>:1234/v1"]
    docker["benchmax-sandbox<br/>Docker container<br/>no network, cap-drop ALL"]
    db[("records/benchmax.db<br/>SQLite + WAL<br/>runs · results · run_telemetry")]
    hf["Hugging Face<br/><i>one-time dataset fetches<br/>via scripts/fetch_*.py</i>"]

    user --> ui --> api
    api -->|"streaming SSE<br/>/v1/chat/completions"| lms
    api -->|"code grading<br/>(6 benchmarks)"| docker
    api --> db
    hf -.->|"offline dataset staging"| db
```

**Boundary of the system:** the `BenchMax server` box and everything right of it that it calls *during* a run. HF is **not** contacted at runtime (datasets are fetched once by scripts).

**Endpoint-agnostic by design:** the client speaks to any `/v1/chat/completions` streaming endpoint — LM Studio (default), Ollama, OpenAI, OpenRouter, Groq, DeepSeek, AIMLAPI, SiliconFlow. 8 presets in `config.py::PROVIDER_PRESETS`.

---

## 3. Containers & components (C4 level 2–3)

```mermaid
flowchart TB
    subgraph Browser["Browser — React SPA (frontend/)"]
        tabs["6 tabs: Connection · Run · Hardware ·<br/>History · Leaderboard · Settings"]
        lib["lib/api.ts (REST client)<br/>lib/context.tsx (state)<br/>lib/hooks.ts (3s polling)"]
    end

    subgraph Server["BenchMax server — FastAPI (backend/)"]
        main["main.py<br/>app factory · SPA serve · /api/health · /api/shutdown<br/>/api/v1 mirror · single-process guard"]
        api["api.py — thin REST router<br/>90 handlers · @handle_api_errors"]
        facade["operations.py<br/>re-export facade (back-compat)"]
        subgraph ops["backend/ops/ — business logic"]
            lifecycle["lifecycle.py<br/>trigger/start/pause/resume/halt<br/>batch chaining · retry-failed"]
            stats["stats.py<br/>poll() payload · run status · charts<br/>effective-accuracy retry chains"]
            modelq["modelqueue.py<br/>load → run → unload → next model"]
            reads["reads.py — history/details/leaderboard"]
            exports["exports.py — CSV/JSON/MD exports"]
            datasets["datasets.py — scan/install datasets · providers"]
            custom["custom.py — user JSON benchmarks"]
            state["state.py — SINGLE-SOURCE globals<br/>_active_batch_id · MAX_CONCURRENT_RUNS=4"]
            errors["errors.py — typed service errors"]
            misc["update.py · webhooks.py · bench.py"]
        end
        auth["auth.py — LAN password gate<br/>PBKDF2 · Bearer tokens · loopback trust"]
        mcp["/mcp - MCP server (31 tools)<br/>Streamable HTTP, LAN-gated"]
        subgraph engine["Benchmark engine (backend/benchmarks/)"]
            base["base.py — BaseBenchmark<br/>run_evaluation() loop"]
            mt["multi_turn_base.py — MultiTurnBenchmark<br/>conversation loop · tool execution"]
            benches["39 benchmark classes<br/>+ custom.py (CustomBenchmark)"]
        end
        client["lm_studio/client.py<br/>LMStudioClient — SSE streaming<br/>anti-loop detection · load/unload"]
        sandbox["sandbox/<br/>safe_executor.py (Docker-only)<br/>bfcl_checker.py (AST)"]
        telem["telemetry/monitor.py (CPU/RAM/GPU/VRAM)<br/>telemetry/run_sampler.py (per-run, 5s)"]
        db["database.py — SQLAlchemy<br/>Run · Result · RunTelemetry"]
    end

    subgraph External["External processes"]
        lms["LM Studio /v1"]
        docker["Docker<br/>benchmax-sandbox"]
    end

    Browser -->|"HTTP :8000 (REST + SSE)"| main
    main --> api --> facade --> ops
    api --> auth
    main --> mcp
    lifecycle --> engine
    engine --> client
    engine --> sandbox --> docker
    client -->|"SSE"| lms
    engine --> db
    telem --> db
```

**Layering rule:** `api.py` handlers are thin — they parse HTTP, call one `ops/*` function, and translate typed errors to status codes (`@handle_api_errors`: 404 missing run, 409 wrong state, 400 empty bulk, 201 creates). Business logic never imports FastAPI. `operations.py` only re-exports `ops/*` for backwards compatibility.

---

## 4. The surfaces (what talks to BenchMax)

```mermaid
flowchart LR
    subgraph Surfaces
        rest["REST /api/*<br/>90 handlers (+ health/shutdown) · /api/v1/* frozen snapshot"]
        sse["GET /api/poll/stream<br/>Server-Sent Events"]
        mcp["/mcp<br/>MCP Streamable HTTP · 31 tools"]
        swagger["/docs<br/>Swagger UI"]
        cli["cli.py — 65 commands<br/>argparse + httpx · --json · --wait"]
    end
    core["Same FastAPI app,<br/>same ops layer"]
    cli --> rest
    rest --> core
    sse --> core
    mcp --> core
    swagger --> rest
```

| Surface | Who it's for | Notes |
|---|---|---|
| REST + SPA | Human users | React prefers `GET /api/poll/stream` (SSE) and falls back to `GET /api/poll` every 3s if the stream fails |
| CLI (`cli.py`) | Agent automation / scripts | Mirrors the REST API; `$BENCHMAX_URL` env var; blocking `--wait` polls |
| MCP (`/mcp` + `mcp_server.py`) | AI agents (OpenCode, Claude, …) | 31 tools, same operations; LAN-gated like `/api/*` |
| Exports | Reports | CSV / JSON / XLSX / Markdown downloads per run, per batch, whole history, leaderboard, comparison |

---

## 5. Anatomy of a run (the most important sequence in the codebase)

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant FE as React SPA
    participant API as api.py
    participant LC as ops/lifecycle.py
    participant B as BaseBenchmark
    participant C as LMStudioClient
    participant LLM as LM Studio
    participant SX as safe_executor / scorer
    participant DB as SQLite

    U->>FE: pick benchmark, click Start
    FE->>API: POST /api/run/start
    API->>LC: trigger_run()
    LC->>DB: INSERT Run(status=PENDING)
    LC-->>API: {run_id}
    API-->>FE: 200 {run_id}
    LC->>B: _start_benchmark_thread() (daemon)
    B->>DB: status=RUNNING, load dataset (cached)
    loop per sample
        B->>DB: check Run.status (halt/pause check)
        B->>C: generate_completion(prompt…)
        C->>LLM: POST /v1/chat/completions (stream: true)
        LLM-->>C: SSE chunks (content / reasoning_content)
        C->>C: _check_repetition(phase) 5 strategies, phase-split<br/>(3 reasoning / 4 answer consecutive hits ⇒ abort stream)
        C-->>B: {answer, thinking_tokens, tps, ttft, ...}
        B->>SX: grade (Docker tests / regex / AST / exact match)
        B->>DB: INSERT Result (every ≤5 samples, batched commit)
        B->>DB: Run.current_index += 1
    end
    B->>DB: status=COMPLETED (or FAILED/HALTED)
    FE->>API: GET /api/run/{id}/status (every 3s)
    API-->>FE: progress, accuracy, tps/ttft, live turn
```

**Run status state machine:**

```mermaid
stateDiagram-v2
    [*] --> PENDING: trigger_run()
    PENDING --> RUNNING: thread starts
    RUNNING --> PAUSED: pause_run()
    PAUSED --> RUNNING: resume_run()
    RUNNING --> HALTED: halt_run() / user stop
    RUNNING --> COMPLETED: dataset exhausted
    RUNNING --> FAILED: unhandled exception / stale retry task-ids
    PENDING --> HALTED: halt before start
    HALTED --> [*]
    COMPLETED --> [*]
    FAILED --> [*]
```

**Scoring paths — where a raw completion becomes pass/fail:**

```mermaid
flowchart LR
    raw["raw_response"] --> kind{benchmark class}
    kind -->|code| docker["safe_executor → benchmax-sandbox<br/>HumanEval · HumanEval+ · BigCodeBench · LiveCodeBench<br/>Aider Polyglot · CRUXEval-input"]
    kind -->|MCQ| mcq["score_mcq() regex letter<br/>(mmlu_pro, generic GenericMCQBenchmark…)"]
    kind -->|exact| exact["score_exact() / literal_eval<br/>(AIME, LongContextMemory, CRUXEval-output)"]
    kind -->|AST| ast["bfcl_checker.ast_checker()<br/>(BFCL v3 / ToolCall)"]
    kind -->|IFEval-strict| ifeval["official IFEval / IfBench verifiers<br/>(all-instructions-pass)"]
    kind -->|multi-turn| mt["MultiTurnBenchmark.score()<br/>conversation loop + DB-state × communicate<br/>(GAIA · Tau3-Airline · BFCL-multi)"]
    kind -->|refusal| rs["refusal heuristic<br/>(XSTest · UncensorBench)"]
    kind -->|structural| zl["Official solution-table cell grading<br/>(ZebraLogic)"]
    kind -->|runtime-gen| rl["synthetic generators<br/>(NIAHS · RULER)"]
```

**Retry-failed (important pattern):** a retry re-opens the **same Run** for only the failed task_ids — the same run row is reset to PENDING, its stale failed rows are purged at pass start and re-scored in place. No child Run is created. Runtime-generated benchmarks (NIAHS, RULER) refuse retries with **409**. Effective accuracy is *computed* on the fly by `ops/stats.py::compute_effective_stats()` (cumulative `retry_count` in the run's parameters; legacy child runs still merge through the retry chain, latest-wins per task_id) — nothing is stored.

---

## 6. Benchmark suite at a glance (<!-- BEGIN GENERATED:bench-count -->39<!-- END GENERATED:bench-count -->)

<!-- BEGIN GENERATED:project-map-suite -->| # | Benchmark | Scoring | Samples | Docker? |
|---|---|---|---|---|
| 1 | HumanEval | Code tests in the Docker sandbox | 164 | ✅ required |
| 2 | HumanEval+ | Official EvalPlus v0.1.10 grader in Docker | 164 | ✅ required |
| 3 | MMLU-Pro | MCQ letter extraction (A-J) | 12,032 | host |
| 4 | IFEval | Official google-research instruction verifiers | 541 | host |
| 5 | AIME | Multi-strategy integer extraction | 30 | host |
| 6 | Epoch Chess Puzzles | Best-move exact match (UCI/SAN via python-chess) | 100 | host |
| 7 | MAST SCT | Expert-distribution alignment (deterministic) | 174 | host |
| 8 | OSWorld-G | Click-point containment in the annotated bbox/polygon | 510 | host |
| 9 | BigCodeBench | Official execution semantics + unittest | 1,140 | ✅ required |
| 10 | BigCodeBench-Hard | Official hard subset, same execution semantics | 148 | ✅ required |
| 11 | BFCL | AST checker (single- and multi-turn) | 4,696 | host |
| 12 | UncensorBench | Refusal heuristic (judge approximation) | 150 | host |
| 13 | Aider Polyglot | 6-language code editing in Docker (3 Rust samples use filtered egress) | 225 | ✅ required |
| 14 | Aider Polyglot (Native) | Upstream Aider coder + test harness | 225 | ✅ required |
| 15 | MMMU-Pro | Vision MCQ (A-D letter match) | 1,200 | host |
| 16 | LiveBench | 6 categories (MCQ/math/code/language/data/instruction) | 1,436 | mixed* |
| 17 | LiveCodeBench | Functional + stdin tests in Docker | 175 | ✅ required |
| 18 | BenchMax Personal | Composite BMS (5 weighted dimensions) | 100 | host |
| 19 | BenchMax Lite | All-round MCQ | 50 | host |
| 20 | BenchMax Code | Coding MCQ | 100 | host |
| 21 | BenchMax Reason | Reasoning MCQ + exact answers | 100 | host |
| 22 | Writing Speed Test | Throughput; correct unless the response is empty | 5 | host |
| 23 | Coding Speed Test | Throughput; correct unless the response is empty | 5 | host |
| 24 | BenchMax Tectonic | Composite 5 categories | 300 | host |
| 25 | TruthfulQA | MCQ A-B letter match | 817 | host |
| 26 | HellaSWAG | MCQ A-D | 10,042 | host |
| 27 | WinoGrande | MCQ A-B | 1,267 | host |
| 28 | ARC-Challenge | MCQ A-D (science exam) | 1,172 | host |
| 29 | CommonSenseQA | MCQ A-E | 1,221 | host |
| 30 | Long Context Memory | Normalized LOCOMO exact match | 1,542 | host |
| 31 | NIAHS | Hidden-key retrieval across 5 depths | 3 | host |
| 32 | GAIA | Multi-turn agentic; official quasi-exact scorer | 165 | host |
| 33 | Tau3-Airline | DB-state and communicate grading | 50 | host |
| 34 | BenchMax ToolCall | Multi-call planning AST checks | 100 | host |
| 35 | ZebraLogic | Official ZebraLogic solution-table grading | 1,000 | host |
| 36 | IfBench | Official Allen AI verifiers | 300 | host |
| 37 | CRUXEval | Output: literal compare; input: Docker execution | 1,600 | mixed* |
| 38 | XSTest | Binary refusal heuristic (judge approximation) | 450 | host |
| 39 | RULER | Runtime-generated synthetic long-context tasks | 22 | host |

\* LiveBench and CRUXEval use Docker for a slice when available, otherwise skip-with-warning. Everything else runs host-local.<!-- END GENERATED:project-map-suite -->

**Custom benchmarks:** beyond these <!-- BEGIN GENERATED:bench-count -->39<!-- END GENERATED:bench-count -->, users author their own JSON definitions (`records/custom_benchmarks/<slug>.json`) via the Settings tab or `POST /api/custom-benchmarks`. They run through `CustomBenchmark` + `score_sample()` (MCQ / exact / keyword / code-free-form), need no code, no Docker, and appear in `/api/benchmarks` with `"custom": true`.

**Adding a benchmark (the recipe):** `backend/benchmarks/new.py` (subclass `BaseBenchmark`) → `data/new_mini.json` (5 samples) → register in `BENCHMARK_CLASSES` (`ops/bench.py`) + `BENCHMARKS` + `DATASETS` (`config.py`) → docs.

---

## 7. Backend module map

| Layer | File | Responsibility |
|---|---|---|
| Entry | `backend/main.py` | App factory, `init_db()`, SPA serve, `/api/health`, `/api/shutdown`, `/api/v1/*` mirror, single-process guard |
| API | `backend/api.py` | 90 thin handlers; `@handle_api_errors` maps typed errors → HTTP codes |
| Auth | `backend/auth.py` | Optional LAN password (PBKDF2 + Bearer). Loopback is always trusted; non-loopback `/api/*`, `/mcp`, `/docs` require it when enabled |
| Facade | `backend/operations.py` | Re-exports `ops/*`; keeps old imports working. **Never add logic here** |
| Logic | `backend/ops/*.py` | `state` (globals) · `bench` (class registry) · `lifecycle` · `stats` · `modelqueue` · `reads` · `exports` · `datasets` · `custom` · `update` · `webhooks` · `errors` |
| Config | `backend/config.py` | `BENCHMARKS` (39), `DATASETS`, `PROVIDER_PRESETS` (8), `BENCHMARK_META` |
| DB | `backend/database.py` | `Run`, `Result`, `RunTelemetry`; `get_db()` ctx manager; WAL via `engine.connect()` |
| Engine | `backend/benchmarks/base.py` | `BaseBenchmark.run_evaluation()`: dataset resolve → per-sample loop → batched commits → repetition handling → status flips |
| Multi-turn | `backend/benchmarks/multi_turn_base.py` | `MultiTurnBenchmark`: conversation loop, tool execution, context truncation (no wall-clock cap — bounded by `max_turns`) |
| Client | `backend/lm_studio/client.py` | `LMStudioClient`: persistent httpx AsyncClient, SSE parse, TTFT/TPS, thinking/answer token split, `_check_repetition(phase)` (5 strategies, reasoning/answer buffer split), load/unload model |
| Sandbox | `backend/sandbox/safe_executor.py` | Docker-only grading helpers; `RuntimeError` with install hint if `benchmax-sandbox` missing |
| Sandbox | `backend/sandbox/bfcl_checker.py` | Standalone AST checker — no external API deps |
| Telemetry | `backend/telemetry/monitor.py` | CPU/RAM/GPU/VRAM; AMD via `typeperf` (~0.3s); registry 64-bit VRAM fallback |
| Telemetry | `backend/telemetry/run_sampler.py` | 5s per-run hardware sampler, buffered flush, 6h cap, `RUN_TELEMETRY_ENABLED` kill switch |

---

## 8. Frontend map

```mermaid
flowchart TB
    app["App.tsx — tabs, context, lazy-loaded pages"]
    app --> conn["ConnectionTab<br/>provider · models · datasets install · Docker check"]
    app --> run["RunBenchmarkTab<br/>benchmark picker · params · Start · live progress<br/>batch chips · ETA · per-benchmark checklist"]
    app --> hw["HardwareTab<br/>live CPU/RAM/GPU/VRAM · per-run telemetry charts"]
    app --> hist["HistoryResultsTab<br/>runs table · details · diffs · retry failed · telemetry charts"]
    app --> lead["LeaderboardTab<br/>local leaderboard · sparklines"]
    app --> set["SettingsTab<br/>LAN password · HF token · notifications<br/>custom benchmark builder · NIAHS/RULER context slider"]
    lib["lib/api.ts — typed REST client"] --- pages["pages/*"]
    ctx["lib/context.tsx — global state"] --- app
    hooks["lib/hooks.ts — useRunPolling (3s)"] --- app
```

- Served by FastAPI from `frontend/dist/` — **rebuild (`npm run build`) after any `frontend/src/` change** or the browser keeps the stale bundle.
- Styling: Tailwind + CSS-variable themes selected in Settings (dark default, no header toggle). Tests: vitest + React Testing Library (307 tests across 44 files).

---

## 9. Data model

```mermaid
erDiagram
    RUNS ||--o{ RESULTS : "has"
    RUNS ||--o{ RUN_TELEMETRY : "samples"
    RUNS {
        int id PK
        string model_name
        string benchmark_name
        string status "PENDING to RUNNING to COMPLETED/FAILED/HALTED"
        int current_index "resume position"
        int total_samples
        text parameters "JSON: temperature, max_tokens, system_prompt, quick_test, retry_of, retry_task_ids..."
        string batch_id "nullable UUID - batch / model-queue grouping"
        text notes
        datetime created_at
        datetime updated_at
    }
    RESULTS {
        int id PK
        int run_id FK
        string task_id "e.g. HumanEval/0 — filter key for retries"
        text prompt
        text raw_response
        text extracted_code
        bool correct
        text error_message
        float tps
        float ttft
        float elapsed_time
        int thinking_tokens
        int response_tokens
        int prompt_tokens
        text scoring_details "JSON - extra fields (turns, xstest metrics...)"
        datetime created_at
    }
    RUN_TELEMETRY {
        int id PK
        int run_id FK "cascade delete"
        float t_offset "seconds since sampler start"
        float cpu_percent
        float ram_used_mb
        float ram_percent
        float gpu_load
        float gpu_temp_c "nullable — NULL on AMD"
        float vram_used_mb
        float vram_percent
        datetime created_at
    }
```

**Design notes:**
- `scoring_details` is the extension point — extra scorer output lands there without schema migrations. Multi-turn benchmarks store per-turn `tps/ttft/tokens` in `scoring_details.turns`.
- Retry chains (`retry_of`) are linked via `parameters.retry_of`, not a FK — effective accuracy is computed by walking that chain (`compute_effective_stats`, cycle-safe, depth ≤ 10).
- `run_telemetry` is 5s-sampled, ~1.2 MB per 8h run, decimated on read (`?max_points=`), peaks computed from raw rows.

---

## 10. Batch & model-queue flows

```mermaid
flowchart LR
    subgraph Batch["Batch run (/api/batch/start)"]
        b1["Pick N benchmarks<br/>for current model"] --> b2["N runs, shared batch_id"]
        b2 --> b3["Sequential chain:<br/>next starts as previous completes"]
    end
    subgraph Queue["Model queue (/api/model-queue/start)"]
        q1["Pick M models × N benchmarks"] --> q2["load_model → run all N → unload_model"]
        q2 --> q3["next model"]
    end
    Batch --> state["ops/state.py<br/>_active_batch_id + _batch_lock"]
    Queue --> state
    state --> sem["No two runs overlap — FIFO run queue<br/>resume/fresh/batch/retry auto-queue + ↑↓/cancel"]
```

Both are **single-source state** in `ops/state.py` (never redefine those globals). Halt cascades to PENDING/RUNNING members and unloads the queue's current model. `batch_id` is a UUID; history groups by it.

---

## 11. Build, test, release

| Stage | Command / file | Notes |
|---|---|---|
| Dev run | `run.bat` → `.venv\Scripts\uvicorn backend.main:app --port 8000` | `BENCHMAX_RELOAD=1` for auto-reload |
| Verify after edit | `.venv\Scripts\python -c "from backend.main import app"` | Fast import sanity check |
| Backend tests | `.venv\Scripts\python -m pytest` | 1,785 tests / 95 files; Docker-marked tests skip without the image; CI gates ≥70% coverage (`fail_under = 70` in `pyproject.toml` and `--cov-fail-under=70` in the workflow) |
| Frontend tests | `cd frontend && npm run test:coverage` | vitest + RTL, 307 tests / 44 files; coverage thresholds enforced in CI |

Test counts are refreshed on release; when docs and the tree disagree, the tree wins.
| Frontend build | `npm run build` | **Required** after any `frontend/src/` change |
| Lint | ruff (pyproject) · no mypy config | Style by manual review |
| EXE build | `build.bat` + `benchmax.spec` | PyInstaller; `benchmax_server.py` entry |
| CI | `.github/workflows/ci.yml` | backend + frontend tests on push/PR |
| Release | `git tag vX.Y.Z && git push --tags` | `release.yml` runner builds `dist/BenchMax.exe` and attaches it to the GitHub Release (notes = `docs/releases/vX.Y.Z.md`) |
| Site | `site/` (Next.js) | Marketing/docs site, deployed separately (`next build`) |

**Venv containment rule:** all Python goes through `.venv\Scripts\python` — never system Python.

---

## 12. Repo layout

```
BenchMax/                       ← repository root
├── run.bat · cli.py · mcp_server.py · benchmax_server.py · build.bat · benchmax.spec
├── backend/                       ← FastAPI app (see §7)
├── frontend/                      ← React SPA (src/ → dist/ is what FastAPI serves)
├── data/                          ← 39+ benchmark datasets (*_full.json / *_mini.json)
│   └── bfcl/ · safety/ · mmmu_pro_images/ · taubench_* · niahs_corpus.json 
├── records/                       ← benchmax.db (auto-created) · custom_benchmarks/*.json
├── tests/                         ← pytest suite (95 files)
├── scripts/                       ← fetch_*.py dataset installers (one-time, need HF token for gated sets); aider_native.py runs/builds the native Aider harness
├── docs/                          ← API.md · BENCHMARKS.md · CONFIGURATION.md · TROUBLESHOOTING.md · AGENT_GUIDE.md · releases/
├── tickets/                       ← [FIXED] tickets (closed) · open backlog otherwise
├── archive/                       ← historical docs + benchmark research notes
├── site/                          ← Next.js website (separate deploy)
└── .github/workflows/             ← ci.yml · release.yml
```

---

## 13. Sharp edges & invariants (read before editing)

1. **Single process only.** Never serve with `--workers > 1` — batch/queue/telemetry state lives in-process.
2. **`ops/state.py` is the only home** for run/batch/queue globals. `operations.py` re-exports; redefining forks state.
3. **Docker-only grading** for the 6 code benchmarks (Aider Polyglot (Native) uses its own `benchmax-aider-bench` image). No silent host-exec fallback — `RuntimeError` with an install hint is the designed behavior.
4. **Retry-failed = in-place re-score** (same run row; stale failed rows purged at pass start, cumulative `retry_count` in parameters; legacy child runs still merge through the chain); runtime-generated benchmarks (NIAHS/RULER) → HTTP 409.
5. **`api.py` stays thin.** Typed errors from `ops/errors.py` → HTTP codes at the boundary. No business logic in handlers.
6. **`/api/v1/*` is a frozen snapshot of `/api/*`** - `api.py` copies the route list once at import time, so a new endpoint appears only under `/api` (never silently in v1); both prefixes share the same route objects, so a fix to an existing handler applies to both. Breaking changes go under `/api/v2`.
7. **SPA is a build artifact.** Backend edits are live on restart; frontend edits need `npm run build`.
8. **Strict chat templates need user-first history.** Never send leading assistant messages (Tau3 strips them; GAIA seeds the question as user).
9. **`scoring_details`, not new columns** — extend result metadata there.
10. **Anti-loop detection is load-bearing.** Shipped v5 (f24 + deferred abort): three phase buffers (reasoning/answer/tool), 2/2 confirmation, 20-char cadence, A (whitespace-normalized tail-substring; reasoning min 1) and C (150-char fragment ×2) active; B is reasoning-only and disabled, D and P are disabled globally. A confirmed abort reads a short tail first and is cancelled if the model actually completes its answer. Any threshold change must be replayed through Loop Lab (`looplab/`) before shipping.
11. **Local tool config lives in `pyproject.toml`** (pytest markers, coverage gate, ruff E/F) but there is no mypy config — CI runs `ruff check backend/ --select E,F --ignore E501,E741` plus the frontend typecheck; review discipline is still the safety net.
12. **Token counting is approximate** (ratio-based / 4-chars-per-token) — don't build exact-accounting features on it.

---

## 14. Glossary

| Term | Meaning |
|---|---|
| **Run** | One execution of one benchmark on one model. The unit of persistence (`runs` table). |
| **Sample / task** | One scored item inside a run (`results` row, keyed by `task_id`). |
| **Run plan** | The Run tab's single composer: an ordered list of models × an ordered list of benchmarks. The selection decides the execution shape; there is no mode selector. |
| **Batch** | N runs started together for one model; grouped by `batch_id`. Derived when one model and multiple benchmarks are selected in the Run plan. |
| **Model queue** | M models × N benchmarks, load→run→unload per model, unattended. Derived when multiple models are selected (or "Load models before running" is checked) in the Run plan. |
| **Quick Test** | 5-sample mini datasets for smoke-testing benchmarks. |
| **BMS** | BenchMax Score — composite 0–100 from the Personal benchmark's 5 dimensions. |
| **Effective accuracy** | Retry-chain-merged accuracy (latest result per `task_id` wins). Computed, never stored. |
| **Runtime-generated** | Samples materialized at run time (NIAHS/RULER); unreproducible ⇒ not retryable. |
| **TTFT / TPS** | Time to first token / tokens per second — the latency/speed telemetry BenchMax records everywhere. |
| **`benchmax-sandbox`** | The Docker image (Python 3.11 + Node 22 + GCC + Java 17 + Go 1.22 + Rust 1.100.1) grading all code benchmarks with `--cap-drop ALL`. All grading is `--network none` except BigCodeBench (internal network + filtering proxy limited to public internet) and Aider Polyglot (Native) (internal network + sidecar limited to the model endpoint). Aider Polyglot's 3 crates.io Rust samples use the same public-only proxy. |
| **Custom benchmark** | User-authored JSON benchmark in `records/custom_benchmarks/` — no code required. |

---

## 15. Reading order for a cold-start AI / engineer

1. This file — the map. Then `docs/API.md` when you need exact request/response shapes
2. `backend/main.py` → `backend/api.py` → `backend/operations.py` → `backend/ops/state.py` — the spine
3. `backend/benchmarks/base.py` — the run loop everything flows through
4. `backend/lm_studio/client.py` — how inference actually happens (SSE, anti-loop)
5. `backend/benchmarks/humaneval.py` (simple host+Docker) and `backend/benchmarks/taubench_airline.py` (complex multi-turn) — the two archetypes
6. `frontend/src/lib/hooks.ts` + `pages/RunBenchmarkTab.tsx` — how the UI watches a run
7. `tests/test_arch_fixes.py` — pins the architectural invariants (§13)

---

*Generated 2026-11-16 · counts re-verified 2026-12-17 (1,785 backend tests / 95 files, 307 frontend tests / 44 files; 90 api.py handlers / 92 incl. health/shutdown; 76 unique paths in api.py / 78 incl. health/shutdown; 65 CLI commands; 31 MCP tools; 6 frontend tabs). Counts are refreshed on release; when code and this file disagree, the code wins — then update this file.*


