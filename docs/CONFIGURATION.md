# BenchMax Configuration

## Requirements

- **Python 3.11** (for source builds; the dependency lock is compiled for 3.11) — or use the standalone .exe (`.\build.bat` → `dist\BenchMax.exe`, no Python needed; release tags also auto-build it via GitHub Actions, see **GitHub Releases**)
- **Node.js 22+** — for the one-time frontend build only (`cd frontend && npm ci && npm run build`; `npm ci` uses the committed lockfile, matching CI and the README)
- **Docker Desktop** — only for the 6 code benchmarks (HumanEval, HumanEval+, BigCodeBench ×2, LiveCodeBench, Aider Polyglot) via the `benchmax-sandbox` image (Python 3.11, Node 22, GCC, Java 17, Go 1.22, Rust 1.100.1), plus LiveBench's coding questions and CRUXEval's input-generation questions. Build it from the Connection tab (**Build Docker Image**) or `py cli.py build-docker`. Aider Polyglot grades all 225 samples; the 3 Rust samples that depend on crates.io reach it through the same public-only filtering proxy (no host/LAN route). **Aider Polyglot (Native)** additionally needs Docker with its own `benchmax-aider-bench` image; it runs upstream Aider's harness on an internal Docker network with a sidecar that forwards only to the configured model endpoint (`python scripts/aider_native.py build`). BigCodeBench reaches the public internet only through a filtering egress proxy on an internal network, matching the official harness while denying host/LAN/metadata addresses. Everything else runs host-local with no Docker — without it, the Docker-backed code samples are recorded as skipped (excluded from correctness/token averages), never failed; use `py cli.py retry-failed --run-id N --only-skipped` to re-grade just the Docker-affected samples once Docker is back.
- **An API endpoint** — LM Studio (`localhost:1234`), Ollama (`localhost:11434`), OpenAI, Groq, etc. 8 provider presets ship in the Connection tab.

Without the frontend build, the API endpoints work but the browser UI will not load.

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `BENCHMAX_URL` | `http://127.0.0.1:8000` | Server URL for CLI commands (overridden by `--server`) |
| `BENCHMAX_HOST` | `127.0.0.1` | Host for `run.bat` (set to `0.0.0.0` for LAN access) |
| `BENCHMAX_PORT` | `8000` | Port for `run.bat` |
| `BENCHMAX_RELOAD` | `0` | Set to `1` to opt into the `run.bat` dev reloader |
| `BENCHMAX_TRUST_PROXY` | (unset) | Set to `1` only behind a reverse proxy: trusts `X-Forwarded-For` for the client address (LAN gate + login limiter), using the rightmost hop. Without it, requests carrying forwarding headers are treated as non-loopback (fail closed). See **Reverse proxy** below |
| `BENCHMAX_FRONTEND_DIR` | (auto) | Override the built-frontend directory served at `/`. Default: PyInstaller bundle or `frontend/dist` in the checkout |
| `BENCHMAX_WORKERS` / `WEB_CONCURRENCY` | `1` | Must stay `1`: run/batch/queue/halt state is process-local. Any value > 1 (or `--workers N`) refuses to start |
| `BENCHMAX_TOKEN` | (unset) | Bearer token the MCP client (`mcp_server.py`) sends when connecting to a LAN-protected server |
| `BIGCODEBENCH_TIMEOUT_PER_TASK` | `241` | Per-task timeout (seconds) for BigCodeBench sample execution |
| `HF_TOKEN` / `records/.hf_token` | (none) | HuggingFace token for gated datasets — set via `POST /api/hf-token` or `py cli.py hf-token --token` |
| `LOCALAPPDATA` | (Windows) `%LOCALAPPDATA%\BenchMax` | DB/config storage in .exe builds (`records/benchmax.db`) |
| `BENCHMAX_LOG_LEVEL` | `INFO` | Log level for `backend/logging_setup.py` (`DEBUG`/`INFO`/`WARNING`) |
| `BENCHMAX_JSON_LOGS` | (unset) | Set to `true` for JSON structured log output |
| `BENCHMAX_LOG_FILE` | (unset) | Write logs to this file path |
| `BENCHMAX_TELEMETRY_ENABLED` | `true` | Records per-run hardware telemetry (CPU/RAM/GPU/VRAM) every N seconds while a run is active. Set to `false` to disable without a code change |
| `BENCHMAX_TELEMETRY_INTERVAL` | `5` | Seconds between run-telemetry samples; `0` disables sampling |
| `BENCHMAX_TELEMETRY_MAX_SECONDS` | `21600` | Hard cap on sampler lifetime per run (6 h) so a stuck run cannot fill the disk |
| `BENCHMAX_PAIR_BACKFILL` | `true` | At startup, score historical HumanEval runs with HumanEval+ by replaying their stored completions (no model calls; Docker required). Set to `false` to disable |
| `BENCHMAX_DATASET_FETCH_TIMEOUT` | `3600` | Seconds allowed per dataset fetch (in-process fetcher) before the install is aborted (large downloads: LiveCodeBench, MMMU-Pro, BFCL, GAIA). Invalid/non-positive values fall back to the default |

## Per-run hardware telemetry

While any benchmark run is active, a background sampler records CPU, RAM, GPU, and VRAM every `BENCHMAX_TELEMETRY_INTERVAL` seconds into the `run_telemetry` table. View it in History → run details (charts + peak chips: Peak VRAM / Peak GPU temp / Tokens per GB VRAM / TPS per GB VRAM) or `GET /api/runs/{id}/telemetry?max_points=600`. Rows are stored only for runs made with telemetry enabled; older runs return `enabled: true` with an empty series. Sampling costs ~1.2 MB per 8-hour run (one row per 5 s). Derived metrics (tokens per GB VRAM, TPS per GB VRAM) are computed against the peak VRAM of that run — a derived number, not a vendor spec. GPU temperature is recorded only when the driver exposes it (NVIDIA GPUs; AMD has no readable counter, so it is stored as missing, not 0).

## LAN access & password

By default BenchMax listens on `127.0.0.1` — only your own PC can reach it, and no login is needed. To share it on your local network (e.g. open it on your phone):

1. On the server machine, set a LAN password: `py cli.py set-password` (you'll be prompted securely).
2. Start the server shared: `py cli.py serve --host 0.0.0.0` (or set `BENCHMAX_HOST=0.0.0.0` before `run.bat`).
3. Visitors on the network open `http://<your-pc-ip>:8000` and see a login screen — nothing loads until they enter the password. Your own browser on the server machine keeps working with no login.

Notes:

- There is a runtime **LAN access** switch in Settings → Access & secrets (stored in `records/.lan_enabled`, managed via loopback-only `POST /api/lan`): turn it off to refuse *every* non-loopback request instantly — even valid tokens — and all existing LAN sessions are logged out. No restart needed; your own PC is never locked out. The switch does not change which interface the server binds to — without `BENCHMAX_HOST=0.0.0.0`, network visitors can't reach the server regardless of the switch.
- The password is stored as a one-way hash in `records/.lan_password` (never plaintext). Changing it logs out all LAN sessions immediately.
- Forgot the password? Stop the server, delete `records/.lan_password`, start it again, and run `py cli.py set-password` to choose a new one.
- Only share on networks you trust (home WiFi). The connection is plain HTTP — the password keeps strangers out, but don't expose it to the internet.
- Shutting down over the network requires the admin token (written to `records/.admin_token` on LAN-bound servers, masked in the startup log). The empty-token shortcut is loopback-only and is rejected from LAN clients and from cross-origin browser pages; a LAN visitor gets HTTP 401.

### Reverse proxy

If you put BenchMax behind nginx/Caddy/Traefik, every request reaches the app from the proxy's loopback address, so the "loopback = trusted" rule would bypass the LAN login unless the proxy is declared:

- Set `BENCHMAX_TRUST_PROXY=1` **only when BenchMax is reachable exclusively through the proxy** (bind it to `127.0.0.1` and let the proxy be the only entry point). The trusted client address is then the rightmost `X-Forwarded-For` hop.
- The proxy must set or append `X-Forwarded-For` itself (`proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;` in nginx). Never pass a client-supplied header through untouched.
- Forwarding headers from an untrusted source are ignored and the request is treated as non-loopback (fail closed) when `BENCHMAX_TRUST_PROXY` is unset.
- With the proxy trusted, cross-site POSTs are still rejected by the CSRF check (Origin / Sec-Fetch-Site), so the browser UI must be served from the same origin as the API.
- The proxy should also forward `Host` unchanged so the Host allowlist keeps working.

## Concurrency & single-process

BenchMax runs benchmarks one at a time, never concurrently. Starting a second run (from the Run tab's single/batch/model-queue composer, `py cli.py run`/`batch`, MCP, or a resume) while something is active queues it FIFO instead of starting it — it auto-starts when the active run finishes. The queue is adjustable live: move runs up/down (`py cli.py queue-move --run-id N --direction up|down`, the ↑↓ buttons in the History tab's "Queued to run" strip) or cancel them (`py cli.py cancel-resume --run-id N`; the ✕ button; Ctrl+click the row) — a cancelled run never auto-starts and goes back to a visible, resumable status. The multi-model queue waits for an active run to finish before loading its first model. Batch/queue/halt state lives in process memory — always run a single worker (never `uvicorn --workers 4`); `BENCHMAX_WORKERS` set to anything but `1` logs a warning at startup.

## Storage

Paths depend on how you installed BenchMax. **Settings → Data → Show storage locations** resolves them for the running install and offers a copy button and an "Open folder" button for each real folder:

| | Source checkout | Standalone `BenchMax.exe` |
|---|---|---|
| App files / built-in benchmarks | repo root, `backend/benchmarks/*.py` | compiled into the `.exe` (no loose files) |
| Datasets | `data/` in the repo | `%LOCALAPPDATA%\BenchMax\data\` (full datasets), `%TEMP%\_MEIxxxx\data\` (bundled quick-test datasets, unpacked on each launch; also searched next to the `.exe` and in the launch folder) |
| Custom benchmarks, secrets, logs, exports | `records/` in the repo | `%LOCALAPPDATA%\BenchMax\records\` |

- SQLite DB: `records/benchmax.db` under the install's data root (WAL mode) — runs, results, batch persistence.
- Logs: `records/*.log` (JSON + human-readable, rotated) plus `uvicorn` console output.
- Generated exports (`run_*`/`batch_*`/`all_history_*`/`comparison_*` CSV/XLSX/JSON/MD) accumulate in `records/`; on startup BenchMax keeps only the 50 newest generated exports and prunes older ones (user files that don't match the generated naming pattern are never touched).

## Backup & restore

Everything BenchMax knows lives in `records/benchmax.db` (source builds) or `%LOCALAPPDATA%\BenchMax\records\benchmax.db` (.exe builds). To back up: stop the server (`POST /api/shutdown` or Ctrl+C in the terminal), then copy `benchmax.db` plus the `-wal` / `-shm` sidecar files if present. To restore: stop the server, copy the files back, restart. Copying while the server is running can produce a corrupt backup, so always stop it first. There is no separate migration step — schema upgrades apply automatically on startup.
