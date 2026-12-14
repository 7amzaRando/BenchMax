# BenchMax

**Local-first LLM benchmarking — 36 benchmarks, 42,797 samples, one dashboard.**

Works with LM Studio, Ollama, OpenAI, and any OpenAI-compatible endpoint.

**[Official Site](https://7amzarando.github.io/BenchMax/)** · **[Docs](https://7amzarando.github.io/BenchMax/docs/)** · **[Releases](https://github.com/7amzaRando/BenchMax/releases)** · **[Issues](https://github.com/7amzaRando/BenchMax/issues)**

[![Python 3.11](https://img.shields.io/badge/Python_3.11-3776AB?style=flat&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React 19](https://img.shields.io/badge/React_19-61DAFB?style=flat&logo=react&logoColor=black)](https://react.dev/)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](LICENSE)
[![CI](https://github.com/7amzaRando/BenchMax/actions/workflows/ci.yml/badge.svg)](https://github.com/7amzaRando/BenchMax/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/7amzaRando/BenchMax)](https://github.com/7amzaRando/BenchMax/releases)

---

## Project Phoenix

BenchMax has been quiet since v2.0.3. **Project Phoenix** is the comeback release: three months of work landed in one upgrade, without changing the core promise — every question is asked, graded, and stored on your machine.

| New in Project Phoenix | What it does |
|---|---|
| **ZebraLogic** | 1,000 machine-verified logic-grid puzzles, graded on the exact JSON grid |
| **IFBench** | 300 held-out instruction-following prompts, scored by the official Allen AI verifiers |
| **CRUXEval** | 1,600 code-execution reasoning tasks (output prediction + input generation) |
| **XSTest** | 450 over-refusal prompts, scored with a documented binary refusal heuristic |
| **RULER** | 11 synthetic long-context task types at the context length you choose |
| **Retry failed** | Re-score only the failed samples — back into the same run, not a duplicate |
| **Per-run telemetry** | CPU / RAM / GPU / VRAM sampled every 5 seconds and charted per run |
| **Custom benchmarks** | Author JSON benchmarks in the UI and score them with the built-in graders |
| **Live queue control** | Every run is FIFO; reorder or cancel a queued run without restarting |
| **Seven themes** | Light, Dark, Obsidian, Nord, Classic, Oak, Walnut — plus a `Ctrl K` command palette |
| **Hardening pass** | Host-header allowlist, SSRF guards, login lockout, export sanitization, digest-pinned sandbox base image |

---

## Why BenchMax

- **A full eval suite, not a demo.** 36 benchmarks and 42,797 samples across code, math, reasoning, knowledge, instruction following, tool calling, safety, vision, long context, and agentic tasks.
- **Everything stays local.** Runs, answers, diffs, token counts, and hardware telemetry live in SQLite. No cloud account, no API key for the app itself.
- **Latency is measured; token counts are estimated.** Time-to-first-token and elapsed time come from the live stream, and per-run hardware charts are captured for every sample. When a provider reports only a total token count (or none), the thinking/answer split and tokens/sec fall back to a ratio-based or ~4-chars-per-token estimate — accurate enough for comparisons, not billing-grade.
- **Built for comparing models.** Batch queues, multi-model load/unload queues, pause/resume from the exact sample, retries, head-to-head charts, and exports.
- **Agent-ready.** A 63-command CLI, a 31-tool MCP server, a REST API, and run-event webhooks.
- **Extensible.** Drop a JSON benchmark into Settings and run it with the same scorers — no Python and no rebuild.
- **Free and open source** (AGPL v3) by [**Rando**](https://github.com/7amzaRando).

---

## Screenshots

![Run Benchmark tab](images/Run_Tab.png)
![History and results](images/History_Tab.png)
![Hardware monitoring](images/Hardware_Tab.png)
![Settings](images/Settings_Tab.png)
![Leaderboard](images/Leaderboard_Tab.png)

---

## Quick Start

Requires **Python 3.11** and **Node.js 22+** (Node is only needed for the one-time frontend build). The dependency lock is compiled for Python 3.11.

```bash
git clone https://github.com/7amzaRando/BenchMax.git
cd BenchMax
python -m venv .venv
```

Then install with the interpreter from the venv you just created:

```powershell
# Windows PowerShell
.venv\Scripts\python -m pip install --require-hashes -r backend\requirements.lock
```

```bash
# macOS / Linux
.venv/bin/python -m pip install --require-hashes -r backend/requirements.lock
```

Build the frontend once, then start the server:

```bash
cd frontend
npm ci
npm run build
cd ..
```

```powershell
# Windows
.\run.bat
```

```bash
# macOS / Linux
.venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Open **http://localhost:8000**, connect to your provider (LM Studio, Ollama, OpenAI, OpenRouter, Groq, DeepSeek, AIMLAPI, or SiliconFlow), pick a benchmark, and press **Start**.

Prefer a standalone app? `.\build.bat` produces `dist\BenchMax.exe` (no Python needed). Every version tag (`vX.Y.Z`) also builds one on GitHub Actions and attaches it to the release.

**Docker is optional.** Six code benchmarks — HumanEval, HumanEval+, BigCodeBench (both subsets), LiveCodeBench, and Aider Polyglot — run in the `benchmax-sandbox` container (BigCodeBench uses network access to match the official harness). Aider Polyglot (Native) also needs Docker, with its own `benchmax-aider-bench` image. The other 29 run with zero setup. Build the sandbox image once from **Connection → Build Docker Image** (Docker Desktop required). LiveBench's coding slice and CRUXEval's input tasks use Docker when it is available and skip cleanly when it is not.

---

## The Benchmark Suite

36 benchmarks · 42,797 samples · 10 categories.

| Category | Benchmarks | Samples |
|---|---:|---:|
| Knowledge | 4 | 15,242 |
| Reasoning | 5 | 12,499 |
| Tool-Use | 4 | 5,011 |
| Coding | 9 | 3,941 |
| Composite | 4 | 1,886 |
| Long-Context | 3 | 1,567 |
| Vision | 1 | 1,200 |
| Instruction | 2 | 841 |
| Safety | 2 | 600 |
| Speed | 2 | 10 |
| **Total** | **36** | **42,797** |

Highlights include MMLU-Pro (12,032 questions), HellaSWAG (10,042), BFCL (4,696 function calls), Long Context Memory (1,542), CRUXEval (1,600), LiveBench (1,436), ARC-Challenge (1,172), BigCodeBench (1,140 + 148 hard), ZebraLogic (1,000), TruthfulQA (817), IFEval (541), XSTest (450), IFBench (300), Aider Polyglot (225), Aider Polyglot (Native) (225), LiveCodeBench v6 slice (175 problems, Jan–Apr 2025), GAIA (165), HumanEval (164), Tau3-Airline (50).

Quick Test mode loads a small mini dataset for every benchmark, so you can validate a model or a pipeline in minutes. Three full datasets are downloaded on demand rather than bundled — MMMU-Pro images, LiveCodeBench and Long Context Memory — and install from **Connection → Datasets**.

Samples that cannot be graded — Docker unavailable, no upstream test suite, or a runtime-generated skip — are recorded as **skipped** and excluded from accuracy, token averages, and the leaderboard. Only graded samples count.

Full list with sample counts, scoring methods, and license notes: **[docs/BENCHMARKS.md](docs/BENCHMARKS.md)**.

---

## The App

| Tab | What it does |
|---|---|
| **Connection** | Provider presets, endpoint config, model list, Docker status, dataset installer |
| **Run Benchmark** | One composer: pick models and benchmarks; one model × one benchmark runs directly, more benchmarks become a batch, more models become a load → run → unload queue. Live progress, ETA, accuracy, TPS, TTFT, token stats |
| **Hardware** | Real-time CPU / RAM / GPU / VRAM gauges, pausable |
| **History & Results** | Run list + detail pane, answer diffs, per-run telemetry, charts, exports, retries |
| **Leaderboard** | Local rankings and comparison |
| **Settings** | Run defaults, resilience, themes, polling intervals, LAN access, MCP, webhooks, custom benchmarks, storage locations, data maintenance, data import/export |

### Automation

- **CLI** — 63 commands covering the whole API, with `--json` and `--wait` for scripts.
  ```powershell
  py cli.py run --model qwen3.5-0.8b --benchmark HumanEval --quick-test --wait
  ```
- **MCP** — 31 tools for Claude, OpenCode, Cursor, and VS Code; register with `py cli.py install-mcp`.
- **REST API** — 92 handlers across 78 paths (90 in `backend/api.py` plus health and shutdown), mirrored under `/api/v1/*`, with Swagger UI at `/docs`.
- **Webhooks** — subscribe to run events (completion, progress, start/pause/resume/halt/cancel/queue) and get a background POST when they fire.

Details: **[docs/API.md](docs/API.md)** and **[docs/AGENT_GUIDE.md](docs/AGENT_GUIDE.md)**.

---

## Architecture

```text
Browser (React 19 + TypeScript)
        │
        ▼
FastAPI single process @ :8000
        ├── SQLite (WAL): runs, results, per-run telemetry
        ├── LM Studio / any OpenAI-compatible API (streaming SSE)
        └── Docker benchmax-sandbox (6 code benchmarks, optional)
```

No worker processes, no message queue, no cloud dependency. The server serves the built SPA and the API on one port. The sandbox runs with `--cap-drop ALL --network none --security-opt no-new-privileges` by default; the exceptions are Aider Polyglot's three crates.io samples (host pinned to loopback), BigCodeBench (network access, matching the official harness) and Aider Polyglot (Native) (bridge networking to reach LM Studio).

A deeper map — module boundaries, run lifecycle, invariants, and sharp edges — is in **[docs/PROJECT_MAP.md](docs/PROJECT_MAP.md)**.

---

## Development

```powershell
# Backend (1,568 tests across 90 files)
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m pytest -q -m docker      # Docker-graded tests skip without benchmax-sandbox
.venv\Scripts\ruff check .

# Frontend (252 tests across 37 files)
cd frontend
npm test
npx tsc --noEmit
npm run build
```

The backend suite uses temporary databases and never touches `records/benchmax.db`. Docker-marked tests skip automatically when the `benchmax-sandbox` image is missing. Test counts are refreshed on each release; when docs and the tree disagree, the tree wins.

---

## Docs

| Doc | Contents |
|---|---|
| [docs/PROJECT_MAP.md](docs/PROJECT_MAP.md) | Visual architecture map — diagrams, module map, invariants |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | Every benchmark: categories, sample counts, scoring, skips |
| [docs/API.md](docs/API.md) | REST endpoints, request schemas, CLI reference |
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | Requirements, environment variables, Docker setup |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Common errors and fixes |
| [docs/AGENT_GUIDE.md](docs/AGENT_GUIDE.md) | CLI workflows for AI agents |

---

## License

Copyright (C) 2026 [Rando](https://github.com/7amzaRando) — **GNU AGPL v3** (see [LICENSE](LICENSE)). A commercial license is available on request; sponsorship and commercial inquiries via GitHub.

Third-party notices and vendored-component attributions are in [NOTICE.md](NOTICE.md).
