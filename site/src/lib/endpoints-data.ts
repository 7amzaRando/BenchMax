export interface Endpoint {
  method: 'GET' | 'POST' | 'DELETE' | 'PATCH' | 'PUT'
  path: string
  description: string
  request?: string
  response: string
}

export type EndpointCategory = {
  name: string
  endpoints: Endpoint[]
}

export const endpointCategories: EndpointCategory[] = [
  {
    name: 'Connection',
    endpoints: [
      {
        method: 'POST',
        path: '/api/connect',
        description: 'Connect to LM Studio or an OpenAI-compatible endpoint and list available models.',
        request: '{ "api_url": "http://127.0.0.1:1234/v1", "api_key?" }',
        response: '{ status, models, choices, selected, metadata }',
      },
    ],
  },
  {
    name: 'Provider',
    endpoints: [
      {
        method: 'GET',
        path: '/api/provider',
        description: 'Saved default LLM provider endpoint (URL only — keys are memory-only).',
        response: '{ url, set }',
      },
      {
        method: 'POST',
        path: '/api/provider',
        description: 'Validate, probe, and save the default provider endpoint. Runs without api_url fall back to it.',
        request: '{ url, api_key? (probe-only) }',
        response: '{ url, reachable, latency_ms, models_loaded }',
      },
      {
        method: 'GET',
        path: '/api/provider/health',
        description: 'Is the LLM backend serving? Reachability, latency, and loaded-model count without burning a run.',
        response: '{ url, reachable, latency_ms, models_loaded, models }',
      },
      {
        method: 'GET',
        path: '/api/models',
        description: 'Model IDs currently loaded at the provider.',
        response: '{ url, models }',
      },
    ],
  },
  {
    name: 'Webhooks',
    endpoints: [
      {
        method: 'POST',
        path: '/api/webhooks',
        description: 'Register a run-completion webhook (fired on COMPLETED/FAILED/HALTED).',
        request: '{ url }',
        response: '{ id, url }',
      },
      {
        method: 'GET',
        path: '/api/webhooks',
        description: 'List registered completion webhooks.',
        response: '{ webhooks[] }',
      },
      {
        method: 'DELETE',
        path: '/api/webhooks/{id}',
        description: 'Delete a completion webhook.',
        response: '{ status }',
      },
    ],
  },
  {
    name: 'Auth',
    endpoints: [
      {
        method: 'GET',
        path: '/api/auth/status',
        description: 'LAN gate state for the login screen. Never requires auth itself.',
        response: '{ lan_required, password_set, authenticated }',
      },
      {
        method: 'POST',
        path: '/api/auth/setup',
        description: 'Set (or replace) the LAN password. Localhost only — LAN callers can never claim an unset server.',
        request: '{ password }',
        response: '{ status }',
      },
      {
        method: 'POST',
        path: '/api/auth/login',
        description: 'Verify the LAN password and issue a Bearer token.',
        request: '{ password }',
        response: '{ token }',
      },
      {
        method: 'GET',
        path: '/api/lan',
        description: 'Runtime LAN-access switch state (loopback only — the owner manages it).',
        response: '{ enabled, password_set }',
      },
      {
        method: 'POST',
        path: '/api/lan',
        description: 'Flip the runtime LAN-access switch. Off refuses ALL non-loopback requests, even with a valid Bearer token — no restart needed. Localhost only.',
        request: '{ enabled }',
        response: '{ status, enabled }',
      },
    ],
  },
  {
    name: 'Run Lifecycle',
    endpoints: [
      {
        method: 'POST',
        path: '/api/run/start',
        description: 'Start a single benchmark run.',
        request: '{ model, benchmark, temperature?, max_tokens?, system_prompt?, api_url?, api_key?, quick_test?, disable_repetition_detection?, context_length? }',
        response: '{ run_id, message }',
      },
      {
        method: 'GET',
        path: '/api/run/{id}/status',
        description: 'Get real-time status of a running benchmark.',
        response: '{ run_id, model_name, benchmark_name, status, current_index, total_samples, accuracy, avg_tps, avg_ttft, ... }',
      },
      {
        method: 'POST',
        path: '/api/run/{id}/pause',
        description: 'Pause a running benchmark. Resume from the exact sample later.',
        response: '{ status }',
      },
      {
        method: 'POST',
        path: '/api/run/{id}/resume',
        description: 'Resume a paused, halted, or failed run. Starts immediately if idle, otherwise queued FIFO.',
        response: '{ status }',
      },
      {
        method: 'GET',
        path: '/api/resume-queue',
        description: 'List benchmark runs queued to start, FIFO. Queued runs are PENDING and start automatically, one at a time, when the active run finishes.',
        response: '{ queue[] }',
      },
      {
        method: 'POST',
        path: '/api/resume-queue/{run_id}/move',
        description: 'Move a queued run up or down in the FIFO queue (up = starts sooner). 409 not queued / already at the edge.',
        request: '{ direction: "up" | "down" }',
        response: '{ status }',
      },
      {
        method: 'POST',
        path: '/api/run/{run_id}/cancel-resume',
        description: 'Cancel a queued run — remove it from the queue so it never auto-starts. The run goes back to a visible, resumable status (PAUSED if never started). 409 not queued.',
        response: '{ status }',
      },
      {
        method: 'POST',
        path: '/api/run/{id}/halt',
        description: 'Halt a run permanently. Can be resumed from the last completed sample.',
        response: '{ status }',
      },
      {
        method: 'POST',
        path: '/api/run/{id}/retry-failed',
        description: 'Re-run only the failed samples of a finished run in place — the same run is re-opened for just the failures, no child run; stale failed rows are purged and re-scored when the pass starts. Refused (409) for active runs, runs without failures, and runtime-generated benchmarks (NIAHS, RULER).',
        request: '{ api_url?, api_key?, only_skipped? }',
        response: '{ run_id, parent_run_id (null), retried, message }',
      },
      {
        method: 'POST',
        path: '/api/run/check',
        description: 'Pre-flight check for missing datasets or Docker sandbox before starting a run.',
        request: '{ benchmarks: string[], ... }',
        response: '{ ok, issues[], warnings[] }',
      },
      {
        method: 'PATCH',
        path: '/api/runs/{id}/notes',
        description: 'Add or update user annotations on a completed run.',
        request: '{ notes }',
        response: '{ status, notes }',
      },
    ],
  },
  {
    name: 'Batch Runs',
    endpoints: [
      {
        method: 'POST',
        path: '/api/batch/start',
        description: 'Start multiple benchmarks sequentially for a single model.',
        request: '{ model, benchmarks[], temperature?, max_tokens?, ... }',
        response: '{ run_id, batch_id, message, summary, batch_id_display }',
      },
      {
        method: 'GET',
        path: '/api/batch/{batch_id}',
        description: 'Get summary and comparison chart for a batch run.',
        response: '{ summary, chart, latency_chart }',
      },
    ],
  },
  {
    name: 'Model Queue',
    endpoints: [
      {
        method: 'POST',
        path: '/api/model-queue/start',
        description: 'Load, benchmark, and unload multiple models sequentially.',
        request: '{ models[], benchmarks[], temperature?, max_tokens?, ... }',
        response: '{ queue_id, message }',
      },
      {
        method: 'GET',
        path: '/api/model-queue/active',
        description: 'Get live status of the model queue.',
        response: '{ queue_id, models, current_model_index, total_models, status, message }',
      },
      {
        method: 'POST',
        path: '/api/model-queue/halt',
        description: 'Stop the model queue after the current benchmark finishes.',
        response: '{ status }',
      },
      {
        method: 'POST',
        path: '/api/model-queue/skip',
        description: 'Skip the current model and move to the next one.',
        response: '{ status }',
      },
    ],
  },
  {
    name: 'History & Results',
    endpoints: [
      {
        method: 'GET',
        path: '/api/runs',
        description: 'List all benchmark runs with optional filtering.',
        response: '{ runs[], total, offset, limit }',
      },
      {
        method: 'GET',
        path: '/api/runs/{id}',
        description: 'Get detailed results for a single run.',
        response: '{ summary, samples[], token_chart, ttft_histogram, tps_histogram, category_chart, failed_tasks, selected_failed }',
      },
      {
        method: 'GET',
        path: '/api/runs/{id}/card',
        description: 'Build a copy-paste Trusted Card block for a single run.',
        response: '{ run_id, text, display_name, model_id, hardware, accuracy, ... }',
      },
      {
        method: 'GET',
        path: '/api/runs/{id}/diff/{task_id}',
        description: 'Generate a diff between expected and actual code output.',
        response: '{ html }',
      },
      {
        method: 'GET',
        path: '/api/runs/{id}/telemetry',
        description: 'Per-run hardware telemetry: CPU/RAM/GPU/VRAM samples plus peaks and derived metrics (tokens/s per GB VRAM). Old runs return enabled:true with an empty series.',
        request: 'max_points? (0 = raw, 50-2000, default 600)',
        response: '{ run_id, enabled, summary { samples, duration_s, peaks..., tokens_per_gb_vram, avg_tps_per_gb_vram }, series { t, cpu_percent, ... } }',
      },
      {
        method: 'GET',
        path: '/api/runs/{id}/depth-results',
        description: 'Get depth-based results for NIAHS (Needle-in-a-Haystack) benchmarks.',
        response: '{ results[] }',
      },
      {
        method: 'GET',
        path: '/api/comparison',
        description: 'Compare accuracy, latency, and token metrics across multiple runs.',
        response: '{ accuracy, latency, tokens }',
      },
      {
        method: 'GET',
        path: '/api/poll',
        description: 'Lightweight polling endpoint for live progress + telemetry. active_runs lists RUNNING/PAUSED runs started from CLI/MCP so the frontend can auto-show them.',
        response: '{ telemetry, run_progress, batch_progress, active_run_override, live_turn, active_runs[] }',
      },
      {
        method: 'GET',
        path: '/api/poll/stream',
        description: 'SSE stream alternative to GET /poll. Pushes the same JSON every 3s.',
        response: 'text/event-stream (retry: 3000)',
      },
    ],
  },
  {
    name: 'Export',
    endpoints: [
      {
        method: 'GET',
        path: '/api/export/runs/{id}',
        description: 'Export a single run as a file download.',
        response: 'File download (CSV/JSON/XLSX)',
      },
      {
        method: 'GET',
        path: '/api/export/runs/{id}/markdown',
        description: 'Export a single run as a Markdown report.',
        response: 'Markdown file',
      },
      {
        method: 'GET',
        path: '/api/export/batch/{batch_id}',
        description: 'Export batch results as a file download.',
        response: 'File download (CSV/JSON/XLSX)',
      },
      {
        method: 'GET',
        path: '/api/export/history',
        description: 'Export the full run history.',
        response: 'File download (CSV/JSON/XLSX)',
      },
      {
        method: 'GET',
        path: '/api/export/selected',
        description: 'Export per-run summaries for selected run IDs (?run_ids=1,2&format=CSV).',
        response: 'File download (CSV/JSON/XLSX)',
      },
      {
        method: 'GET',
        path: '/api/export/history/markdown',
        description: 'Export the full history as a Markdown report.',
        response: 'Markdown file',
      },
      {
        method: 'GET',
        path: '/api/export/leaderboard',
        description: 'Export the leaderboard as a file.',
        response: 'File download',
      },
      {
        method: 'GET',
        path: '/api/export/comparison',
        description: 'Export a comparison report.',
        response: 'File download',
      },
    ],
  },
  {
    name: 'Leaderboard',
    endpoints: [
      {
        method: 'GET',
        path: '/api/leaderboard',
        description: 'Get the local leaderboard.',
        response: '{ leaderboard[] }',
      },
      {
        method: 'DELETE',
        path: '/api/runs',
        description: 'Delete multiple runs by comma-separated IDs (?run_ids=1,2). Canonical path.',
        response: '{ leaderboard[], status }',
      },
      {
        method: 'DELETE',
        path: '/api/leaderboard',
        description: 'Deprecated alias of DELETE /api/runs.',
        response: '{ leaderboard[], status }',
      },
      {
        method: 'DELETE',
        path: '/api/leaderboard/{id}',
        description: 'Deprecated alias of DELETE /api/runs?run_ids={id}.',
        response: '{ leaderboard[], status }',
      },
      {
        method: 'POST',
        path: '/api/leaderboard/clear',
        description: 'Clear the entire leaderboard.',
        request: '{ confirm_text }',
        response: '{ history, leaderboard, status }',
      },
      {
        method: 'POST',
        path: '/api/leaderboard/sync',
        description: 'Sync local leaderboard to Supabase.',
        response: '{ status }',
      },
      {
        method: 'GET',
        path: '/api/leaderboard/settings',
        description: 'Get leaderboard sync settings.',
        response: '{ api_key }',
      },
      {
        method: 'POST',
        path: '/api/leaderboard/settings',
        description: 'Update leaderboard sync settings.',
        request: '{ api_key }',
        response: '{ status }',
      },
    ],
  },
  {
    name: 'Custom Benchmarks',
    endpoints: [
      {
        method: 'GET',
        path: '/api/custom-benchmarks',
        description: 'List user-authored custom benchmarks (metadata: name, slug, samples, updated).',
        response: '{ benchmarks[] }',
      },
      {
        method: 'POST',
        path: '/api/custom-benchmarks',
        description: 'Create a custom benchmark definition. Invalid documents → HTTP 400 with an errors list.',
        request: '{ name, description?, samples[], ... }',
        response: '{ status, benchmark }',
      },
      {
        method: 'POST',
        path: '/api/custom-benchmarks/validate',
        description: 'Validate a definition without writing anything. Returns the sample count on success.',
        request: '{ name, description?, samples[], ... }',
        response: '{ ok, errors[], samples }',
      },
      {
        method: 'GET',
        path: '/api/custom-benchmarks/{slug}',
        description: 'Full JSON document for one custom benchmark. 404 unknown slug.',
        response: '{ name, slug, samples[], ... }',
      },
      {
        method: 'PUT',
        path: '/api/custom-benchmarks/{slug}',
        description: 'Update one custom benchmark — the URL slug wins over any slug in the body. 404 unknown slug.',
        request: '{ name, description?, samples[], ... }',
        response: '{ status, benchmark }',
      },
      {
        method: 'DELETE',
        path: '/api/custom-benchmarks/{slug}',
        description: 'Delete a custom benchmark definition (run history is untouched). 404 unknown slug.',
        response: '{ status }',
      },
    ],
  },
  {
    name: 'Datasets',
    endpoints: [
      {
        method: 'GET',
        path: '/api/datasets',
        description: 'Scan installed and missing datasets.',
        response: '{ datasets[] }',
      },
      {
        method: 'POST',
        path: '/api/datasets/install/{name}',
        description: 'Install a specific benchmark dataset.',
        request: '{ hf_token? }',
        response: '{ status }',
      },
      {
        method: 'POST',
        path: '/api/datasets/install-all',
        description: 'Install all missing datasets.',
        request: '{ hf_token? }',
        response: '{ status }',
      },
      {
        method: 'POST',
        path: '/api/docker/build',
        description: 'Build the benchmax-sandbox Docker image with all runtimes.',
        response: '{ status }',
      },
      {
        method: 'GET',
        path: '/api/docker/status',
        description: 'Check Docker availability and image status.',
        response: '{ available, image_exists, message }',
      },
    ],
  },
  {
    name: 'Telemetry',
    endpoints: [
      {
        method: 'GET',
        path: '/api/telemetry',
        description: 'Get current system metrics (CPU, RAM, GPU, VRAM).',
        response: '{ cpu_percent, ram_used_gb, ram_total_gb, gpu_name, gpu_load, gpu_temp, vram_used, vram_total }',
      },
    ],
  },
  {
    name: 'Configuration',
    endpoints: [
      {
        method: 'GET',
        path: '/api/benchmarks',
        description: 'List all registered benchmarks and their sample counts.',
        response: '{ benchmarks[] }',
      },
      {
        method: 'GET',
        path: '/api/hf-token',
        description: 'Get the stored HuggingFace token.',
        response: '{ token, set }',
      },
      {
        method: 'POST',
        path: '/api/hf-token',
        description: 'Set the HuggingFace token for gated datasets.',
        request: '{ token }',
        response: '{ status }',
      },
      {
        method: 'GET',
        path: '/api/health',
        description: 'Health check endpoint.',
        response: '{ status: "healthy", app: "BenchMax", database: "connected" }',
      },
      {
        method: 'POST',
        path: '/api/shutdown',
        description: 'Shut down the server (requires admin token).',
        response: '{ status }',
      },
      {
        method: 'GET',
        path: '/api/version',
        description: 'App version and GitHub-release update status (?refresh bypasses cache). Never 500s.',
        response: '{ current, latest, update_available, release_notes_url }',
      },
      {
        method: 'GET',
        path: '/api/mcp/info',
        description: 'MCP access info: tools list, endpoint URL, stdio command, install command.',
        response: '{ mounted, tools[], endpoint_url, stdio_command, install_command }',
      },
      {
        method: 'POST',
        path: '/api/mcp/install',
        description: 'Write or remove the BenchMax entry in MCP client configs. Localhost only.',
        request: '{ clients[], url?, remote?, uninstall? }',
        response: '{ status, action, configs }',
      },
    ],
  },
]
