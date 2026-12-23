# MCP tool calls deadlock on the HTTP-mounted endpoint

**Severity:** High
**Source:** Found while verifying the v3.2.2 release gates (frozen `.exe` + source run)
**Status:** Open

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
