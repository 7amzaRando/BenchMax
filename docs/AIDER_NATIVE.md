# Aider Polyglot (native)

Run **Aider's own** polyglot benchmark harness against a local model, so the
score is directly comparable to a standalone Aider Polyglot run.

BenchMax also has a first-party Aider Polyglot benchmark. That one is a
one-shot prompt harness (single file extracted from the answer), which is
convenient but **not** score-comparable to Aider's leaderboard. This native mode
exists when comparability matters.

## How it works

1. `scripts/aider_native.py` mounts upstream checkouts into a container:
   - `aider` (upstream source + `benchmark/benchmark.py`)
   - `polyglot-benchmark` (the 225 Exercism exercises, with their real
     `.meta/config.json`, `package.json`, `CMakeLists.txt`, `gradlew`, ...)
2. It runs `benchmark.py` unmodified with `AIDER_DOCKER=1`, pointed at LM Studio
   through an OpenAI-compatible endpoint
   (`OPENAI_API_BASE=http://host.docker.internal:1234/v1`).
3. Upstream edits solution files with aider, runs each language's own test
   command, retries with the raw failure output, and writes
   `.aider.results.json` per exercise.
4. We parse those files and report `pass_rate_1` / `pass_rate_2` exactly the way
   upstream summarizes them.

## Requirements

- Docker, with `benchmax-sandbox` already built.
- An LM Studio model loaded and served at `http://127.0.0.1:1234/v1`.
- ~7.5 GB disk for the image and a few GB more for run output.

## Setup

```powershell
# 1. Vendor the upstream checkouts into .aider-bench/ (gitignored)
.venv\Scripts\python scripts\aider_native.py setup

# 2. Build the image (extends benchmax-sandbox)
.venv\Scripts\python scripts\aider_native.py build
```

## Run

```powershell
# whole 225-exercise suite against the loaded model
.venv\Scripts\python scripts\aider_native.py run --model <lmstudio-model-id>

# quick subset
.venv\Scripts\python scripts\aider_native.py run --model <id> --languages python --num-tests 3

# also write the result into BenchMax history/leaderboard
.venv\Scripts\python scripts\aider_native.py run --model <id> --import-to-db
```

Useful flags: `--edit-format` (default `whole`, which upstream recommends for
experimental models), `--threads`, `--tries` (default 2), `--num-ctx`,
`--max-tokens` (per-response output cap, default 16384; `0` disables),
`--memory` (default `12g`, matching upstream's `docker.sh`).

Summarize a finished run later:

```powershell
.venv\Scripts\python scripts\aider_native.py stats --run-dir .aider-bench\benchmarks\2026-...
```

## In the app (integrated benchmark)

It is registered as **Aider Polyglot (Native)** in the Run tab, so it uses the
normal BenchMax pipeline (history, leaderboard, exports, pause/halt, retry
semantics):

1. One-time prerequisites from the CLI (or install the benchmark's dataset
   from **Connection → Datasets**, which runs `scripts/fetch_aider_native.py`):
   ```powershell
   .venv\Scripts\python scripts\aider_native.py setup
   .venv\Scripts\python scripts\aider_native.py build
   ```
2. Pick **Aider Polyglot (Native)** in the Run tab. Each sample is one
   Exercism exercise, graded by upstream's coder and test harness.
3. Standard run parameters apply: **max tokens** (`max_completion_tokens`),
   temperature, context length, and **stream timeout** (mapped to Aider's
   per-request timeout; the container's overall exercise timeout scales with
   it). Quick test runs one exercise per language (6).
   Docker is required (internal network + model-endpoint sidecar, see below).
4. **Model metadata and context:** the runner asks LM Studio
   (`/api/v0/models`) for the loaded model's `loaded_context_length` (falling
   back to the run's context length) and registers it as Aider's
   `max_input_tokens` before creating the model. Without metadata Aider treats
   an unknown local model as having no context window, floors
   `max_chat_history_tokens` at 1024 tokens, and starts history-summarizer
   requests almost immediately. Registering the real context raises the history
   budget (up to 8192 tokens at 128K+ context).
5. **Explicit sampling:** every request carries `temperature` (run-tab value,
   default 1.0), `top_p: 0.95`, `top_k: 40`, `min_p: 0.0`, neutral
   `presence_penalty` / `frequency_penalty` / `repeat_penalty`, and
   `chat_template_kwargs.enable_thinking: true`, instead of relying on LM
   Studio's per-model preset or Aider's `temperature=0` default.
6. **Call accounting:** each sample records `coding_calls`,
   `summarizer_calls`, and `total_calls` in its `scoring_details` (and under
   `sample_meta.aider_native` with the registered context and sampling
   settings), so history summarization overhead is visible per exercise.
7. **Runaway test output cap:** shell/test output added to Aider's chat is
   capped at 32,000 chars (first 20,000 + last 12,000, with a truncation
   marker). Normal failures are unaffected; a compiler template cascade with
   the 128K+ context registered can otherwise dump hundreds of KB into the
   prompt and stall local prefill for minutes. The standalone CLI keeps
   upstream's uncapped behavior.
8. **Auto-lint control:** upstream Aider Polyglot runs C++ tree-sitter syntax
   checks (lint) automatically after edits, and sends the output back to Aider
   to fix any reported errors. BenchMax exposes an "Aider auto-lint" toggle in
   AdvancedSettings (shown only for Aider Polyglot (Native)); default **ON**
   matches upstream Polyglot behavior. Turn it **OFF** to deviate from
   upstream — useful for macro-heavy C++ where tree-sitter reports false lint
   errors that just waste time. The setting can also be configured as a
   Settings run-default (ON or OFF), so future runs start with the value you
   prefer.

The standalone CLI (`scripts/aider_native.py run`) remains the way to get
upstream's aggregate `pass_rate_1/2` for the whole 225-exercise suite in one
invocation.

## What matches standalone Aider, and what still can't

Matches: the exercises, solution-file selection (`.meta/config.json`), test
commands (`pytest`, `cargo test -- --include-ignored`, `go test ./...`,
`npm-test.sh`, `cpp-test.sh`, `gradlew test`), the 2-try retry with test
output (the integrated runner caps output above 32,000 chars), the
`pass_rate_N` definition, explicit sampling settings, and the loaded context
window registered as model metadata so history summarization uses the same
budget as the loaded model.

Can still differ: nondeterminism from sampling, the chosen edit format
(`whole` stays the default), and model-specific leaderboard tuning (a local
run uses the fixed neutral sampling above, not a tuned per-model preset).

## Security

The harness container runs on a per-run `docker network create --internal`
network. A small sidecar container (mounted from
`backend/sandbox/net_sidecar.py`) is attached to both that internal network and
the default bridge. It exposes exactly two doors: a TCP forwarder to the
configured model endpoint's host:port, and a filtering HTTP proxy that allows
public-internet addresses only (for cargo/npm/gradle dependency downloads) and
rejects loopback, private, link-local and metadata ranges. The harness
therefore cannot reach the host or the LAN, and the network/container are
removed afterwards.

The harness still runs as root inside the container, as upstream's
`docker.sh` does (the bind-mounted files are root-owned and upstream's file
copy chmods them); capabilities are dropped and privilege escalation is
blocked even as root. This is upstream's execution model, and is opt-in here;
the regular BenchMax grading path remains `--network none` as an unprivileged
user.

## Troubleshooting

- **Model unreachable**: confirm LM Studio serves on the host and that the
  container uses `host.docker.internal` (the runner adds host-gateway).
- **Java slow/failing**: the first `./gradlew test` downloads the Gradle
  distribution into `GRADLE_USER_HOME=/opt/gradle`.
- **C++ killed**: the C++ Catch2 compile is memory hungry; `--memory 12g`
  matches upstream, raise it if needed.
- **Unknown model warnings**: the integrated benchmark registers the loaded
  context from LM Studio's `/api/v0/models`; if that endpoint is unreachable it
  falls back to the run's context length. The standalone CLI still uses
  `--num-ctx` for the model's context window.
- **Windows line endings**: the vendored checkouts must be LF. `setup` clones
  with `core.autocrlf=false`; if you cloned them yourself with CRLF endings,
  the harness fails with `FileNotFoundError` on `cpp-test.sh`, `npm-test.sh`
  or `./gradlew` (the shebang interpreter becomes `bash\r`). Re-checkout with
  LF or run `git -C <repo> config core.autocrlf false; git -C <repo> rm --cached -r .; git -C <repo> reset --hard`.
