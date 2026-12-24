# MCP tool calls deadlock on the HTTP-mounted endpoint

**Severity:** High
**Source:** Found while verifying the v3.2.2 release gates (frozen `.exe` + source run)
**Status:** Fixed (2026-12-23)

## Issue Description

Calling any tool through the mounted `/mcp` (Streamable HTTP) endpoint hangs until the
HTTP client times out. The MCP session itself works: `initialize` succeeds and `tools/list`
returns all 31 tools. Only tool execution hangs.

## Evidence

- Frozen `BenchMax.exe` on port 8123: MCP client lists 31 tools, then
  `call_tool("list_benchmarks")` hangs exactly 60s (the `httpx` timeout in
  `mcp_server._api`) and the session is terminated.
- Reproduced identically against a source-mode server on port 8124, so it is not
  frozen-specific and not caused by the audit branch.
- `GET /api/benchmarks` from outside answers in ~112 ms, so the endpoint is fine.

## Root Cause

`mcp_server._api()` is a synchronous `httpx` call. The mounted MCP server runs in the
same uvicorn process/event loop as the REST API it is calling, so the tool blocks the loop
that would have to serve its own request: a self-call deadlock until the 60s timeout.

## Scope / Options

- Make `_api` async (`httpx.AsyncClient`) and convert the tools to `async def`, or
- Execute the synchronous tools in a worker thread, or
- Call the `backend.ops` layer directly instead of looping back over HTTP (bigger, but
  removes the whole class).

The stdio entrypoint (`mcp_server.py` run by an external client) has no such loop and is
unaffected.

## Acceptance Criteria

- `list_benchmarks` (and a mutating tool, mocked) return through the mounted `/mcp`
  endpoint within the client timeout.
- Tool behavior over stdio is unchanged.
- A regression test exercises a tool call through the in-process ASGI app.

## Notes

Not one of the 85 findings of the 2026-12-23 audit: the audit checked static wiring, not
runtime self-calls.

## SWE Comment (2026-12-23)

- **What was wrong:** `mcp_server._api()` used synchronous httpx. The mounted
  `/mcp` server shares the uvicorn event loop with the REST API it calls, so a
  tool call blocked the loop that had to serve its own request until the 60 s
  client timeout.
- **What was tried/changed:** converted `_api` to `httpx.AsyncClient` and all
  31 tools to `async def` awaiting it (`mcp_server.py`). Stdio mode is the
  same code path over a real socket to the separate server process and is
  unchanged in behavior (tools were already thin HTTP wrappers; only the
  transport call is now awaited).
- **Verification:** new `test_mounted_mcp_tool_calls_do_not_deadlock` starts a
  real uvicorn server in-process and calls `list_benchmarks` plus a mocked
  mutating tool (`run_benchmark`) through the mounted Streamable HTTP
  endpoint; both return well within timeout. Updated the direct-call MCP
  tests (async tools) and the retry-failed MCP test. Full MCP suite green.
- **Residual:** none known for the mounted path. Frozen-build verification of
  the mounted endpoint belongs to the BM-AUD-020c release smoke.
