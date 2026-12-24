# BenchMax REST API

<!-- BEGIN GENERATED:api-counts -->94 route handlers under `/api/` - 92 in `backend/api.py` plus `GET /api/health` and `POST /api/shutdown` in `backend/main.py` (80 unique paths). Interactive docs (Swagger UI) at **http://localhost:8000/docs** when the server is running. MCP lives at `POST /mcp` (Streamable HTTP, outside the `/api` router).<!-- END GENERATED:api-counts -->

**Versioning:** `/api/*` is the live, stable surface where new endpoints appear. `/api/v1/*` is a **frozen snapshot** of the route list taken when the server starts (`api.py` copies the router's routes at import time), so it keeps serving exactly what v1 clients pinned - e.g. `GET /api/v1/poll` - and a newly added endpoint is only under `/api`, never silently in v1. Both prefixes share the same route objects, so a fix to an existing handler applies to both. Breaking changes go under `/api/v2`.

## Core Endpoints

| Method | Endpoint | Description | Request Body | Response |
|--------|----------|-------------|--------------|----------|
| `POST` | `/api/connect` | Connect to API provider | `{api_url, api_key?}` | `{status, models, choices, selected, metadata}` |
| `POST` | `/api/run/start` | Start a benchmark run (HTTP 201; queued automatically if anything is already running — one run at a time) | `RunRequest` (see below) | `{run_id, message}` |
| `POST` | `/api/batch/start` | Start batch (1 model, N benchmarks) (HTTP 201; queues if anything is running) | `BatchRequest` | `{run_id, batch_id, message, summary}` |
| `POST` | `/api/model-queue/start` | Start model queue (N models × M benchmarks) (HTTP 201; HTTP 409 if one is already running) | `ModelQueueRequest` | `{queue_id, message}` |
| `GET` | `/api/model-queue/active` | Get active model queue status | — | `{queue_id, models, current_model_index, ...}` |
| `POST` | `/api/model-queue/halt` | Halt the active model queue | — | `{status}` |
| `POST` | `/api/model-queue/skip` | Skip current model in queue | — | `{status}` |
| `POST` | `/api/model-queue/resume` | Resume a paused model queue | — | `{status}` |
| `GET` | `/api/run/{id}/status` | Live run status | — | `{run_id, status, accuracy, avg_tps, ...}` |
| `GET` | `/api/poll` | Combined telemetry + progress | `?active_run_id=N` | `{telemetry, run_progress, batch_progress, live_turn, active_runs, resume_queue, docker_notice}` |
| `GET` | `/api/poll/stream` | Same as `/poll` as SSE stream (3s heartbeat) | `?active_run_id=N` | `text/event-stream` |
| `POST` | `/api/run/{id}/pause` | Pause a run | — | `{status}` |
| `POST` | `/api/run/{id}/resume` | Resume a run — starts immediately only when idle, otherwise queued FIFO and started when the active run finishes | `ResumeRequest` | `{status}` |
| `GET` | `/api/resume-queue` | List queued runs (FIFO — fresh runs + resumes): `{queue: [{run_id, model_name, benchmark_name, batch_id, position}]}` | — | `{queue}` |
| `POST` | `/api/run/{id}/cancel-resume` | Cancel a queued run (never auto-starts; restores a visible, resumable status — PAUSED if it never started) | — | `{status}` (404 missing, 409 not queued) |
| `POST` | `/api/resume-queue/{id}/move` | Move a queued run up/down in the FIFO queue | `{direction: "up" \| "down"}` | `{status}` (409 not queued / at edge) |
| `POST` | `/api/run/{id}/halt` | Halt a run (resumable later via resume) | — | `{status}` |
| `POST` | `/api/run/{id}/retry-failed` | Re-run only the failed samples of the run itself, in place (HTTP 201; 409 wrong state / no failures / unknown failure type / runtime-generated benchmark) | Optional `{api_url, api_key, only_skipped?, failure_types?, max_completion_tokens?}` (see below) | `{run_id, parent_run_id (null), retried, message}` |
| `GET` | `/api/run/{id}/rescore-preview` | Can this finished run be re-graded with current scorers? (no model calls) | — | `{benchmark, mode, reason, eligible, result_count, empty_count}` |
| `POST` | `/api/run/{id}/rescore` | Re-grade the run's stored responses with current scorers, without calling the model (404 missing; 409 active/unsupported; sandbox benchmarks need Docker) | Optional `{dry_run?, max_samples?, include_skipped?}` | `{run_id, benchmark, mode, dry_run, include_skipped, status, reason, scored, changed, skipped_*, before_correct, after_correct, errors, diffs, scorer_rev}` |
| `GET` | `/api/provider` | Saved default provider endpoint | — | `{url, set}` |
| `POST` | `/api/provider` | Validate + probe + save default endpoint | `{url, api_key?}` (key probe-only) | `{url, reachable, latency_ms, models_loaded}` |
| `GET` | `/api/provider/health` | Backend reachable? (`?api_url=` overrides default) | — | `{reachable, latency_ms, models_loaded, models}` |
| `GET` | `/api/models` | Loaded model IDs (`?api_url=` overrides default) | — | `{url, models}` |
| `POST` | `/api/webhooks` | Register a run-event webhook (HTTP 201) | `{url, events?}` | `{id, url}` |
| `GET` | `/api/webhooks` | List webhooks | — | `{webhooks}` |
| `GET` | `/api/webhooks/events` | List subscribable event types | — | `{events}` |
| `PATCH` | `/api/webhooks/{id}` | Update a webhook's event subscriptions | `{events}` | `{id, events}` |
| `DELETE` | `/api/webhooks/{id}` | Delete a webhook | — | `{status}` |

## RunRequest / BatchRequest / ModelQueueRequest

All three share a `BaseRunParams` base:

```json
{
  "model": "model-name",
  "benchmark": "HumanEval",
  "api_url": "http://127.0.0.1:1234/v1",
  "api_key": "",
  "temperature": 0.0,
  "max_tokens": 2048,
  "system_prompt": "",
  "quick_test": false,
  "disable_repetition_detection": false,
  "context_length": null,
  "stream_timeout": 300,
  "stream_retries": 1,
  "pause_on_no_answer": false
}
```

`stream_timeout` (30–3600s, default 300) is the max silence from the model before a sample is declared stalled; `stream_retries` (0–5, default 1) is how many extra attempts a stalled stream gets. Both are optional — omit them for defaults — and the server clamps out-of-range values. Set them in the app under Settings → Connection resilience (defaults for new runs) or per run in the Run tab's advanced settings.

`pause_on_no_answer` (default false) pauses the run once when at least half of the first samples produced no final answer (a reasoning model burning the whole budget mid-thinking). The warning itself always shows in `GET /api/poll` as `run_progress.reasoning_notice` with the live `no_answer` count; the flag only adds the automatic pause. Raise the token budget, then resume.

`BatchRequest` replaces `benchmark` with `benchmarks: ["HumanEval", "MMLU-Pro"]`.
`ModelQueueRequest` adds `models: ["model-a", "model-b"]`.

Omit `api_url` to use the saved default provider (`POST /api/provider`); omit `api_key` for local backends. Keys are never stored server-side.

### Retry failed samples by failure type

`POST /api/run/{id}/retry-failed` accepts an optional body. `failure_types` narrows the in-place retry to specific failure classes (single-source classification in `backend/ops/failures.py`):

```json
{ "failure_types": ["repetition", "skipped"], "only_skipped": false }
```

| Field | Meaning |
|-------|---------|
| `failure_types` | Optional list of bucket names; omitted/`[]` retries **all** failures. Unknown names → HTTP 409 with the valid list. |
| `only_skipped` | Legacy shortcut equivalent to `failure_types: ["skipped"]` (Docker-unavailable samples). |
| `max_completion_tokens` | Optional one-shot generation budget for this retry pass (e.g. give truncated `no_answer` samples more room). The run's original budget is restored when the pass finalizes; values below 1 → HTTP 400. |

Valid buckets (also the keys of `failure_breakdown` below): `repetition`, `skipped`, `no_answer`, `extraction`, `execution`, `wrong_answer`, `other`. A row maps to exactly one bucket; precedence is fixed (repetition → skipped → no_answer → extraction → execution → wrong_answer → other). `skipped` also matches historical rows whose error message names the Docker daemon/image.

Equivalents: CLI `--failure-type TYPE` (repeatable), `--failure-types "TYPE,TYPE"` or `--max-completion-tokens N`; MCP `retry_failed_samples(run_id, failure_types=[...], max_completion_tokens=N)`.

### Rescore stored responses (no model calls)

`POST /api/run/{id}/rescore` replays each stored response through the benchmark's current grading path. It is a different verb from a retry: a retry re-generates answers, a rescore only re-applies today's scoring rules (or Docker tests for stored code).

| Field | Meaning |
|-------|---------|
| `dry_run` | Report the before/after diff without writing anything. |
| `max_samples` | Grade only the first N stored rows. |
| `include_skipped` | Also re-grade rows that were skipped because Docker was unavailable (their stored answer was never graded). Other skips, repetition and halted rows stay excluded. |

Sandbox-mode benchmarks (HumanEval(+), BigCodeBench(×2), LiveCodeBench, LiveBench, CRUXEval, Aider Polyglot) need a usable `benchmax-sandbox` image; without Docker the endpoint returns `status: "skipped"` with a clear reason instead of failing. CLI: `py cli.py rescore-preview --run-id N` and `py cli.py rescore --run-id N [--dry-run] [--max-samples N] [--include-skipped]`.

## Data & Export

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/runs` | List all runs (`?offset=N&limit=N`, limit capped at 500, `limit=0` = all) |
| `GET` | `/api/runs/{id}` | Full run details + per-sample results (samples paginated via `?sample_offset=N&sample_limit=N`, `sample_limit=0` = all); includes `failure_breakdown` (counts per valid bucket above) and `failure_total` (sum) for the retry-by-type control |
| `DELETE` | `/api/runs?run_ids=1,2` | Delete multiple runs (canonical path; empty/invalid IDs → HTTP 400) |
| `GET` | `/api/runs/{id}/card` | Copy-paste Trusted Card block for a run; the `Config:` line shows the quantization captured at run start (falls back to live LM Studio metadata, then `?`) |
| `GET` | `/api/runs/{id}/telemetry` | Per-run hardware telemetry: sampled CPU/RAM/GPU/VRAM (5s), peak/raw stats + derived metrics (`tokens_per_gb_vram`, `avg_tps_per_gb_vram` — derived, not official). `max_points` 0=raw (cap 20,000), 50-2000, default 600. Old runs → `enabled:true` + empty series, HTTP 200 |
| `GET` | `/api/runs/{id}/diff/{task_id}` | Side-by-side diff for a task |
| `GET` | `/api/runs/{id}/samples/{task_id}` | Full stored detail for one sample |
| `GET` | `/api/runs/{id}/samples/{sample_id}/meta` | Full stored metadata for one sample: usage, ITL percentiles, token split, tool calls, anti-loop trigger, request messages, sandbox details |
| `GET` | `/api/runs/{id}/depth-results` | Per-depth results for NIAHS runs |
| `PATCH` | `/api/runs/{id}/notes` | Update run notes/annotations |
| `GET` | `/api/batch/{id}` | Batch summary + charts |
| `GET` | `/api/comparison` | Cross-run comparison (`?run_ids=1,2,3`) — returns `{accuracy, latency, tokens}` records in the requested order; tokens include `Median Tokens/Sample`, accuracy includes `Skipped`; merge/export on `Run ID` keeps rows suffix-free |
| `GET` | `/api/export/runs/{id}` | Export run as CSV/JSON/Excel |
| `GET` | `/api/export/batch/{id}` | Export batch as CSV/JSON/Excel |
| `GET` | `/api/export/history` | Export all history as CSV/JSON/Excel |
| `GET` | `/api/export/selected` | Export selected runs (`?run_ids=1,2&format=CSV`) |
| `GET` | `/api/export/history/markdown` | Export history as Markdown table |
| `GET` | `/api/export/leaderboard` | Export leaderboard as CSV/JSON/Excel |
| `GET` | `/api/export/comparison` | Export comparison as CSV/JSON/Excel |
| `GET` | `/api/export/runs/{id}/markdown` | Export single run as Markdown report |

### Run & sample observability fields

`GET /api/runs` rows and `GET /api/runs/{id}` include these observability columns alongside the usual stats:

- **Run:** `Detection Off` (explicit loop-detection flag — filter detection-off runs for clean training data), `Queued At`, `Started At`, `Ended At`, `Termination Reason`, `Failed At Index`, `Error Class`, `Dataset SHA256`, `App Version`. Run details additionally expose `detection_off`, `termination_reason`, `started_at`, `ended_at`, `error_class`, `failed_at_index` and `run_meta` (app/Python/OS versions, scorer revision, dataset file/hash/count, effective config, model instance/quantization/context, network deltas, hardware peaks). `run_meta.model_quantization` is the quant captured at run start; `context_length_actual` is the model maximum and `context_length_loaded` is the context actually in use (both may differ, e.g. 262144 max vs 65536 loaded). `POST /api/connect` returns the provider's full model metadata keyed by model ID, including `quantization` (string or `{name, bits_per_weight}`) and `loaded_context_length` where available.

- **Sample:** each `samples[]` row includes `Finish Reason`, `Error Category`, `Attempt`, `ITL p95 (ms)`, `Transport KB`, plus any `scoring_details` keys. The full `sample_meta` (raw API usage, response id/model/created, inter-token latency percentiles, token split, HTTP/SSE/byte counters, raw SSE SHA-256, sanitized request messages, tool-call summaries, answer shape, anti-loop trigger, sandbox details, per-sample config) is available in the stored `results.sample_meta_json` column (and the Sample Inspector); file exports include it except the duplicated request messages.

Rows created before these fields existed have `Detection Off` backfilled from stored parameters; other observability fields are `null`/empty for historical runs.

### Storage locations

`GET /api/storage/locations` resolves the dataset, benchmark, custom-benchmark, records and database paths for the current install. `mode` is `source` (repo checkout) or `exe` (PyInstaller onefile, where bundled datasets live in the per-launch `_MEIPASS` folder and built-in benchmarks are compiled into the executable). Each entry in `locations` has `{key, label, path, exists, kind, note, file_count}`; `dataset_dirs` lists every folder the loader/installer searches. The Settings → Data → **Show storage locations** button renders this payload.

`POST /api/storage/open` accepts a location `key` (never a path) and opens it in the OS file manager. Loopback only, and only for existing directories, so a LAN visitor cannot open folders on the server.

## Scheduled runs

Cron-scheduled benchmark runs (`backend/ops/schedules.py`). A schedule never overlaps an active run and never stores API keys.

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/schedules` | Create a schedule (HTTP 201) — `{model, benchmark, cron, tz?, name?, api_url?, quick_test?, ...run params}` |
| `GET` | `/api/schedules` | List schedules with their next/last fire times |
| `GET` | `/api/schedules/{id}` | One schedule |
| `PATCH` | `/api/schedules/{id}` | Update fields (cron, tz, name, enabled, run params) |
| `DELETE` | `/api/schedules/{id}` | Delete a schedule (runs it already started are untouched) |
| `POST` | `/api/schedules/{id}/run-now` | Fire a schedule immediately (manual runs do not consume a cron slot) |

## Data maintenance

Read-only storage overview plus preview-first cleanup actions. Every destructive action defaults to a preview; `confirm=true` is required to delete. No request value ever becomes a filesystem path.

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/maintenance/overview` | Read-only footprint: database (size, rows, reclaimable), backups, exports, logs, HuggingFace cache |
| `POST` | `/api/maintenance/{action}` | Preview or run one action: `vacuum` (refused with 409 while a run is active), `prune_exports` (`keep`, default 50), `prune_backups` (`keep`, default 1), `hf_prune` (`dry_run`, `confirm`) |

Body: `{keep?, confirm?, dry_run?}`. Invalid `keep` → 400; VACUUM during an active run → 409.

## Leaderboard

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/leaderboard` | Get local leaderboard |
| `DELETE` | `/api/leaderboard` | Deprecated alias of `DELETE /api/runs` (kept for back-compat) |
| `DELETE` | `/api/leaderboard/{id}` | Deprecated alias of `DELETE /api/runs?run_ids={id}` (kept for back-compat) |
| `POST` | `/api/leaderboard/clear` | Clear all history + leaderboard |

## Datasets & System

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/datasets` | Scan datasets, show install status |
| `POST` | `/api/datasets/install/{name}` | Start an async install job for one benchmark dataset (202 `{job_id, status}`; 400 unknown/unavailable fetcher, 409 another install active) |
| `POST` | `/api/datasets/install-all` | Start an async install-all job over every missing dataset, sequentially (202) |
| `GET` | `/api/datasets/install-status` | Install job state: `{active, jobs}` with per-job progress + per-benchmark items |
| `POST` | `/api/datasets/install/{job_id}/cancel` | Cancel a running install job (staging discarded, previous dataset untouched; 404 unknown job) |
| `GET` | `/api/hf-token` | Get HuggingFace token (masked) |
| `POST` | `/api/hf-token` | Set HuggingFace token |
| `GET` | `/api/judge` | Optional LLM judge endpoint for XSTest/UncensorBench (key masked) |
| `POST` | `/api/judge` | Configure the judge (`{api_url, model, api_key?, enabled?}`; omit `api_key` to keep it) |
| `POST` | `/api/docker/build` | Build Docker sandbox image (`benchmax-sandbox`) |
| `GET` | `/api/docker/status` | Docker availability + image status |
| `GET` | `/api/lan` | Runtime LAN-access switch state (loopback only; returns `{enabled, password_set}`) |
| `POST` | `/api/lan` | Flip the runtime LAN-access switch (loopback only; `{enabled}` body; off refuses all non-loopback requests even with a valid Bearer token — no restart needed) |
| `GET` | `/api/health` | Health check |
| `GET` | `/api/telemetry` | System telemetry snapshot |
| `GET` | `/api/benchmarks` | List all benchmarks |
| `GET` | `/api/version` | App version + GitHub-release update status (`?refresh=true` bypasses the 24h cache) |
| `POST` | `/api/run/check` | Pre-flight dataset/runtime check |
| `POST` | `/api/shutdown` | Shut down server (localhost only; the empty token is never accepted from LAN or from cross-origin browser pages — LAN clients must pass the admin token) |
| `GET` | `/api/mcp/info` | MCP access info (mounted, endpoint, tool list, stdio/remote commands — for the Settings tab) |
| `POST` | `/api/mcp/install` | Write/remove the `benchmax` entry in MCP client configs (loopback only) | `{clients?: ["all"|"claude"|"opencode"|"cursor"|"vscode"], url?, remote?, uninstall?}` | `{status, action, configs}` |
| `GET` | `/api/storage/locations` | Resolved dataset/benchmark/records/database paths (source checkout or standalone .exe) |
| `POST` | `/api/storage/open` | Open one of those folders in the OS file manager (loopback only; `{key}` body, never an arbitrary path) |
| `GET` | `/api/auth/status` | LAN gate state (open — backing for the login screen) |
| `POST` | `/api/auth/setup` | Set the LAN password (localhost only) |
| `POST` | `/api/auth/login` | Verify LAN password, issue Bearer token |
| `POST` | `/api/auth/logout` | Revoke the Bearer token used for this request (LAN logout) |

## Custom Benchmarks

User-authored benchmark definitions stored as JSON in `records/custom_benchmarks/<slug>.json`.
No Python required — scoring reuses the built-in scorers (`mcq`, `mcq_multi`, `exact`,
`exact_multi`, `constraint`, `free_form`); no code execution, no Docker.

| Method | Endpoint | Description |
|--------|----------|-------------|
| `GET` | `/api/custom-benchmarks` | List custom benchmarks (metadata: name, slug, samples, updated) |
| `POST` | `/api/custom-benchmarks` | Create a definition (HTTP 201; invalid → HTTP 400 `{errors: [...]}`) |
| `POST` | `/api/custom-benchmarks/validate` | Validate a definition without writing anything |
| `GET` | `/api/custom-benchmarks/{slug}` | Full JSON document |
| `PUT` | `/api/custom-benchmarks/{slug}` | Update (URL slug wins over body slug) |
| `DELETE` | `/api/custom-benchmarks/{slug}` | Delete (run history untouched) |

Created benchmarks appear in `GET /api/benchmarks` with an additive `"custom": true` field and
in the Run tab under the **Custom** category without a server restart.

## Error Responses & Status Codes

- `201` — `POST /api/run/start`, `/api/batch/start`, `/api/model-queue/start`, `POST /api/custom-benchmarks`, `POST /api/run/{id}/retry-failed` on success.
- `400` — empty selection (`benchmarks: []` / `models: []`), unknown benchmark name on run/batch/model-queue start; empty/unparseable bulk delete (`DELETE /api/runs`, `/api/leaderboard` with no valid IDs); invalid custom-benchmark definition (`POST`/`PUT /api/custom-benchmarks*` — body is `{detail: {errors: [...]}}` listing every problem found).
- `404` — unknown run (`GET /run/{id}/status`, `PATCH /runs/{id}/notes`, `GET /runs/{id}/card`), empty export (nothing to download), unknown custom-benchmark slug.
- `409` — run control refused for the current status (pause a completed run, resume a running run, halt a finished run); `POST /api/run/{id}/retry-failed` on an active run, a run with no failures (for the selected types), an unknown `failure_types` bucket, or a runtime-generated benchmark (NIAHS/RULER); `POST /api/model-queue/start` while a queue is already running.
- `429` — reserved for the historical contract (currently unused): a run start when `MAX_CONCURRENT_RUNS` was already saturated. Fresh runs and resumes now queue automatically and start one at a time; nothing is refused for busyness.
- `500` — unrecognized service failure. The body carries the raw message (the UI surfaces it as an error toast); detailed tracebacks are logged server-side.

## CLI Reference

`cli.py` wraps every endpoint — <!-- BEGIN GENERATED:cli-count -->65<!-- END GENERATED:cli-count --> commands for scripting and agent automation:

```powershell
py cli.py serve                                            # Start the server (auto-starts if not running)
py cli.py connect --url http://127.0.0.1:1234              # Connect to LM Studio
py cli.py run --model deepseek-r1 --benchmark HumanEval --wait
py cli.py results --run-id 1 --json                        # Results as JSON
```

| Command | What it does |
|---------|-------------|
| `health` | Check server status |
| `serve --port 8000` | Start the server |
| `set-password` | Set the LAN login password (server machine only) |
| `shutdown` | Stop the server |
| `version` | Show CLI version |
| `connect --url URL` | Connect to LM Studio / API |
| `benchmarks` | List all 39 benchmarks |
| `datasets` | Show dataset install status |
| `install-dataset NAME` | Install a benchmark dataset |
| `install-all` | Install all missing datasets |
| `hf-token --token HF_...` | Get/set HuggingFace token |
| `judge [--url U --model M]` | Get/set the optional LLM judge endpoint |
| `run --model M --benchmark B` | Run a single benchmark |
| `batch --model M --benchmarks B1 B2` | Run multiple benchmarks |
| `model-queue --models M1 M2 --benchmarks B1 B2` | Run across multiple models |
| `model-queue-active` | Check model queue status |
| `model-queue-halt` | Halt model queue |
| `model-queue-skip` | Skip current model |
| `model-queue-resume` | Resume a paused model queue |
| `status --run-id N` | Check run progress (use `--wait` to block until done) |
| `poll --run-id N` | Poll live telemetry |
| `results --run-id N` | Show run results |
| `sample-meta --run-id N --sample-id N` | Show full stored metadata for one sample |
| `history` | List all past runs |
| `diff --run-id N --task-id T` | Show answer diff |
| `comparison --run-ids 1,2,3` | Compare runs |
| `pause --run-id N` | Pause a run |
| `resume --run-id N` | Resume a run (starts now if idle, otherwise queued FIFO) |
| `resume-queue` | Show runs queued to start (FIFO) |
| `cancel-resume --run-id N` | Cancel a queued run (the run never auto-starts) |
| `queue-move --run-id N --direction up\|down` | Move a queued run in the queue |
| `halt --run-id N` | Halt a run |
| `retry-failed --run-id N` | Re-run only the failed samples of a finished run in place — the same run is re-opened for just the failures and re-scored, no child run is created (`--api-url`/`--api-key` for cloud-backed parents; `--only-skipped` retries solely the Docker-unavailable skipped samples; `--failure-type TYPE` repeatable or `--failure-types "TYPE,TYPE"` select failure buckets: repetition, skipped, no_answer, extraction, execution, wrong_answer, other; `--max-completion-tokens N` overrides the generation budget for this pass; `--wait` to block) |
| `rescore-preview --run-id N` | Check whether a finished run can be re-graded with current scorers |
| `rescore --run-id N [--dry-run] [--max-samples N] [--include-skipped]` | Re-grade stored responses without calling the model; `--include-skipped` also grades Docker-unavailable skips |
| `export --run-id N --format CSV` | Export results |
| `export-selected --run-ids 1,2 --format CSV` | Export selected runs |
| `export-batch --batch-id UUID` | Export batch results |
| `export-history` | Export all history |
| `batch-status --batch-id UUID` | Check batch status |
| `leaderboard` | View leaderboard |
| `leaderboard-delete --run-id N` | Delete from leaderboard |
| `leaderboard-clear` | Clear leaderboard |
| `telemetry` | Show CPU/RAM/GPU stats |
| `models` | List loaded models |
| `build-docker` | Build Docker sandbox image |
| `docker-status` | Check Docker status |
| `maintenance-overview` | Show the local storage footprint (read-only) |
| `maintenance --action A [--confirm]` | Preview or run a maintenance action (`vacuum`, `prune_exports`, `prune_backups`, `hf_prune`) |
| `schedules` | List scheduled runs |
| `schedule-add --model M --benchmark B --cron C` | Create a cron schedule |
| `schedule-get --id N` / `schedule-update --id N` / `schedule-delete --id N` | Read, edit or delete a schedule |
| `schedule-run --id N` | Fire a schedule now |
| `update-check --refresh` | Check GitHub releases for a newer BenchMax |
| `install-mcp --client all` | Register BenchMax MCP in app configs (claude/opencode/cursor/vscode) |
| `provider` | Show the saved default provider endpoint |
| `provider-set --url URL` | Set the default provider endpoint (validated + probed) |
| `provider-health` | Check the LLM backend is serving (no run burned) |
| `webhook-add --url URL` | Register a run-event webhook |
| `webhooks` | List webhooks |
| `webhook-events` | List subscribable event types |
| `webhook-events-set --id ID --events ...` | Update a webhook's event subscriptions |
| `webhook-delete --id ID` | Delete a webhook |

**Global flags** (before subcommand): `--json` (machine-readable output), `--server URL` (override server address), `--verbose` (debug HTTP traffic on stderr), `--yes` (skip confirmation prompts).

## Provider endpoints

BenchMax keeps one server-side default LLM provider (`records/.provider.json`, URL only — API keys stay memory-only). Runs without an explicit `api_url` fall back to it, so an empty or schemeless URL can never reach httpx again:

| Endpoint | What it does |
|----------|-------------|
| `GET /api/provider` | Show the saved default endpoint |
| `POST /api/provider` | Validate + probe + save the default endpoint (`{url, api_key?}` — key is probe-only) |
| `GET /api/provider/health` | Reachability + latency + loaded-model count (`?api_url=` overrides the default) |
| `GET /api/models` | Model IDs loaded at the provider (`?api_url=` overrides the default) |

## Run webhooks

Register an HTTP(S) URL once and choose which run events it receives. Completion (`run.completed`) is the legacy default; a hook can also subscribe to `run.progress`, `run.started`, `run.paused`, `run.resumed`, `run.halted`, `run.cancelled` and `run.queued`. Each delivery is one background JSON POST carrying `{event, run_id, ...}` (progress is throttled and de-duplicated) so agents don't poll:

| Endpoint | What it does |
|----------|-------------|
| `POST /api/webhooks` | Register a webhook (`{url, events?}` → `{id, url, events}`; unknown events → 400) |
| `GET /api/webhooks` | List webhooks (URLs masked) with their event subscriptions |
| `GET /api/webhooks/events` | List the subscribable event names |
| `PATCH /api/webhooks/{id}` | Replace a hook's event subscriptions |
| `DELETE /api/webhooks/{id}` | Delete a webhook |

## MCP Server

BenchMax speaks the Model Context Protocol two ways (31 tools): benchmarks and runs (`list_benchmarks`, `run_benchmark`, `run_batch`, `get_status`, `control_run`), retry and rescore (`retry_failed_samples`, `rescore_preview`, `rescore_run`, `sample_meta`), the run queue (`resume_queue`, `cancel_resume`, `move_queued_resume`), reads (`get_results`, `list_history`, `compare_runs`, `get_telemetry`), endpoint and models (`set_endpoint`, `get_endpoint`, `list_models`, `check_endpoint_health`), webhooks (`register_webhook`, `list_webhooks`, `list_webhook_events`, `set_webhook_events`, `delete_webhook`), data maintenance (`maintenance_overview`, `run_maintenance`), and schedules (`list_schedules`, `create_schedule`, `delete_schedule`, `run_schedule_now`). `retry_failed_samples(run_id, failure_types=[...])` takes the same bucket list as the REST body; `get_results(run_id)` proxies `GET /api/runs/{id}` and exposes each run's `failure_breakdown`/`failure_total`:

- **Stdio** (same machine): `.venv\Scripts\python mcp_server.py` — point any MCP client at it. Both modes require a running BenchMax server: the stdio process refuses to start when nothing answers at `BENCHMAX_URL`, and tool calls report a clear error if the server stops mid-session.
- **Remote** (LAN included): `http://127.0.0.1:8000/mcp` (Streamable HTTP, LAN clients need the Bearer token).

One-command setup writes the entries for you:

```powershell
py cli.py install-mcp                      # stdio entries for all detected apps
py cli.py install-mcp --client claude      # just Claude Desktop
py cli.py install-mcp --remote             # remote /mcp URL entries instead
py cli.py install-mcp --uninstall          # remove them again
```

See `AGENT_GUIDE.md` for detailed usage, examples, and agent workflows.
