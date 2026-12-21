# BenchMax

**Local-first LLM benchmarking - 39 benchmarks, 43,521 samples, one dashboard.**

Works with LM Studio, Ollama, OpenAI, and any OpenAI-compatible endpoint.

**[Official Site](https://7amzarando.github.io/BenchMax/)** · **[Docs](https://7amzarando.github.io/BenchMax/docs/)** · **[Releases](https://github.com/7amzaRando/BenchMax/releases)** · **[Issues](https://github.com/7amzaRando/BenchMax/issues)**

[![Python 3.11](https://img.shields.io/badge/Python_3.11-3776AB?style=flat&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React 19](https://img.shields.io/badge/React_19-61DAFB?style=flat&logo=react&logoColor=black)](https://react.dev/)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](LICENSE)
[![CI](https://github.com/7amzaRando/BenchMax/actions/workflows/ci.yml/badge.svg)](https://github.com/7amzaRando/BenchMax/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/7amzaRando/BenchMax)](https://github.com/7amzaRando/BenchMax/releases)

---

## What is BenchMax

BenchMax is a self-hosted benchmarking dashboard for large language models. Point it at a local
runtime or any OpenAI-compatible endpoint, pick one or more benchmarks, and press Start. Each
question streams from the model, is graded on your machine, and lands in SQLite together with its
latency, token counts and hardware telemetry - so you can compare models, benchmarks and runs
from one place.

There is no cloud account and no API key for the app itself. The FastAPI server serves both the
React UI and the REST API on a single port, and code-graded benchmarks execute inside a hardened
Docker sandbox.

### Why BenchMax

- **A full eval suite, not a demo.** 39 benchmarks and 43,521 samples across code, math,
  reasoning, knowledge, instruction following, tool calling, safety, vision, long context and
  agentic tasks.
- **Everything stays local.** Runs, answers, diffs, token counts and hardware telemetry live in
  SQLite.
- **Latency is measured; token counts are estimated.** TTFT and elapsed time come from the live
  stream. When a provider reports only a total token count (or none), the thinking/answer split
  and tokens/sec fall back to a ratio-based or ~4-chars-per-token estimate - fine for
  comparisons, not billing.
- **Built for comparing models.** Batch queues, multi-model load/unload queues, pause/resume
  from the exact sample, in-place retries, head-to-head charts and exports.
- **Agent-ready.** A <!-- BEGIN GENERATED:cli-count -->65<!-- END GENERATED:cli-count --> CLI, a 31-tool MCP server, a REST API and run-event webhooks.
- **Extensible.** Drop a JSON benchmark into Settings and run it with the same scorers - no
  Python and no rebuild.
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

Requires **Python 3.11** and **Node.js 22+** (Node is only needed for the one-time frontend
build). The dependency lock is compiled for Python 3.11.

```bash
git clone https://github.com/7amzaRando/BenchMax.git
cd BenchMax
python -m venv .venv
```

Install with the interpreter from the venv you just created:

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

Open **http://localhost:8000**, connect to your provider (LM Studio, Ollama, OpenAI, OpenRouter,
Groq, DeepSeek, AIMLAPI or SiliconFlow), pick a benchmark and press **Start**.

Prefer a standalone app? `.\build.bat` produces `dist\BenchMax.exe` (no Python needed). Every
version tag (`vX.Y.Z`) also builds one on GitHub Actions and attaches it to the release.

**Docker is optional.** Seven benchmarks require Docker: HumanEval, HumanEval+, BigCodeBench
(both subsets), LiveCodeBench and Aider Polyglot run in the `benchmax-sandbox` container
(BigCodeBench reaches the public internet through a filtering egress proxy that blocks the host
and LAN, matching the official harness), and Aider Polyglot (Native) runs in its own
`benchmax-aider-bench` image. The other 32 run with zero setup. Build the sandbox image once from
**Connection → Build Docker Image** (Docker Desktop required). LiveBench's coding slice and
CRUXEval's input tasks use Docker when it is available and skip cleanly when it is not.

---

## Benchmark Suite

<!-- BEGIN GENERATED:readme-suite -->39 benchmarks · 43,521 samples · 10 categories.

| Category | Benchmarks | Samples |
|---|---:|---:|
| Knowledge | 5 | 15,416 |
| Reasoning | 6 | 12,539 |
| Tool-Use | 4 | 5,011 |
| Coding | 9 | 3,941 |
| Composite | 4 | 1,886 |
| Vision | 2 | 1,710 |
| Long-Context | 3 | 1,567 |
| Instruction | 2 | 841 |
| Safety | 2 | 600 |
| Speed | 2 | 10 |
| **Total** | **39** | **43,521** |<!-- END GENERATED:readme-suite -->

Highlights include MMLU-Pro (12,032 questions), HellaSWAG (10,042), BFCL (4,696 function
calls), Long Context Memory (1,542), CRUXEval (1,600), LiveBench (1,436), ARC-Challenge (1,172),
BigCodeBench (1,140 + 148 hard), ZebraLogic (1,000), TruthfulQA (817), IFEval (541), XSTest
(450), IFBench (300), Aider Polyglot (225), Aider Polyglot (Native) (225), LiveCodeBench v6
slice (175 problems, Jan–Apr 2025), GAIA (165), HumanEval (164), Tau3-Airline (50).

Quick Test mode loads a small mini dataset for every benchmark, so you can validate a model or a
pipeline in minutes. Three full datasets are downloaded on demand rather than bundled -
MMMU-Pro images, LiveCodeBench and Long Context Memory - and install from
**Connection → Datasets**.

Samples that cannot be graded - Docker unavailable, no upstream test suite, or a
runtime-generated skip - are recorded as **skipped** and excluded from accuracy, token averages
and the leaderboard. Only graded samples count.

Full list with sample counts, scoring methods and license notes: **[docs/BENCHMARKS.md](docs/BENCHMARKS.md)**.

---

## Using the App

| Tab | What it does |
|---|---|
| **Connection** | Provider presets, endpoint config, model list, Docker status, dataset installer |
| **Run Benchmark** | One composer: pick models and benchmarks; one model × one benchmark runs directly, more benchmarks become a batch, more models become a load → run → unload queue. Live progress, ETA, accuracy, TPS, TTFT, token stats |
| **Hardware** | Real-time CPU / RAM / GPU / VRAM gauges, pausable |
| **History & Results** | Run list + detail pane, answer diffs, per-run telemetry, charts, exports, retries |
| **Leaderboard** | Local rankings and comparison |
| **Settings** | Run defaults, resilience, themes, polling intervals, LAN access, MCP, webhooks, custom benchmarks, storage locations, data maintenance, data import/export |

### Automation

- **CLI** - <!-- BEGIN GENERATED:cli-count -->65<!-- END GENERATED:cli-count --> commands covering the whole API, with `--json` and `--wait` for scripts.
  ```powershell
  py cli.py run --model qwen3.5-0.8b --benchmark HumanEval --quick-test --wait
  ```
- **MCP** - 31 tools for Claude, OpenCode, Cursor and VS Code; register with
  `py cli.py install-mcp`.
- **REST API** - <!-- BEGIN GENERATED:api-handlers-total -->92<!-- END GENERATED:api-handlers-total --> handlers across <!-- BEGIN GENERATED:api-paths-total -->78<!-- END GENERATED:api-paths-total --> paths (<!-- BEGIN GENERATED:api-handlers -->90<!-- END GENERATED:api-handlers --> in `backend/api.py` plus health and shutdown),
  mirrored under `/api/v1/*`, with Swagger UI at `/docs`.
- **Webhooks** - subscribe to run events (completion, progress, start/pause/resume/halt/cancel/queue)
  and get a background POST when they fire.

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

No worker processes, no message queue, no cloud dependency. The server serves the built SPA and
the API on one port. The sandbox runs with `--cap-drop ALL --network none
--security-opt no-new-privileges` by default. BigCodeBench gets public-internet egress only
through a filtering proxy on an internal Docker network (host/LAN/metadata denied); Aider
Polyglot (Native) uses an internal network plus a sidecar that forwards solely to the configured
model endpoint; Aider Polyglot's three crates.io Rust samples get the same public-only
proxy for their dependency downloads. No benchmark container gets a route to the host or LAN.

A deeper map - module boundaries, run lifecycle, invariants and sharp edges - is in
**[docs/PROJECT_MAP.md](docs/PROJECT_MAP.md)**.

---

## Development

```powershell
# Backend (1,785 tests across 95 files)
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m pytest -q -m docker      # Docker-graded tests skip without benchmax-sandbox
.venv\Scripts\ruff check .

# Frontend (307 tests across 44 files)
cd frontend
npm test
npx tsc --noEmit
npm run build
```

The backend suite uses temporary databases and never touches `records/benchmax.db`. Docker-marked
tests skip automatically when the `benchmax-sandbox` image is missing. Test counts are refreshed
on each release; when docs and the tree disagree, the tree wins.

---

## Docs

| Doc | Contents |
|---|---|
| [docs/PROJECT_MAP.md](docs/PROJECT_MAP.md) | Visual architecture map - diagrams, module map, invariants |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | Every benchmark: categories, sample counts, scoring, skips |
| [docs/API.md](docs/API.md) | REST endpoints, request schemas, CLI reference |
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | Requirements, environment variables, Docker setup |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Common errors and fixes |
| [docs/AGENT_GUIDE.md](docs/AGENT_GUIDE.md) | CLI workflows for AI agents |

---

## License

Copyright (C) 2026 [Rando](https://github.com/7amzaRando) - **GNU AGPL v3** (see [LICENSE](LICENSE)).
A commercial license is available on request; sponsorship and commercial inquiries via GitHub.

Third-party notices and vendored-component attributions are in [NOTICE.md](NOTICE.md).
