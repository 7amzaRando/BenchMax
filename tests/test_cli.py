"""Behavioral tests for cli.py — no server required.

Covers the failure modes found in audit: model-queue --wait spinning forever
on terminal states it didn't recognize, and `results` rendering the wrong key
(PASS on every ❌ sample). Both live in cli.py's blind spot, so they get
direct coverage here.
"""

import cli


class _FakeResp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class _FakeClient:
    """Scripted /api/model-queue/active responses; pops one per GET."""

    def __init__(self, queue_payloads):
        self._queue = list(queue_payloads)

    def get(self, path, params=None):
        if path == "/api/model-queue/active":
            return _FakeResp(self._queue.pop(0))
        raise AssertionError(f"unexpected GET {path}")


class TestPollQueue:
    def _run_poll(self, monkeypatch, payloads, capsys):
        client = _FakeClient(payloads)
        result = cli._poll_queue(client, interval=0)
        return result, capsys.readouterr().out

    def test_terminates_on_failed(self, monkeypatch, capsys):
        result, out = self._run_poll(monkeypatch, [
            {"status": "running", "current_model_index": 0, "total_models": 2, "current_benchmark": "BFCL"},
            {"status": "failed", "current_model_index": 0, "total_models": 2, "current_benchmark": ""},
        ], capsys)
        assert result["status"] == "failed"

    def test_terminates_on_idle(self, monkeypatch, capsys):
        # Post-halt/post-failure cleanup leaves status="idle" — this was the
        # infinite-loop case (idle not in the old terminal set).
        result, _ = self._run_poll(monkeypatch, [{"status": "idle"}], capsys)
        assert result["status"] == "idle"

    def test_terminates_on_halted(self, monkeypatch, capsys):
        result, _ = self._run_poll(monkeypatch, [{"status": "halted"}], capsys)
        assert result["status"] == "halted"

    def test_terminates_on_completed(self, monkeypatch, capsys):
        result, _ = self._run_poll(monkeypatch, [
            {"status": "running", "current_model_index": 0, "total_models": 1},
            {"status": "running", "current_model_index": 1, "total_models": 1},
            {"status": "completed", "current_model_index": 1, "total_models": 1},
        ], capsys)
        assert result["status"] == "completed"


class _ResultsClient:
    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, path, params=None):
        assert path.startswith("/api/runs/")
        return _FakeResp(self._payload)


class TestCmdResults:
    def _run(self, monkeypatch, payload, capsys):
        monkeypatch.setattr(cli, "_client", lambda server: _ResultsClient(payload))
        monkeypatch.setattr(cli, "_json_mode", False)
        args = type("A", (), {"server": "http://127.0.0.1:8000", "run_id": 1})()
        cli.cmd_results(args)
        return capsys.readouterr().out

    def test_pass_and_fail_rows(self, monkeypatch, capsys):
        out = self._run(monkeypatch, {
            "summary": {"status": "COMPLETED"},
            "samples": [
                {"Task": "HumanEval/0", "Correct": "✅", "TPS": 100, "Tokens": 500},
                {"Task": "HumanEval/1", "Correct": "❌", "TPS": 90, "Tokens": 400},
            ],
        }, capsys)
        assert "HumanEval/0" in out
        assert "HumanEval/1" in out
        # ✅ → PASS, ❌ → FAIL (previously every row printed PASS)
        lines = [l for l in out.splitlines() if "HumanEval/" in l]
        assert "PASS" in lines[0] and "FAIL" not in lines[0]
        assert "FAIL" in lines[1] and "PASS" not in lines[1]

    def test_missing_task_key_renders_placeholder(self, monkeypatch, capsys):
        out = self._run(monkeypatch, {
            "summary": {},
            "samples": [{"Correct": "✅", "TPS": 0, "Tokens": 0}],
        }, capsys)
        assert "?" in out


class TestRunNotesFlag:
    def test_notes_parsed_on_start_commands(self):
        parser = cli.build_parser()
        note = "KV cache: Q8_0 · Batch size: 512"
        run = parser.parse_args(["run", "--model", "m", "--benchmark", "HumanEval", "--notes", note])
        assert run.notes == note
        batch = parser.parse_args(["batch", "--model", "m", "--benchmarks", "HumanEval", "--notes", note])
        assert batch.notes == note
        queue = parser.parse_args(["model-queue", "--models", "m", "--benchmarks", "HumanEval", "--notes", note])
        assert queue.notes == note
        resume = parser.parse_args(["resume", "--run-id", "7", "--notes", note])
        assert resume.notes == note

    def test_notes_default_empty_and_in_request_body(self):
        parser = cli.build_parser()
        args = parser.parse_args(["run", "--model", "m", "--benchmark", "HumanEval"])
        assert args.notes == ""
        body = cli._build_run_body(args, saved={"api_url": "http://127.0.0.1:1234/v1", "api_key": ""})
        assert body["notes"] == ""
        args.notes = "KV cache: F16"
        body = cli._build_run_body(args, saved={"api_url": "http://127.0.0.1:1234/v1", "api_key": ""})
        assert body["notes"] == "KV cache: F16"

    def test_pause_on_no_answer_is_opt_in(self):
        parser = cli.build_parser()
        saved = {"api_url": "http://127.0.0.1:1234/v1", "api_key": ""}
        args = parser.parse_args(["run", "--model", "m", "--benchmark", "HumanEval"])
        assert args.pause_on_no_answer is None
        assert "pause_on_no_answer" not in cli._build_run_body(args, saved=saved)
        args = parser.parse_args(
            ["run", "--model", "m", "--benchmark", "HumanEval", "--pause-on-no-answer"])
        assert cli._build_run_body(args, saved=saved)["pause_on_no_answer"] is True
