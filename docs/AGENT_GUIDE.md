# BenchMax Agent Guide

> Drop this file to any local AI agent to teach it how to run LLM benchmarks via CLI.

## Quick Start

```bash
# 1. Start the server (if not already running)
py cli.py serve

# 2. Connect to LM Studio
py cli.py connect --url http://127.0.0.1:1234

# 3. Run a benchmark (full dataset by default)
py cli.py run --model MODEL_NAME --benchmark BENCHMARK_NAME --wait

# 4. Get results
py cli.py results --run-id 1 --json
```

**Global flags (apply to every command — can go before or after the subcommand):**
- `--json` — output raw JSON (machine-readable, for scripting)
- `--verbose` — show HTTP requests on stderr (debugging)
- `--yes` — skip confirmation prompts (for destructive commands)
- `--server URL` — override server URL (default: `$BENCHMAX_URL` or `http://127.0.0.1:8000`)

**Note:** Use `py` on Windows, `python3` on Linux/Mac. Or use `.venv\Scripts\python` from the project root.

---

## All Commands

### Server

| Command | What it does | Example |
|---------|-------------|---------|
| `health` | Check server is running | `py cli.py health` |
| `serve` | Start BenchMax server | `py cli.py serve --port 8000` |
| `set-password` | Set the LAN login password (server machine only) | `py cli.py set-password` |
| `shutdown` | Stop the server | `py cli.py shutdown` |
| `version` | Show CLI version | `py cli.py version` |
| `update-check` | Check GitHub releases for a newer BenchMax | `py cli.py update-check --refresh` |
| `install-mcp` | Register BenchMax MCP in app configs | `py cli.py install-mcp --client all` |
| `provider` | Show the saved default provider endpoint | `py cli.py provider` |
| `provider-set` | Set the default provider endpoint | `py cli.py provider-set --url http://127.0.0.1:1234/v1` |
| `provider-health` | Check the LLM backend is serving | `py cli.py provider-health` |
| `models` | List loaded models (default or `--api-url`) | `py cli.py models` |
| `webhook-add` | Notify a URL when run events fire | `py cli.py webhook-add --url https://agent.example.com/hook` |
| `webhooks` | List webhooks | `py cli.py webhooks` |
| `webhook-events` | List subscribable run events | `py cli.py webhook-events` |
| `webhook-events-set` | Update a webhook's subscriptions | `py cli.py webhook-events-set --id abc123 --events run.completed,run.progress` |
| `webhook-delete` | Delete a webhook | `py cli.py webhook-delete --id abc123` |

### Connection

| Command | What it does | Example |
|---------|-------------|---------|
| `connect` | Connect to LM Studio | `py cli.py connect --url http://127.0.0.1:1234` |
| `connect` | Connect to OpenAI | `py cli.py connect --url https://api.openai.com/v1 --api-key sk-...` |
| `models` | List loaded models | `py cli.py models` |

### List Resources

| Command | What it does | Example |
|---------|-------------|---------|
| `benchmarks` | List all 39 benchmarks | `py cli.py benchmarks` |
| `datasets` | Show install status | `py cli.py datasets` |

### Run a Benchmark

| Command | What it does | Example |
|---------|-------------|---------|
| `run` | Single benchmark | `py cli.py run --model deepseek-r1 --benchmark HumanEval --wait` |
| `run` | Quick test (5 samples) | `py cli.py run --model gpt-4o --benchmark MMLU-Pro --quick-test --wait` |
| `run` | Custom params | `py cli.py run --model llama-3 --benchmark IFEval --temperature 0.7 --max-tokens 4096 --wait` |

**Run options:**
- `--model` (required) — model name or ID
- `--benchmark` (required) — benchmark name (see `benchmarks`)
- `--full` — use full dataset (default, same as omitting both flags)
- `--quick-test` — use 5-sample mini dataset (fast validation)
- `--temperature` — sampling temperature (float)
- `--max-tokens` — max output tokens (default: 2048)
- `--system-prompt` — custom system prompt
- `--notes` — run notes saved with the run (e.g. `"KV cache: Q8_0 · Batch size: 512"`; also on `batch`/`model-queue`/`resume`)
- `--api-url` / `--api-key` — override connection for this run
- `--no-repetition-detection` — disable anti-loop
- `--wait` — block until done

### Batch (One Model, Multiple Benchmarks)

```bash
py cli.py batch --model deepseek-r1 --benchmarks HumanEval MMLU-Pro AIME --wait
py cli.py batch-status --batch-id UUID   # check batch status
```

### Model Queue (Multiple Models x Benchmarks)

```bash
py cli.py model-queue --models model-a model-b --benchmarks HumanEval MMLU-Pro --wait
py cli.py model-queue-halt    # stop the queue
py cli.py model-queue-skip    # skip current model
py cli.py model-queue-resume  # resume a paused queue
py cli.py model-queue-active  # check progress
```

### Run Control

| Command | What it does | Example |
|---------|-------------|---------|
| `status` | Check progress | `py cli.py status --run-id 1` |
| `status --wait` | Block until done | `py cli.py status --run-id 1 --wait` |
| `pause` | Pause | `py cli.py pause --run-id 1` |
| `resume --run-id N` | Resume a run (starts now if idle, otherwise starts one at a time as runs finish) | `py cli.py resume --run-id 1` |
| `resume-queue` | Show runs queued to start (FIFO) | `py cli.py resume-queue` |
| `cancel-resume --run-id N` | Cancel a queued run (never starts) | `py cli.py cancel-resume --run-id 1` |
| `queue-move --run-id N --direction up\|down` | Move a queued run in the queue | `py cli.py queue-move --run-id 1 --direction up` |
| `halt` | Stop permanently | `py cli.py halt --run-id 1` |
| `retry-failed` | Re-run only the failed samples of a finished run in place — the same run is re-opened for just the failures, no child run (409 on an active run, no failures for the selection, an unknown failure type, or NIAHS/RULER) | `py cli.py retry-failed --run-id 1 --wait` (select buckets with `--failure-type TYPE` / `--failure-types "TYPE,TYPE"`; `--only-skipped` is the legacy Docker-skip shortcut; `--max-completion-tokens N` overrides the generation budget for this pass; `--api-url`/`--api-key` for cloud-backed parents — keys are never persisted) |
| `rescore-preview --run-id N` | Check whether a finished run can be re-graded with current scorers (no model calls) | `py cli.py rescore-preview --run-id 1` |
| `rescore --run-id N` | Re-grade stored responses with current scorers (no model calls); sandbox benchmarks replay stored code in Docker | `py cli.py rescore --run-id 1 --dry-run` (`--max-samples N`; `--include-skipped` also grades Docker-unavailable skips) |
| `poll` | Live telemetry | `py cli.py poll --run-id 1` |

#### Retry by failure type

`retry-failed` can target one or more failure buckets instead of every failed sample. Classification is single-source (`backend/ops/failures.py`) and shared with the run-details breakdown. Valid buckets: `repetition`, `skipped`, `no_answer`, `extraction`, `execution`, `wrong_answer`, `other`. `skipped` covers Docker-unavailable samples (marked skips **or** historical rows whose error message names the Docker daemon/image). A row belongs to exactly one bucket; precedence is repetition → skipped → no_answer → extraction → execution → wrong_answer → other.

```powershell
py cli.py retry-failed --run-id 7 --failure-type repetition --failure-type skipped --wait
py cli.py retry-failed --run-id 7 --failure-types "repetition,skipped" --wait   # same selection, comma form
py cli.py retry-failed --run-id 7 --failure-type no_answer --max-completion-tokens 16384 --wait  # more room for truncated thinking
```

The same selection is available over REST (`POST /api/run/{id}/retry-failed` with `{"failure_types": [...]}`; `only_skipped: true` is the legacy equivalent of `["skipped"]`) and via MCP (`retry_failed_samples(run_id=..., failure_types=[...])`). An unknown bucket returns HTTP 409 with the valid list and makes no changes. Before retrying, inspect `GET /api/runs/{id}` — it includes `failure_breakdown` (per-bucket counts) and `failure_total`; the MCP equivalent is `get_results(run_id=...)`.

### Results & History

| Command | What it does | Example |
|---------|-------------|---------|
| `results` | Full results | `py cli.py results --run-id 1` |
| `results --json` | Machine-readable | `py cli.py results --run-id 1 --json` |
| `history` | All past runs | `py cli.py history` |
| `history --limit 10` | Last 10 runs | `py cli.py history --limit 10` |
| `history --model X` | Filter by model | `py cli.py history --model deepseek` |
| `history --benchmark X` | Filter by benchmark | `py cli.py history --benchmark HumanEval` |
| `history --status X` | Filter by status | `py cli.py history --status COMPLETED` |
| `diff` | Answer comparison | `py cli.py diff --run-id 1 --task-id HumanEval/0` |
| `comparison` | Compare runs | `py cli.py comparison --run-ids 1,2,3` |
| `sample-meta` | Full stored metadata for one sample | `py cli.py sample-meta --run-id 1 --sample-id 42` |

### Export

```bash
py cli.py export --run-id 1 --format CSV -o results.csv
py cli.py export --run-id 1 --format JSON -o results.json
py cli.py export-batch --batch-id UUID -o batch.csv
py cli.py export-history -o all.csv
py cli.py export-selected --run-ids 1,2 -o selected.csv
```

### Leaderboard

```bash
py cli.py leaderboard
py cli.py leaderboard-delete --run-id 1           # --yes to skip prompt
py cli.py leaderboard-clear                        # --yes to skip prompt
```

### Datasets

```bash
py cli.py install-dataset HumanEval
py cli.py install-all
py cli.py hf-token --token hf_...
py cli.py build-docker   # sandbox image for the 6 code benchmarks
                        # (native Aider: python scripts/aider_native.py build)
py cli.py docker-status  # Docker daemon/image availability probe
```

### Maintenance & schedules

```bash
py cli.py maintenance-overview                                  # read-only storage footprint
py cli.py maintenance --action prune_exports --keep 20          # preview (default)
py cli.py maintenance --action prune_exports --keep 20 --confirm
py cli.py maintenance --action vacuum --confirm                  # refused (409) while a run is active

py cli.py schedules
py cli.py schedule-add --model qwen3.5-0.8b --benchmark HumanEval --cron "0 3 * * *" --tz UTC
py cli.py schedule-get --id 1
py cli.py schedule-update --id 1 --enabled false
py cli.py schedule-run --id 1
py cli.py schedule-delete --id 1
```

### System

```bash
py cli.py telemetry    # CPU/RAM/GPU stats
```

---

## Available Benchmarks

| Name | Category | Questions |
|------|----------|-----------|
| `HumanEval` | Coding | 164 |
| `HumanEval+` | Coding (expanded tests) | 164 |
| `MMLU-Pro` | Knowledge MCQ | 12,032 |
| `IFEval` | Instruction Following | 541 |
| `IfBench` | Instruction Following | 300 |
| `AIME` | Math (AIME 2026 I & II) | 30 |
| `ZebraLogic` | Logic-Grid Puzzles | 1,000 |
| `BigCodeBench` | Coding | 1,140 |
| `BigCodeBench-Hard` | Coding (hard) | 148 |
| `BFCL` | Function Calling | 4,696 |
| `UncensorBench` | Safety & Refusal | 150 |
| `XSTest` | Over-Refusal | 450 |
| `CRUXEval` | Code Execution Reasoning | 1,600 (800 output + 800 input; input tasks need Docker) |
| `Aider Polyglot` | Code Editing (6 langs) | 225 |
| `Aider Polyglot (Native)` | Code Editing via upstream Aider harness | 225 |
| `MMMU-Pro` | Multimodal Vision | 1,200 |
| `LiveBench` | Meta-Benchmark | 1,436 |
| `LiveCodeBench` | Live Code Gen (v6 slice, Jan–Apr 2025) | 175 (not the 1,055-problem `release_v6`) |
| `BenchMax Personal` | Composite Score | 100 |
| `BenchMax Lite` | All-Round | 50 |
| `BenchMax Code` | Coding MCQ | 100 |
| `BenchMax Reason` | Reasoning | 100 |
| `Writing Speed Test` | Writing Speed | 5 |
| `Coding Speed Test` | Code Gen Speed | 5 |
| `BenchMax Tectonic` | 5 Categories | 300 |
| `TruthfulQA` | Truthfulness | 817 |
| `HellaSWAG` | Commonsense Reasoning | 10,042 |
| `WinoGrande` | Coreference Resolution | 1,267 |
| `ARC-Challenge` | Science Reasoning | 1,172 |
| `CommonSenseQA` | Commonsense QA | 1,221 |
| `Long Context Memory` | Memory Recall | 1,542 |
| `NIAHS` | Needle-in-Haystack | 3 (5 depths each) |
| `RULER` | Long-Context Synthetic | 22 (2 reps x 11 tasks; quick test 11; context length via the slider) |
| `GAIA` | Multi-Step Reasoning | ~165 |
| `Tau3-Airline` | Agentic Tool Use | 50 |
| `BenchMax ToolCall` | Tool Use | 100 |
| `Epoch Chess Puzzles` | Chess Reasoning | 100 |
| `MAST SCT` | Clinical Reasoning (Script Concordance) | 174 |
| `OSWorld-G` | GUI Grounding (vision) | 510 |

---

## Agent Workflows

### Benchmark a new model
```bash
py cli.py connect --url http://127.0.0.1:1234
py cli.py run --model MODEL --benchmark HumanEval --wait --json
py cli.py run --model MODEL --benchmark MMLU-Pro --wait --json
py cli.py run --model MODEL --benchmark IFEval --wait --json
py cli.py leaderboard --json
```

### Compare two models
```bash
py cli.py run --model MODEL_A --benchmark HumanEval --wait
py cli.py run --model MODEL_B --benchmark HumanEval --wait
py cli.py comparison --run-ids 1,2
```

### Quick validation (5 samples each)
```bash
py cli.py batch --model deepseek-r1 --benchmarks HumanEval MMLU-Pro IFEval --quick-test --wait
```

### Full benchmark suite
```bash
py cli.py batch --model deepseek-r1 --benchmarks HumanEval MMLU-Pro IFEval AIME BigCodeBench --wait
```

### Export for analysis
```bash
py cli.py export --run-id 1 --format CSV -o model_results.csv
py cli.py export-history --format JSON -o full_history.json
```

### Unattended agent loop (no polling)
```bash
py cli.py provider-set --url http://127.0.0.1:1234/v1   # once: validate + save default
py cli.py provider-health                                # backend up before burning a run?
py cli.py webhook-add --url https://my-agent.example.com/benchmax-hook
py cli.py run --model MODEL --benchmark HumanEval        # returns immediately; hook fires on COMPLETED/FAILED/HALTED
```

---

## JSON Output

Every command supports `--json`. Use this for programmatic parsing.

**Status fields:** `COMPLETED`, `FAILED`, `HALTED` (terminal). `PENDING`, `RUNNING`, `PAUSED` (in-progress).

**Run status example:**
```json
{
  "run_id": 1,
  "model_name": "deepseek-r1",
  "benchmark_name": "HumanEval",
  "status": "COMPLETED",
  "accuracy": 85.37,
  "avg_tps": 42.1,
  "avg_ttft": 0.23,
  "total_tokens": 128000
}
```

---

## Supported Providers

| Provider | URL | API Key? |
|----------|-----|----------|
| LM Studio | `http://127.0.0.1:1234/v1` | No |
| Ollama | `http://127.0.0.1:11434/v1` | No |
| OpenAI | `https://api.openai.com/v1` | Yes |
| OpenRouter | `https://openrouter.ai/api/v1` | Yes |
| Groq | `https://api.groq.com/openai/v1` | Yes |
| DeepSeek | `https://api.deepseek.com/v1` | Yes |
| AIMLAPI | `https://api.aimlapi.com/v1` | Yes |
| SiliconFlow | `https://api.siliconflow.cn/v1` | Yes |

---

## Tips

1. Start with `py cli.py health` to verify server is up
2. Use `--quick-test` for fast validation, omit it (or use `--full`) for real benchmarks
3. Use `--wait` on run/batch/model-queue to block until done (agent-friendly)
4. `--json` works anywhere: `py cli.py --json run ...` or `py cli.py run --json ...`
5. Use `--verbose` to see HTTP requests when debugging connection issues
6. Use `--yes` on destructive commands (leaderboard-clear, leaderboard-delete) to skip prompts
7. Filter history: `py cli.py history --model deepseek --status COMPLETED --limit 20`
8. Check `py cli.py status --run-id N` if a run seems stuck
9. Use `pause`/`resume` to manage long runs without losing progress
10. Export to CSV for spreadsheets, JSON for code
11. The six code benchmarks (HumanEval, HumanEval+, BigCodeBench ×2, LiveCodeBench, Aider Polyglot) are Docker-only (`benchmax-sandbox`) and error clearly if Docker is unavailable — check `GET /api/docker/status` and build with `py cli.py build-docker`. Aider Polyglot (Native) needs Docker too, with its own `benchmax-aider-bench` image (`python scripts/aider_native.py build`); it runs on an internal network with a sidecar forwarding only to the model endpoint. BigCodeBench grades with public-internet access through a filtering egress proxy (LAN/host/metadata denied), matching the official harness. Since 2026-12-08 a Docker-only run **aborts** instead of grinding through skip-only samples: at start if the sandbox is unusable, or mid-run when samples start coming back `docker_unavailable`. The run ends `FAILED` with `termination_reason=docker_unavailable`; a batch skips its next Docker-only sibling and keeps running non-Docker benchmarks, and the UI shows a dismissible popup. The *mixed* benchmarks differ: CRUXEval's input-generation tasks and LiveBench's coding questions **skip with a warning** when the sandbox is down (LiveBench coding also skips unconditionally — it ships no upstream tests); they are recorded as skips, not failures. After Docker is back, re-grade stored answers with `py cli.py rescore --run-id N --include-skipped` (no model calls) or re-run the skipped samples with `retry-failed --only-skipped`.
12. Aider Polyglot grades all 6 languages in the Docker sandbox with **network off** (`--network none`) - no separate runtime download. The 3 Rust samples whose `Cargo.toml` needs crates.io (`gigasecond`, `grep`, `simple-cipher`) get public-internet egress only through the filtering proxy; all 225 samples are graded, and no container gets a route to the host or LAN. Aider Polyglot (Native) is different: it runs upstream Aider's harness on an internal Docker network with a sidecar forwarding only to the configured model endpoint.
13. Benchmark runs never overlap — a start (single/batch/model queue from the Run tab, retry, or resume) while something is active is queued FIFO and auto-starts when the active run finishes; the multi-model queue waits for idle before loading its first model; `py cli.py resume-queue` lists the queue, `queue-move` reorders it (↑/↓ buttons in the History tab strip), `cancel-resume` removes an entry; pause/halt/resume on a missing run is 404, on a wrong-state run is 409
14. Same API under `/api/v1/*` (e.g. `GET /api/v1/poll`); bulk delete via `DELETE /api/runs?run_ids=1,2` (the `/api/leaderboard` delete paths are deprecated aliases)
15. Unattended quality loop: `py cli.py run ... --wait` then `py cli.py retry-failed --run-id N --wait` — only the failed samples re-run, scored back into the same run; run status exposes `effective_accuracy`/`retry_count` for the run (merged chain for legacy child runs; runtime-generated benchmarks like NIAHS and RULER refuse retries with 409)
