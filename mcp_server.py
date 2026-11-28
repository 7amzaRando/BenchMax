#!/usr/bin/env python3
"""BenchMax MCP server — exposes benchmarking as Model Context Protocol tools.

Stdio mode (local apps: Claude Desktop, Cursor, VS Code, OpenCode)::

    .venv\\Scripts\\python mcp_server.py

Remote mode is served by the BenchMax app itself at ``/mcp``
(Streamable HTTP) once the server is running — no extra process.

Requires the BenchMax server (run.bat or ``uvicorn backend.main:app``).
Set BENCHMAX_URL to point elsewhere; BENCHMAX_TOKEN for LAN Bearer auth.
"""

import os

import httpx
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("benchmax")

BASE = os.environ.get("BENCHMAX_URL", "http://127.0.0.1:8000").rstrip("/")
TOKEN = os.environ.get("BENCHMAX_TOKEN", "")


def _headers() -> dict:
    return {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}


def _api(method: str, path: str, body: dict | None = None, params: dict | None = None) -> dict:
    with httpx.Client(base_url=BASE, timeout=60.0, headers=_headers()) as c:
        r = c.request(method, path, json=body, params=params)
        r.raise_for_status()
        data = r.json()
        return data if isinstance(data, dict) else {"result": data}


@mcp.tool()
def list_benchmarks() -> dict:
    """List all 36 built-in BenchMax benchmarks (plus any user-authored custom ones)."""
    return _api("GET", "/api/benchmarks")


@mcp.tool()
def run_benchmark(model: str, benchmark: str, quick_test: bool = True,
                  max_tokens: int = 2048, temperature: float | None = None,
                  stream_timeout: float | None = None, stream_retries: int | None = None) -> dict:
    """Start a benchmark run. Returns run_id — poll get_status, don't block."""
    body: dict = {"model": model, "benchmark": benchmark,
                  "quick_test": quick_test, "max_tokens": max_tokens}
    if temperature is not None:
        body["temperature"] = temperature
    if stream_timeout is not None:
        body["stream_timeout"] = stream_timeout
    if stream_retries is not None:
        body["stream_retries"] = stream_retries
    return _api("POST", "/api/run/start", body)


@mcp.tool()
def run_batch(model: str, benchmarks: list[str], quick_test: bool = True,
              max_tokens: int = 2048, stream_timeout: float | None = None,
              stream_retries: int | None = None) -> dict:
    """Run several benchmarks on one model. Returns batch_id."""
    body: dict = {"model": model, "benchmarks": benchmarks,
                  "quick_test": quick_test, "max_tokens": max_tokens}
    if stream_timeout is not None:
        body["stream_timeout"] = stream_timeout
    if stream_retries is not None:
        body["stream_retries"] = stream_retries
    return _api("POST", "/api/batch/start", body)


@mcp.tool()
def get_status(run_id: int) -> dict:
    """Check run progress: status, accuracy, samples done, TPS."""
    return _api("GET", f"/api/run/{run_id}/status")


@mcp.tool()
def control_run(run_id: int, action: str) -> dict:
    """Pause, resume, or halt a run. action is pause|resume|halt."""
    action = action.lower()
    if action not in ("pause", "resume", "halt"):
        return {"error": "action must be pause, resume, or halt"}
    if action == "resume":
        return _api("POST", f"/api/run/{run_id}/resume", body={})
    return _api("POST", f"/api/run/{run_id}/{action}")


@mcp.tool()
def retry_failed_samples(run_id: int, api_url: str = "", api_key: str = "",
                         only_skipped: bool = False,
                         failure_types: list[str] | None = None) -> dict:
    """Re-run only the failed samples of a finished run, in place.
    The same run is re-opened for just the failed samples and re-scored — no
    child run is created; history/leaderboard/stats reflect the retry
    automatically. Returns run_id - poll get_status.
    Pass api_url/api_key for cloud-backed parents (keys are never persisted).
    only_skipped=True retries solely the Docker-unavailable skipped samples,
    not genuine failures. failure_types narrows the retry to one or more
    classes: repetition, skipped, no_answer, extraction, execution,
    wrong_answer, other (omit for all failed)."""
    body = {"api_url": api_url, "api_key": api_key, "only_skipped": only_skipped}
    if failure_types:
        body["failure_types"] = failure_types
    return _api("POST", f"/api/run/{run_id}/retry-failed", body=body)


@mcp.tool()
def resume_queue() -> dict:
    """List runs queued to start, FIFO. Both resumed runs and fresh runs queue
    here — they start one at a time automatically when the active run finishes.
    The list stays empty on an idle server (a resume on idle starts immediately)."""
    return _api("GET", "/api/resume-queue")


@mcp.tool()
def cancel_resume(run_id: int) -> dict:
    """Cancel a queued run — remove it from the queue so it never auto-starts.
    The run goes back to a visible, resumable status (PAUSED if it never
    started) and can be resumed again at any time."""
    return _api("POST", f"/api/run/{run_id}/cancel-resume")


@mcp.tool()
def move_queued_resume(run_id: int, direction: str) -> dict:
    """Move a queued run up or down in the FIFO queue. direction is 'up'
    (starts sooner) or 'down' (starts later). The queue is adjustable live —
    the freshly-queued run jumps the line, or drops behind earlier runs."""
    direction = (direction or "").lower()
    if direction not in ("up", "down"):
        return {"error": "direction must be 'up' or 'down'"}
    return _api("POST", f"/api/resume-queue/{run_id}/move", body={"direction": direction})


@mcp.tool()
def get_results(run_id: int) -> dict:
    """Full run results: summary stats plus per-sample pass/fail."""
    return _api("GET", f"/api/runs/{run_id}")


@mcp.tool()
def list_history(limit: int = 20, status: str = "") -> dict:
    """List past runs, newest first. status (e.g. COMPLETED) filters client-side —
    the server has no status filter on /api/runs."""
    params: dict = {"limit": max(1, min(limit, 500))}
    d = _api("GET", "/api/runs", params=params)
    if status:
        want = status.upper()
        runs = d.get("runs")
        if isinstance(runs, list):
            d = {**d, "runs": [r for r in runs
                               if str(r.get("status", r.get("Status", ""))).upper() == want]}
    return d


@mcp.tool()
def compare_runs(run_ids: str) -> dict:
    """Compare runs head-to-head. run_ids is comma-separated, e.g. '12,13'."""
    return _api("GET", "/api/comparison", params={"run_ids": run_ids})


@mcp.tool()
def get_telemetry() -> dict:
    """Live CPU/RAM/GPU/VRAM stats for the benchmark host."""
    return _api("GET", "/api/telemetry")


@mcp.tool()
def set_endpoint(url: str) -> dict:
    """Set the default LLM provider endpoint (e.g. http://127.0.0.1:1234/v1).
    Validated, probed, and saved; runs without an explicit api_url use it.
    Models live in the provider (LM Studio/Ollama) — there is no separate
    model registry, so this plus list_models is the full setup path."""
    return _api("POST", "/api/provider", {"url": url})


@mcp.tool()
def get_endpoint() -> dict:
    """Show the saved default provider endpoint."""
    return _api("GET", "/api/provider")


@mcp.tool()
def list_models(api_url: str = "") -> dict:
    """Model IDs currently loaded at the provider (default endpoint unless
    api_url is given). Run these names via run_benchmark."""
    params = {"api_url": api_url} if api_url else None
    return _api("GET", "/api/models", params=params)


@mcp.tool()
def check_endpoint_health(api_url: str = "") -> dict:
    """Is the LLM backend serving? Times the provider and counts loaded
    models. Call before a big run instead of burning it on a dead backend."""
    params = {"api_url": api_url} if api_url else None
    return _api("GET", "/api/provider/health", params=params)


@mcp.tool()
def register_webhook(url: str) -> dict:
    """POST this URL (JSON) whenever a run hits COMPLETED/FAILED/HALTED,
    so you don't have to poll get_status. Returns an id."""
    return _api("POST", "/api/webhooks", {"url": url})


@mcp.tool()
def list_webhooks() -> dict:
    """List registered run-completion webhooks."""
    return _api("GET", "/api/webhooks")


@mcp.tool()
def delete_webhook(hook_id: str) -> dict:
    """Remove a run-completion webhook by id."""
    with httpx.Client(base_url=BASE, timeout=30.0, headers=_headers()) as c:
        r = c.delete(f"/api/webhooks/{hook_id}")
        r.raise_for_status()
        return r.json()


if __name__ == "__main__":
    mcp.run()
