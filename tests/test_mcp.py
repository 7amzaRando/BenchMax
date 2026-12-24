"""MCP surface: tool registration, /mcp route, install-mcp config merge."""
import json

import httpx
import pytest
from httpx import AsyncClient, ASGITransport
from backend.main import app


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        yield c

EXPECTED_TOOLS = {
    "list_benchmarks", "run_benchmark", "run_batch", "get_status",
    "control_run", "retry_failed_samples", "resume_queue", "cancel_resume", "move_queued_resume",
    "get_results", "list_history",
    "compare_runs", "get_telemetry",
    "set_endpoint", "get_endpoint", "list_models", "check_endpoint_health",
    "register_webhook", "list_webhooks", "delete_webhook",
    "list_webhook_events", "set_webhook_events",
    "rescore_preview", "rescore_run", "sample_meta",
    "maintenance_overview", "run_maintenance",
    "list_schedules", "create_schedule", "delete_schedule", "run_schedule_now",
}


def test_all_tools_registered():
    import mcp_server
    tools = mcp_server.mcp._tool_manager._tools
    assert EXPECTED_TOOLS <= set(tools), f"missing: {EXPECTED_TOOLS - set(tools)}"


def test_mcp_route_mounted():
    from backend.main import app
    paths = [getattr(r, "path", "") for r in app.router.routes]
    assert "/mcp" in paths


def test_control_run_rejects_bad_action():
    import asyncio
    from mcp_server import control_run
    assert asyncio.run(control_run("1", "explode"))["error"].startswith("action must be")


def _mock_mcp_httpx(monkeypatch, handler):
    """Swap mcp_server's httpx for a shim whose client routes through handler."""
    import mcp_server

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def request(self, method, path, json=None, params=None):
            return handler(httpx.Request(method, mcp_server.BASE + path,
                                         json=json, params=params))

        def get(self, path):
            return handler(httpx.Request("GET", mcp_server.BASE + path))

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, path, json=None, params=None):
            return handler(httpx.Request(method, mcp_server.BASE + path,
                                         json=json, params=params))

    class _Shim:
        Client = _FakeClient
        AsyncClient = _FakeAsyncClient
        ConnectError = httpx.ConnectError
        ConnectTimeout = httpx.ConnectTimeout

    monkeypatch.setattr(mcp_server, "httpx", _Shim)


async def test_api_reports_stopped_server_clearly(monkeypatch):
    import mcp_server

    def refuse(request):
        raise httpx.ConnectError("connection refused")

    _mock_mcp_httpx(monkeypatch, refuse)
    with pytest.raises(RuntimeError, match="not running"):
        await mcp_server._api("GET", "/api/health")


def test_server_running_probe(monkeypatch):
    import mcp_server

    def healthy(request):
        assert request.url.path == "/api/health"
        return httpx.Response(200, json={"app": "BenchMax", "version": "9.9.9"},
                              request=request)

    _mock_mcp_httpx(monkeypatch, healthy)
    assert mcp_server._server_running() == (True, f"BenchMax 9.9.9 at {mcp_server.BASE}")

    def refuse(request):
        raise httpx.ConnectError("connection refused")

    _mock_mcp_httpx(monkeypatch, refuse)
    running, detail = mcp_server._server_running()
    assert running is False and "ConnectError" in detail


def test_stdio_requires_running_server(monkeypatch, capsys):
    import mcp_server

    monkeypatch.setattr(mcp_server, "_server_running",
                        lambda: (False, "ConnectError: connection refused"))
    with pytest.raises(SystemExit) as exc:
        mcp_server._require_running_server()
    assert exc.value.code == 1
    assert "no BenchMax server is running" in capsys.readouterr().err

    monkeypatch.setattr(mcp_server, "_server_running", lambda: (True, "ok"))
    mcp_server._require_running_server()  # running server: no exit


def test_get_mcp_info_shape():
    from backend.operations import get_mcp_info
    d = get_mcp_info()
    assert d["mounted"] is True
    assert d["endpoint"] == "/mcp"
    assert "run_benchmark" in d["tools"]
    assert d["stdio_command"][-1].endswith("mcp_server.py")
    assert "install-mcp" in d["install_command"]


def test_get_mcp_info_frozen_has_no_stdio(monkeypatch):
    """A packaged build has no interpreter/file to run over stdio."""
    import sys
    from backend.operations import get_mcp_info
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    d = get_mcp_info()
    assert d["stdio_command"] == []
    assert d["endpoint"] == "/mcp"


def test_install_mcp_configs_frozen_uses_http_and_exe_dir(tmp_path, monkeypatch):
    import sys
    from backend import config
    from backend.ops.update import install_mcp_configs
    exe_dir = tmp_path / "app"
    exe_dir.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(config, "EXE_DIR", exe_dir)
    wrote = install_mcp_configs(
        "http://127.0.0.1:9000", clients=["all"],
        home=str(tmp_path / "home"), appdata=str(tmp_path / "appdata"))
    # Claude Desktop has no reliable HTTP MCP support in a frozen build.
    assert set(wrote) == {"opencode", "cursor", "vscode"}
    cfg = json.loads((exe_dir / "opencode.json").read_text())
    assert cfg["mcp"]["benchmax"]["type"] == "remote"
    assert cfg["mcp"]["benchmax"]["url"] == "http://127.0.0.1:9000/mcp"


def test_mcp_base_url_follows_actual_port(monkeypatch):
    import mcp_server
    monkeypatch.delenv("BENCHMAX_URL", raising=False)
    monkeypatch.setenv("BENCHMAX_HOST", "127.0.0.1")
    monkeypatch.setenv("BENCHMAX_PORT", "9123")
    assert mcp_server._base_url() == "http://127.0.0.1:9123"
    monkeypatch.setenv("BENCHMAX_URL", "http://example.test:1234/")
    assert mcp_server._base_url() == "http://example.test:1234"


async def test_mcp_info_endpoint(client):
    r = await client.get("/api/mcp/info")
    assert r.status_code == 200
    d = r.json()
    assert d["mounted"] is True and isinstance(d["tools"], list)


def test_merge_config_write_and_uninstall(tmp_path):
    from backend.ops.update import _merge_mcp_config
    cfg = tmp_path / "sub" / "mcp.json"
    _merge_mcp_config(cfg, "mcpServers", "benchmax", {"command": "py"})
    data = json.loads(cfg.read_text())
    assert data["mcpServers"]["benchmax"] == {"command": "py"}
    # Existing entries from other servers survive the merge.
    data["mcpServers"]["other"] = {"command": "x"}
    cfg.write_text(json.dumps(data))
    _merge_mcp_config(cfg, "mcpServers", "benchmax", {}, uninstall=True)
    data = json.loads(cfg.read_text())
    assert "benchmax" not in data["mcpServers"]
    assert data["mcpServers"]["other"] == {"command": "x"}


def test_merge_config_recovers_corrupt_file(tmp_path):
    from backend.ops.update import _merge_mcp_config
    cfg = tmp_path / "mcp.json"
    cfg.write_text("not json{{{")
    _merge_mcp_config(cfg, "mcpServers", "benchmax", {"command": "py"})
    assert json.loads(cfg.read_text())["mcpServers"]["benchmax"] == {"command": "py"}


def test_install_mcp_configs_end_to_end(tmp_path):
    import pytest
    from backend.ops.update import install_mcp_configs
    home = tmp_path / "home"
    proj = tmp_path / "proj"
    srv = tmp_path / "mcp_server.py"
    srv.write_text("# stub")
    wrote = install_mcp_configs("http://127.0.0.1:8000", clients=["all"],
                                server_py=str(srv), python_exe="py",
                                home=str(home), appdata="", project_root=str(proj))
    assert set(wrote) == {"claude", "opencode", "cursor", "vscode"}
    claude = json.loads((home / "claude_desktop_config.json").read_text())
    assert claude["mcpServers"]["benchmax"]["args"] == [str(srv)]
    opin = json.loads((proj / "opencode.json").read_text())
    assert opin["mcp"]["benchmax"]["type"] == "local"
    # Uninstall removes benchmax but keeps the files.
    install_mcp_configs("http://127.0.0.1:8000", clients=["all"], uninstall=True,
                        server_py=str(srv), python_exe="py",
                        home=str(home), appdata="", project_root=str(proj))
    claude = json.loads((home / "claude_desktop_config.json").read_text())
    assert "benchmax" not in claude["mcpServers"]
    with pytest.raises(ValueError):
        install_mcp_configs("http://x", clients=["notanapp"], server_py=str(srv),
                            home=str(home), project_root=str(proj))


async def test_mcp_install_endpoint(client, monkeypatch):
    import backend.api as api_mod
    seen = {}

    def fake_install(base, clients=("all",), remote=False, uninstall=False, **kw):
        seen.update(base=base, clients=clients, remote=remote, uninstall=uninstall)
        return {"claude": "C:/fake/claude.json"}

    monkeypatch.setattr(api_mod, "install_mcp_configs", fake_install)
    r = await client.post("/api/mcp/install",
                          json={"clients": ["claude"], "url": "http://127.0.0.1:8000"})
    assert r.status_code == 200
    d = r.json()
    assert d["configs"] == {"claude": "C:/fake/claude.json"}
    assert seen == {"base": "http://127.0.0.1:8000", "clients": ["claude"],
                    "remote": False, "uninstall": False}

    def boom(*a, **kw):
        raise ValueError("Unknown MCP client(s): nope.")

    monkeypatch.setattr(api_mod, "install_mcp_configs", boom)
    r = await client.post("/api/mcp/install", json={"clients": ["nope"]})
    assert r.status_code == 400


async def test_mounted_mcp_tool_calls_do_not_deadlock(monkeypatch):
    """Regression (mcp-self-call-deadlock): tool execution through the mounted
    /mcp endpoint must return. The tools call the REST API over TCP on the
    same event loop; a synchronous client blocked that loop until timeout.
    Runs a real uvicorn server in this process/loop and calls tools over
    Streamable HTTP, exactly like the frozen/source reproduction."""
    import asyncio
    import socket
    from unittest.mock import AsyncMock

    import uvicorn
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    import mcp_server
    from backend.main import app

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    base = f"http://127.0.0.1:{port}"
    monkeypatch.setattr(mcp_server, "BASE", base)

    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="warning",
        lifespan="on"))
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.1)
        assert server.started, "uvicorn test server did not start"

        async def call_tool(session, name, args=None):
            result = await asyncio.wait_for(
                session.call_tool(name, args or {}), timeout=30)
            assert not result.isError, f"{name} returned an error: {result.content}"
            return json.loads(result.content[0].text)

        async with streamable_http_client(f"{base}/mcp") as (read, write, _sid):
            async with ClientSession(read, write) as session:
                await session.initialize()
                benchmarks = await call_tool(session, "list_benchmarks")
                assert isinstance(benchmarks.get("benchmarks"), list)
                assert benchmarks["benchmarks"], "expected a non-empty benchmark list"

                # Mutating tool (mocked at the transport seam): still must
                # round-trip through the mounted endpoint without hanging.
                fake = AsyncMock(return_value={"run_id": 7, "message": "queued"})
                monkeypatch.setattr(mcp_server, "_api", fake)
                out = await call_tool(session, "run_benchmark", {
                    "model": "m", "benchmark": "HumanEval"})
                assert out == {"run_id": 7, "message": "queued"}
                fake.assert_awaited_once()
                assert fake.await_args.args[0] == "POST"
                assert fake.await_args.args[1] == "/api/run/start"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=15)
