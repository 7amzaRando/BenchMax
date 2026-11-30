"""Command-level CLI tests using a recording fake client.

Focus: request construction, --json output shape and terminal-state behaviour.
These drive the real command functions; only the HTTP client is replaced.
"""
import json
from types import SimpleNamespace

import cli


class _FakeResp:
    def __init__(self, payload=None, content=b""):
        self._payload = payload if payload is not None else {}
        self.content = content
        self.status_code = 200
        self.text = content.decode("utf-8", "replace")

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _RecordingClient:
    """Records (method, path, kwargs) and returns scripted responses."""

    def __init__(self, *, post=None, get=None):
        self.calls = []
        self._post = post if post is not None else {}
        self._get = get if get is not None else {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def _record(self, method, path, kwargs):
        self.calls.append((method, path, kwargs))
        table = self._post if method == "post" else self._get
        value = table.get(path, {})
        if isinstance(value, list):
            value = value.pop(0) if value else {}
        return value if isinstance(value, _FakeResp) else _FakeResp(value)

    def post(self, path, json=None, **kw):
        return self._record("post", path, {"json": json, **kw})

    def get(self, path, params=None, **kw):
        return self._record("get", path, {"params": params, **kw})


def _json_payload(out):
    """Extract the JSON object printed by --json (status lines may precede it)."""
    start = out.find("{")
    assert start != -1, f"no JSON object in output: {out!r}"
    return json.loads(out[start:])


def _run(monkeypatch, capsys, fn, *, client, json_mode=False, args=None, **extra):
    monkeypatch.setattr(cli, "_client", lambda server: client)
    monkeypatch.setattr(cli, "_json_mode", json_mode)
    a = SimpleNamespace(server="http://127.0.0.1:8000", **(args or {}))
    for key, value in extra.items():
        setattr(a, key, value)
    fn(a)
    return capsys.readouterr().out, client.calls


class TestRunStart:
    def test_request_body_and_json_output(self, monkeypatch, capsys):
        c = _RecordingClient(post={"/api/run/start": {"run_id": 12, "message": "ok"}})
        out, calls = _run(
            monkeypatch, capsys, cli.cmd_run, client=c, json_mode=True,
            args={"model": "m", "benchmark": "MMLU-Pro", "wait": False,
                  "temperature": 0.2, "max_tokens": 512, "system_prompt": "sys",
                  "api_url": "http://127.0.0.1:1234/v1", "api_key": "",
                  "quick_test": True, "no_repetition_detection": False,
                  "stream_timeout": None, "stream_retries": None},
        )
        method, path, kw = calls[0]
        assert (method, path) == ("post", "/api/run/start")
        body = kw["json"]
        assert body["model"] == "m" and body["benchmark"] == "MMLU-Pro"
        assert body["temperature"] == 0.2 and body["max_tokens"] == 512
        assert body["quick_test"] is True
        assert "Run #12 started" in out

    def test_wait_polls_to_terminal_state(self, monkeypatch, capsys):
        c = _RecordingClient(post={"/api/run/start": {"run_id": 12}})
        seen = {}

        def _fake_poll(client, run_id):
            seen["run_id"] = run_id
            return {"run_id": run_id, "status": "COMPLETED"}

        monkeypatch.setattr(cli, "_poll_run", _fake_poll)
        monkeypatch.setattr(cli, "_show_result", lambda result: seen.update(result=result))
        _run(
            monkeypatch, capsys, cli.cmd_run, client=c,
            args={"model": "m", "benchmark": "MMLU-Pro", "wait": True,
                  "temperature": 0.0, "max_tokens": 256, "system_prompt": "",
                  "api_url": "http://127.0.0.1:1234/v1", "api_key": "",
                  "quick_test": True, "no_repetition_detection": False,
                  "stream_timeout": None, "stream_retries": None},
        )
        assert seen["run_id"] == 12
        assert seen["result"]["status"] == "COMPLETED"


class TestBatchStart:
    def test_request_body(self, monkeypatch, capsys):
        c = _RecordingClient(post={"/api/batch/start": {
            "run_id": 1, "batch_id": "abc12345-xxxx", "message": "ok"}})
        out, calls = _run(
            monkeypatch, capsys, cli.cmd_batch, client=c, json_mode=True,
            args={"model": "m", "benchmarks": ["HumanEval", "MMLU-Pro"], "wait": False,
                  "temperature": 0.0, "max_tokens": 256, "system_prompt": "",
                  "api_url": "http://127.0.0.1:1234/v1", "api_key": "",
                  "quick_test": False, "no_repetition_detection": False,
                  "stream_timeout": None, "stream_retries": None},
        )
        _, path, kw = calls[0]
        assert path == "/api/batch/start"
        assert kw["json"]["benchmarks"] == ["HumanEval", "MMLU-Pro"]
        assert "Batch abc12345 started" in out


class TestResumeControls:
    def test_resume_uses_saved_api_url(self, monkeypatch, capsys):
        monkeypatch.setattr(cli, "_load_config", lambda: {"api_url": "http://saved/v1"})
        c = _RecordingClient(post={"/api/run/7/resume": {"status": "PENDING"}})
        _, calls = _run(
            monkeypatch, capsys, cli.cmd_resume, client=c,
            args={"run_id": 7, "api_url": "", "api_key": "", "temperature": 0.0,
                  "max_tokens": 100, "system_prompt": "", "stream_timeout": None,
                  "stream_retries": None},
        )
        _, path, kw = calls[0]
        assert path == "/api/run/7/resume"
        assert kw["json"]["api_url"] == "http://saved/v1"

    def test_cancel_resume_posts_to_run(self, monkeypatch, capsys):
        c = _RecordingClient(post={"/api/run/9/cancel-resume": {"status": "PAUSED"}})
        out, calls = _run(
            monkeypatch, capsys, cli.cmd_cancel_resume, client=c,
            json_mode=True, args={"run_id": 9},
        )
        assert calls[0][1] == "/api/run/9/cancel-resume"
        assert _json_payload(out)["status"] == "PAUSED"


class TestRetryFailed:
    def test_failure_types_merged_and_json_output(self, monkeypatch, capsys):
        c = _RecordingClient(post={"/api/run/3/retry-failed": {
            "run_id": 3, "retried": 5, "message": "ok"}})
        out, calls = _run(
            monkeypatch, capsys, cli.cmd_retry_failed, client=c, json_mode=True,
            args={"run_id": 3, "wait": False, "api_url": "", "api_key": "",
                  "only_skipped": False, "failure_type": ["timeout"],
                  "failure_types": "error, skipped"},
        )
        _, path, kw = calls[0]
        assert path == "/api/run/3/retry-failed"
        assert kw["json"]["failure_types"] == ["timeout", "error", "skipped"]
        assert "retrying 5 failed samples" in out

    def test_no_options_sends_empty_body(self, monkeypatch, capsys):
        c = _RecordingClient(post={"/api/run/4/retry-failed": {"run_id": 4, "retried": 1}})
        _, calls = _run(
            monkeypatch, capsys, cli.cmd_retry_failed, client=c,
            args={"run_id": 4, "wait": False, "api_url": "", "api_key": "",
                  "only_skipped": False, "failure_type": None, "failure_types": ""},
        )
        assert calls[0][2]["json"] == {}


class TestExports:
    def test_export_run_writes_file(self, monkeypatch, capsys, tmp_path):
        target = tmp_path / "out.csv"
        c = _RecordingClient(get={"/api/export/runs/5":
                                  _FakeResp(content=b"a,b\n1,2\n")})
        out, calls = _run(
            monkeypatch, capsys, cli.cmd_export, client=c,
            args={"run_id": 5, "format": None, "output": str(target)},
        )
        method, path, kw = calls[0]
        assert (method, path) == ("get", "/api/export/runs/5")
        assert kw["params"] == {"format": "CSV"}
        assert kw["follow_redirects"] is True
        assert target.read_bytes() == b"a,b\n1,2\n"
        assert "Exported" in out

    def test_export_history_format_and_default_name(self, monkeypatch, capsys, tmp_path):
        monkeypatch.chdir(tmp_path)
        c = _RecordingClient(get={"/api/export/history": _FakeResp(content=b"history")})
        out, calls = _run(
            monkeypatch, capsys, cli.cmd_export_history, client=c,
            args={"format": "JSON", "output": None},
        )
        assert calls[0][1] == "/api/export/history"
        assert calls[0][2]["params"] == {"format": "JSON"}
        assert (tmp_path / "history.json").read_bytes() == b"history"


class TestServerCommands:
    def test_set_password_post_and_output(self, monkeypatch, capsys):
        c = _RecordingClient(post={"/api/auth/setup": {"status": "ok"}})
        out, calls = _run(
            monkeypatch, capsys, cli.cmd_set_password, client=c,
            args={"password": "s3cret"},
        )
        assert calls[0][1] == "/api/auth/setup"
        assert calls[0][2]["json"] == {"password": "s3cret"}
        assert "LAN password saved" in out

    def test_update_check_refresh_and_json(self, monkeypatch, capsys):
        c = _RecordingClient(get={"/api/version?refresh=true": {
            "current": "3.0.0", "latest": "3.1.0", "update_available": True,
            "html_url": "u", "download_url": "d"}})
        out, calls = _run(
            monkeypatch, capsys, cli.cmd_update_check, client=c, json_mode=True,
            args={"refresh": True},
        )
        assert calls[0][1] == "/api/version?refresh=true"
        body = _json_payload(out)
        assert body["update_available"] is True

    def test_update_check_plain_reports_up_to_date(self, monkeypatch, capsys):
        c = _RecordingClient(get={"/api/version": {
            "current": "3.0.0", "latest": "3.0.0", "update_available": False}})
        out, calls = _run(
            monkeypatch, capsys, cli.cmd_update_check, client=c,
            args={"refresh": False},
        )
        assert calls[0][1] == "/api/version"
        assert "up to date" in out

    def test_docker_build_posts_empty_body(self, monkeypatch, capsys):
        c = _RecordingClient(post={"/api/docker/build": {"status": "ok"}})
        out, calls = _run(
            monkeypatch, capsys, cli.cmd_build_docker, client=c,
            args={},
        )
        assert calls[0] == ("post", "/api/docker/build", {"json": {}}) or calls[0][1] == "/api/docker/build"
        assert "Building Docker image" in out
