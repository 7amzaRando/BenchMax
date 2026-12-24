#!/usr/bin/env python3
"""BenchMax MCP server — exposes benchmarking as Model Context Protocol tools.

Stdio mode (local apps: Claude Desktop, Cursor, VS Code, OpenCode)::

    .venv\\Scripts\\python mcp_server.py

It only works while the BenchMax server is running: the process refuses to
start when nothing answers at BENCHMAX_URL, and tool calls report a clear
error if the server stops mid-session.

Remote mode is served by the BenchMax app itself at ``/mcp``
(Streamable HTTP) once the server is running — no extra process.

Requires the BenchMax server (run.bat or ``uvicorn backend.main:app``).
Set BENCHMAX_URL to point elsewhere; BENCHMAX_TOKEN for LAN Bearer auth.
"""

import os
import sys

import httpx
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("benchmax")

def _base_url() -> str:
    """API base for this process: explicit override, else the server's bind.

    run.bat and benchmax_server.py export BENCHMAX_HOST/PORT; a hardcoded
    8000 made mounted /mcp tools call the wrong server on any other port.
    """
    explicit = (os.environ.get("BENCHMAX_URL") or "").strip()
    if explicit:
        return explicit.rstrip("/")
    host = (os.environ.get("BENCHMAX_HOST") or "127.0.0.1").strip()
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    return f"http://{host}:{os.environ.get('BENCHMAX_PORT') or '8000'}"


BASE = _base_url().rstrip("/")
TOKEN = os.environ.get("BENCHMAX_TOKEN", "")


def _headers() -> dict:
    return {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}


async def _api(method: str, path: str, body: dict | None = None, params: dict | None = None) -> dict:
    # Async on purpose (mcp-self-call-deadlock ticket): the mounted /mcp
    # endpoint shares the BenchMax event loop, so a synchronous httpx call
    # here blocked the very loop that had to serve the request and hung
    # until timeout. Awaiting the socket keeps the loop free to answer.
    try:
        async with httpx.AsyncClient(base_url=BASE, timeout=60.0, headers=_headers()) as c:
            r = await c.request(method, path, json=body, params=params)
            r.raise_for_status()
            data = r.json()
    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        raise RuntimeError(
            f"BenchMax server is not running at {BASE} — start it first (run.bat)."
        ) from e
    return data if isinstance(data, dict) else {"result": data}


def _server_running() -> tuple[bool, str]:
    """Probe the BenchMax REST API. Returns (running, detail).

    The MCP tools are thin HTTP wrappers around the BenchMax API, so there is
    nothing useful to serve without the app: check GET /api/health (open even
    when LAN auth is on) before accepting an MCP session.
    """
    try:
        with httpx.Client(base_url=BASE, timeout=5.0, headers=_headers()) as c:
            r = c.get("/api/health")
            r.raise_for_status()
            data = r.json()
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
    if not isinstance(data, dict) or data.get("app") != "BenchMax":
        return False, f"{BASE} answered, but it is not BenchMax"
    return True, f"BenchMax {data.get('version', '?')} at {BASE}"


def _require_running_server() -> None:
    """Exit instead of serving MCP tools that could only fail."""
    running, detail = _server_running()
    if running:
        return
    print(
        f"BenchMax MCP server: no BenchMax server is running ({detail}).\n"
        "Start BenchMax first (run.bat or uvicorn backend.main:app), "
        "then reconnect MCP.",
        file=sys.stderr,
    )
    raise SystemExit(1)


@mcp.tool()
async def list_benchmarks() -> dict:
    """List all 36 built-in BenchMax benchmarks (plus any user-authored custom ones)."""
    return await _api("GET", "/api/benchmarks")


@mcp.tool()
async def run_benchmark(model: str, benchmark: str, quick_test: bool = True,
                  max_tokens: int = 2048, temperature: float | None = None,
                  stream_timeout: float | None = None, stream_retries: int | None = None,
                  notes: str = "", pause_on_no_answer: bool | None = None) -> dict:
    """Start a benchmark run. Returns run_id — poll get_status, don't block."""
    body: dict = {"model": model, "benchmark": benchmark,
                  "quick_test": quick_test, "max_tokens": max_tokens}
    if temperature is not None:
        body["temperature"] = temperature
    if stream_timeout is not None:
        body["stream_timeout"] = stream_timeout
    if stream_retries is not None:
        body["stream_retries"] = stream_retries
    if notes:
        body["notes"] = notes
    if pause_on_no_answer is not None:
        body["pause_on_no_answer"] = pause_on_no_answer
    return await _api("POST", "/api/run/start", body)


@mcp.tool()
async def run_batch(model: str, benchmarks: list[str], quick_test: bool = True,
              max_tokens: int = 2048, stream_timeout: float | None = None,
              stream_retries: int | None = None, notes: str = "",
              pause_on_no_answer: bool | None = None) -> dict:
    """Run several benchmarks on one model. Returns batch_id."""
    body: dict = {"model": model, "benchmarks": benchmarks,
                  "quick_test": quick_test, "max_tokens": max_tokens}
    if stream_timeout is not None:
        body["stream_timeout"] = stream_timeout
    if stream_retries is not None:
        body["stream_retries"] = stream_retries
    if notes:
        body["notes"] = notes
    if pause_on_no_answer is not None:
        body["pause_on_no_answer"] = pause_on_no_answer
    return await _api("POST", "/api/batch/start", body)


@mcp.tool()
async def get_status(run_id: int) -> dict:
    """Check run progress: status, accuracy, samples done, TPS."""
    return await _api("GET", f"/api/run/{run_id}/status")


@mcp.tool()
async def control_run(run_id: int, action: str) -> dict:
    """Pause, resume, or halt a run. action is pause|resume|halt."""
    action = action.lower()
    if action not in ("pause", "resume", "halt"):
        return {"error": "action must be pause, resume, or halt"}
    if action == "resume":
        return await _api("POST", f"/api/run/{run_id}/resume", body={})
    return await _api("POST", f"/api/run/{run_id}/{action}")


@mcp.tool()
async def retry_failed_samples(run_id: int, api_url: str = "", api_key: str = "",
                         only_skipped: bool = False,
                         failure_types: list[str] | None = None,
                         max_completion_tokens: int | None = None) -> dict:
    """Re-run only the failed samples of a finished run, in place.
    The same run is re-opened for just the failed samples and re-scored — no
    child run is created; history/leaderboard/stats reflect the retry
    automatically. Returns run_id - poll get_status.
    Pass api_url/api_key for cloud-backed parents (keys are never persisted).
    only_skipped=True retries solely the Docker-unavailable skipped samples,
    not genuine failures. failure_types narrows the retry to one or more
    classes: repetition, skipped, no_answer, extraction, execution,
    wrong_answer, other (omit for all failed). max_completion_tokens overrides
    the generation budget for this pass only (e.g. retry truncated no-answer
    samples with more room)."""
    body = {"api_url": api_url, "api_key": api_key, "only_skipped": only_skipped}
    if failure_types:
        body["failure_types"] = failure_types
    if max_completion_tokens is not None:
        body["max_completion_tokens"] = max_completion_tokens
    return await _api("POST", f"/api/run/{run_id}/retry-failed", body=body)


@mcp.tool()
async def resume_queue() -> dict:
    """List runs queued to start, FIFO. Both resumed runs and fresh runs queue
    here — they start one at a time automatically when the active run finishes.
    The list stays empty on an idle server (a resume on idle starts immediately)."""
    return await _api("GET", "/api/resume-queue")


@mcp.tool()
async def cancel_resume(run_id: int) -> dict:
    """Cancel a queued run — remove it from the queue so it never auto-starts.
    The run goes back to a visible, resumable status (PAUSED if it never
    started) and can be resumed again at any time."""
    return await _api("POST", f"/api/run/{run_id}/cancel-resume")


@mcp.tool()
async def move_queued_resume(run_id: int, direction: str) -> dict:
    """Move a queued run up or down in the FIFO queue. direction is 'up'
    (starts sooner) or 'down' (starts later). The queue is adjustable live —
    the freshly-queued run jumps the line, or drops behind earlier runs."""
    direction = (direction or "").lower()
    if direction not in ("up", "down"):
        return {"error": "direction must be 'up' or 'down'"}
    return await _api("POST", f"/api/resume-queue/{run_id}/move", body={"direction": direction})


@mcp.tool()
async def get_results(run_id: int) -> dict:
    """Full run results: summary stats plus per-sample pass/fail."""
    return await _api("GET", f"/api/runs/{run_id}")


@mcp.tool()
async def list_history(limit: int = 20, status: str = "") -> dict:
    """List past runs, newest first. status (e.g. COMPLETED) filters client-side —
    the server has no status filter on /api/runs."""
    params: dict = {"limit": max(1, min(limit, 500))}
    d = await _api("GET", "/api/runs", params=params)
    if status:
        want = status.upper()
        runs = d.get("runs")
        if isinstance(runs, list):
            d = {**d, "runs": [r for r in runs
                               if str(r.get("status", r.get("Status", ""))).upper() == want]}
    return d


@mcp.tool()
async def compare_runs(run_ids: str) -> dict:
    """Compare runs head-to-head. run_ids is comma-separated, e.g. '12,13'."""
    return await _api("GET", "/api/comparison", params={"run_ids": run_ids})


@mcp.tool()
async def get_telemetry() -> dict:
    """Live CPU/RAM/GPU/VRAM stats for the benchmark host."""
    return await _api("GET", "/api/telemetry")


@mcp.tool()
async def set_endpoint(url: str) -> dict:
    """Set the default LLM provider endpoint (e.g. http://127.0.0.1:1234/v1).
    Validated, probed, and saved; runs without an explicit api_url use it.
    Models live in the provider (LM Studio/Ollama) — there is no separate
    model registry, so this plus list_models is the full setup path."""
    return await _api("POST", "/api/provider", {"url": url})


@mcp.tool()
async def get_endpoint() -> dict:
    """Show the saved default provider endpoint."""
    return await _api("GET", "/api/provider")


@mcp.tool()
async def list_models(api_url: str = "") -> dict:
    """Model IDs currently loaded at the provider (default endpoint unless
    api_url is given). Run these names via run_benchmark."""
    params = {"api_url": api_url} if api_url else None
    return await _api("GET", "/api/models", params=params)


@mcp.tool()
async def check_endpoint_health(api_url: str = "") -> dict:
    """Is the LLM backend serving? Times the provider and counts loaded
    models. Call before a big run instead of burning it on a dead backend."""
    params = {"api_url": api_url} if api_url else None
    return await _api("GET", "/api/provider/health", params=params)


@mcp.tool()
async def register_webhook(url: str, events: str = "") -> dict:
    """POST this URL (JSON) when runs finish. Pass a comma-separated list of
    events to also receive run.progress / run.started / run.paused etc.; the
    default is completion only (legacy behavior). Returns an id."""
    body: dict = {"url": url}
    if events:
        body["events"] = [e.strip() for e in events.split(",") if e.strip()]
    return await _api("POST", "/api/webhooks", body)


@mcp.tool()
async def list_webhooks() -> dict:
    """List registered webhooks (URLs masked) with their event subscriptions."""
    return await _api("GET", "/api/webhooks")


@mcp.tool()
async def list_webhook_events() -> dict:
    """Catalog of event ids a webhook can subscribe to."""
    return await _api("GET", "/api/webhooks/events")


@mcp.tool()
async def set_webhook_events(hook_id: str, events: str) -> dict:
    """Replace a webhook's subscriptions with a comma-separated event list."""
    return await _api("PATCH", f"/api/webhooks/{hook_id}",
                body={"events": [e.strip() for e in events.split(",") if e.strip()]})


@mcp.tool()
async def delete_webhook(hook_id: str) -> dict:
    """Remove a webhook by id."""
    return await _api("DELETE", f"/api/webhooks/{hook_id}")


# — Rescore / sample inspector —

@mcp.tool()
async def rescore_preview(run_id: int) -> dict:
    """Check whether a finished run can be re-graded with current scorers."""
    return await _api("GET", f"/api/run/{run_id}/rescore-preview")


@mcp.tool()
async def rescore_run(run_id: int, dry_run: bool = False, include_skipped: bool = False) -> dict:
    """Re-grade a finished run's stored responses WITHOUT calling the model.
    dry_run=True reports the diff without writing. include_skipped also
    re-grades Docker-unavailable skips (stored answers that were never graded).
    Best after a scorer fix."""
    return await _api("POST", f"/api/run/{run_id}/rescore",
                body={"dry_run": dry_run, "include_skipped": include_skipped})


@mcp.tool()
async def sample_meta(run_id: int, sample_id: int) -> dict:
    """Full stored metadata for one sample: usage, ITL, token split, tool calls,
    anti-loop trigger, request messages, scoring details."""
    return await _api("GET", f"/api/runs/{run_id}/samples/{sample_id}/meta")


# — Data maintenance —

@mcp.tool()
async def maintenance_overview() -> dict:
    """Read-only local storage footprint: DB, backups, exports, logs and
    HuggingFace cache. Safe to call at any time."""
    return await _api("GET", "/api/maintenance/overview")


@mcp.tool()
async def run_maintenance(action: str, dry_run: bool = False, confirm: bool = False,
                    keep: int | None = None) -> dict:
    """Preview or run one maintenance action: vacuum, prune_exports,
    prune_backups, hf_prune. Destructive actions need confirm=True;
    dry_run=True always previews. keep=None uses the action's default."""
    body = {"dry_run": dry_run, "confirm": confirm}
    if keep is not None:
        body["keep"] = keep
    return await _api("POST", f"/api/maintenance/{action}", body=body)


# — Scheduled runs —

@mcp.tool()
async def list_schedules() -> dict:
    """List cron-scheduled benchmark runs."""
    return await _api("GET", "/api/schedules")


@mcp.tool()
async def create_schedule(model: str, benchmark: str, cron: str,
                    name: str = "", tz: str = "UTC") -> dict:
    """Create a recurring run. cron is a 5-field expression, e.g. '0 9 * * 1-5'.
    API keys are never stored — scheduled runs use the local/default provider."""
    return await _api("POST", "/api/schedules", body={
        "name": name or None, "model": model, "benchmark": benchmark,
        "cron": cron, "tz": tz,
    })


@mcp.tool()
async def delete_schedule(schedule_id: int) -> dict:
    """Delete a scheduled run by id."""
    return await _api("DELETE", f"/api/schedules/{schedule_id}")


@mcp.tool()
async def run_schedule_now(schedule_id: int) -> dict:
    """Trigger a scheduled run immediately without changing its cron timing."""
    return await _api("POST", f"/api/schedules/{schedule_id}/run-now")


if __name__ == "__main__":
    _require_running_server()
    mcp.run()
