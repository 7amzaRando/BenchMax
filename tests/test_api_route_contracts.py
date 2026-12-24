"""HTTP-level contract tests for API routes that had no route-level coverage.

Covers (via ASGI transport, never a real socket):
- model-queue start/halt/skip/resume (201/200 + 400/409)
- resume queue list / move, cancel-resume (200 + 404/409)
- export batch/selected/markdown/leaderboard/comparison (200 file + 404)
- leaderboard clear, comparison, docker status, LAN switch, HF token,
  dataset install / install-all

Every external dependency (LM Studio, Docker, HF downloads, the LAN flag
files) is mocked, so the tests are fast and offline. The shared conftest
redirects the database to a per-session tmp SQLite file.
"""
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from backend.main import app


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        yield c


@pytest.fixture
async def remote_client():
    """A non-loopback peer (LAN address) for the middleware/auth paths."""
    transport = ASGITransport(app=app, client=("203.0.113.9", 12345))
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        yield c


def _seed_run(status="COMPLETED"):
    from backend.database import Run, get_db
    with get_db() as db:
        run = Run(model_name="m", benchmark_name="MMLU-Pro", status=status,
                  current_index=1, total_samples=1, parameters='{"quick_test": true}')
        db.add(run)
        db.commit()
        db.refresh(run)
        return run.id


# --- model queue ------------------------------------------------------------

class TestModelQueue:
    @pytest.mark.asyncio
    async def test_start_201(self, client):
        with patch("backend.api.start_model_queue",
                   return_value=("q-1", "Model queue started.")):
            resp = await client.post("/api/model-queue/start", json={
                "models": ["m"], "benchmarks": ["MMLU-Pro"],
                "api_url": "http://127.0.0.1:1234/v1"})
        assert resp.status_code == 201
        assert resp.json() == {"queue_id": "q-1", "message": "Model queue started."}

    @pytest.mark.asyncio
    async def test_start_409_when_already_running(self, client):
        with patch("backend.api.start_model_queue",
                   return_value=(None, "A model queue is already running.")):
            resp = await client.post("/api/model-queue/start", json={
                "models": ["m"], "benchmarks": ["MMLU-Pro"],
                "api_url": "http://127.0.0.1:1234/v1"})
        assert resp.status_code == 409
        assert "already running" in resp.json()["detail"]["message"]

    @pytest.mark.asyncio
    async def test_start_400_on_bad_selection(self, client):
        with patch("backend.api.start_model_queue",
                   return_value=(None, "No models selected.")):
            resp = await client.post("/api/model-queue/start", json={
                "models": [], "benchmarks": [],
                "api_url": "http://127.0.0.1:1234/v1"})
        assert resp.status_code == 400
        assert resp.json()["detail"]["message"] == "No models selected."

    @pytest.mark.asyncio
    async def test_halt_200_and_409(self, client):
        with patch("backend.api.halt_model_queue", return_value="Model queue halted."):
            ok = await client.post("/api/model-queue/halt")
        assert ok.status_code == 200
        assert ok.json() == {"status": "Model queue halted."}
        with patch("backend.api.halt_model_queue", return_value="No active model queue."):
            noop = await client.post("/api/model-queue/halt")
        assert noop.status_code == 409

    @pytest.mark.asyncio
    async def test_skip_200_and_409(self, client):
        with patch("backend.api.skip_current_model", return_value="Skipping current model."):
            ok = await client.post("/api/model-queue/skip")
        assert ok.status_code == 200
        with patch("backend.api.skip_current_model", return_value="No active model queue."):
            noop = await client.post("/api/model-queue/skip")
        assert noop.status_code == 409

    @pytest.mark.asyncio
    async def test_resume_200_and_409(self, client):
        with patch("backend.api.resume_model_queue", return_value=("q-2", "Resumed queue.")):
            ok = await client.post("/api/model-queue/resume", json={})
        assert ok.status_code == 200
        assert ok.json()["queue_id"] == "q-2"
        with patch("backend.api.resume_model_queue", return_value=(None, "Nothing to resume.")):
            noop = await client.post("/api/model-queue/resume", json={})
        assert noop.status_code == 409
        assert noop.json()["detail"]["message"] == "Nothing to resume."


# --- resume queue -----------------------------------------------------------

class TestResumeQueue:
    @pytest.mark.asyncio
    async def test_list_empty(self, client):
        resp = await client.get("/api/resume-queue")
        assert resp.status_code == 200
        assert resp.json() == {"queue": []}

    @pytest.mark.asyncio
    async def test_move_200(self, client):
        from backend.ops import state as _state
        with _state._resume_queue_lock:
            _state._resume_queue.extend([{"run_id": 101}, {"run_id": 102}])
        with patch("backend.ops.queue_store.move", return_value="ok"):
            resp = await client.post("/api/resume-queue/102/move", json={"direction": "up"})
        assert resp.status_code == 200
        assert "moved up" in resp.json()["status"]
        with _state._resume_queue_lock:
            assert [e["run_id"] for e in _state._resume_queue] == [102, 101]

    @pytest.mark.asyncio
    async def test_move_409_when_not_queued(self, client):
        resp = await client.post("/api/resume-queue/999999999/move", json={"direction": "up"})
        assert resp.status_code == 409
        assert "not queued" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_move_409_on_bad_direction(self, client):
        resp = await client.post("/api/resume-queue/1/move", json={"direction": "sideways"})
        assert resp.status_code == 409
        assert "direction" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_cancel_200_restores_previous_status(self, client):
        from backend.database import Run, get_db
        from backend.ops import state as _state
        rid = _seed_run(status="PENDING")
        with _state._resume_queue_lock:
            _state._resume_queue.append(
                {"run_id": rid, "previous_status": "PAUSED"})
        resp = await client.post(f"/api/run/{rid}/cancel-resume")
        assert resp.status_code == 200
        assert "will not start" in resp.json()["status"]
        with get_db() as db:
            assert db.query(Run).filter(Run.id == rid).first().status == "PAUSED"

    @pytest.mark.asyncio
    async def test_cancel_404_missing_run(self, client):
        resp = await client.post("/api/run/999999999/cancel-resume")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_cancel_409_when_not_queued(self, client):
        rid = _seed_run(status="COMPLETED")
        resp = await client.post(f"/api/run/{rid}/cancel-resume")
        assert resp.status_code == 409
        assert "not queued" in resp.json()["detail"]


# --- exports ----------------------------------------------------------------

class TestExports:
    @pytest.fixture
    def export_file(self, tmp_path):
        path = tmp_path / "export.csv"
        path.write_bytes(b"a,b\n1,2\n")
        return path

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("path", "svc_name"), [
        ("/api/export/batch/batch-1", "export_batch_results"),
        ("/api/export/selected?run_ids=1", "export_selected_runs"),
        ("/api/export/history/markdown", "export_all_history_markdown"),
        ("/api/export/leaderboard", "export_leaderboard"),
        ("/api/export/comparison?run_ids=1", "export_comparison"),
        ("/api/export/runs/1/markdown", "export_run_markdown"),
    ])
    async def test_404_when_nothing_to_export(self, client, path, svc_name):
        with patch(f"backend.api.{svc_name}", return_value=(None, "Nothing to export.")):
            resp = await client.get(path)
        assert resp.status_code == 404

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("path", "svc_name"), [
        ("/api/export/batch/batch-1", "export_batch_results"),
        ("/api/export/selected?run_ids=1", "export_selected_runs"),
        ("/api/export/history/markdown", "export_all_history_markdown"),
        ("/api/export/leaderboard", "export_leaderboard"),
        ("/api/export/comparison?run_ids=1", "export_comparison"),
        ("/api/export/runs/1/markdown", "export_run_markdown"),
    ])
    async def test_200_returns_file(self, client, export_file, path, svc_name):
        with patch(f"backend.api.{svc_name}", return_value=(str(export_file), "ok")):
            resp = await client.get(path)
        assert resp.status_code == 200
        assert resp.content == b"a,b\n1,2\n"


# --- leaderboard / comparison ----------------------------------------------

class TestLeaderboardAndComparison:
    @pytest.mark.asyncio
    async def test_clear_requires_confirmation_text(self, client):
        _seed_run(status="COMPLETED")
        resp = await client.post("/api/leaderboard/clear", json={"confirm_text": "nope"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "Type CONFIRM to clear all history."
        # Nothing was deleted.
        assert (await client.get("/api/runs")).json()["total"] == 1

    @pytest.mark.asyncio
    async def test_clear_with_confirm(self, client):
        _seed_run(status="COMPLETED")
        resp = await client.post("/api/leaderboard/clear", json={"confirm_text": "CONFIRM"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "All history cleared."
        assert (await client.get("/api/runs")).json()["total"] == 0

    @pytest.mark.asyncio
    async def test_comparison_empty_selection(self, client):
        resp = await client.get("/api/comparison")
        assert resp.status_code == 200
        assert resp.json() == {"accuracy": [], "latency": [], "tokens": []}


# --- environment / settings routes -----------------------------------------

class TestSettingsRoutes:
    @pytest.mark.asyncio
    async def test_docker_status(self, client):
        fake = {"available": True, "image_exists": False, "message": "ok"}
        with patch("backend.api.get_docker_status", new=AsyncMock(return_value=fake)):
            resp = await client.get("/api/docker/status")
        assert resp.status_code == 200
        assert resp.json() == fake

    @pytest.mark.asyncio
    async def test_lan_get_and_post_loopback(self, client):
        with patch("backend.auth.lan_enabled", return_value=True), \
             patch("backend.auth.password_is_set", return_value=True):
            got = await client.get("/api/lan")
        assert got.status_code == 200
        assert got.json() == {"enabled": True, "password_set": True}
        with patch("backend.auth.set_lan_enabled") as setter, \
             patch("backend.auth.lan_enabled", return_value=False):
            posted = await client.post("/api/lan", json={"enabled": False})
        setter.assert_called_once_with(False)
        assert posted.status_code == 200
        assert posted.json() == {"status": "saved", "enabled": False}

    @pytest.mark.asyncio
    async def test_lan_requires_login_from_lan(self, remote_client):
        with patch("backend.auth.lan_enabled", return_value=True):
            resp = await remote_client.get("/api/lan")
        assert resp.status_code == 401
        assert "LAN login required" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_lan_403_for_authenticated_lan_peer(self, remote_client):
        from backend import auth as lan_auth
        token, _ = lan_auth.issue_token()
        with patch("backend.auth.lan_enabled", return_value=True):
            resp = await remote_client.get(
                "/api/lan", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 403
        assert "server machine" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_hf_token_get_masks(self, client):
        with patch("backend.api.load_hf_token", return_value="hf_supersecret"):
            resp = await client.get("/api/hf-token")
        assert resp.status_code == 200
        assert resp.json() == {"token": "****"}

    @pytest.mark.asyncio
    async def test_hf_token_get_empty(self, client):
        with patch("backend.api.load_hf_token", return_value=""):
            resp = await client.get("/api/hf-token")
        assert resp.status_code == 200
        assert resp.json() == {"token": ""}

    @pytest.mark.asyncio
    async def test_hf_token_post(self, client):
        with patch("backend.api.save_hf_token", return_value="Token saved.") as saver:
            resp = await client.post("/api/hf-token", json={"token": "hf_x"})
        saver.assert_called_once_with("hf_x")
        assert resp.status_code == 200
        assert resp.json() == {"status": "Token saved."}

    @pytest.mark.asyncio
    async def test_install_dataset(self, client):
        with patch("backend.api.start_install_job",
                   return_value={"job_id": "abc123", "status": "queued"}) as starter:
            resp = await client.post("/api/datasets/install/HumanEval", json={})
        starter.assert_called_once_with("HumanEval", "")
        assert resp.status_code == 202
        assert resp.json() == {"job_id": "abc123", "status": "queued"}

    @pytest.mark.asyncio
    async def test_install_all_datasets(self, client):
        with patch("backend.api.start_install_all_job",
                   return_value={"job_id": "all123", "status": "queued"}) as starter:
            resp = await client.post("/api/datasets/install-all", json={})
        starter.assert_called_once_with("")
        assert resp.status_code == 202
        assert resp.json() == {"job_id": "all123", "status": "queued"}

    @pytest.mark.asyncio
    async def test_install_status_and_cancel(self, client):
        job = {"job_id": "abc123", "status": "running", "progress": "50%"}
        with patch("backend.api.get_install_status",
                   return_value={"active": job, "jobs": [job]}) as getter:
            resp = await client.get("/api/datasets/install-status")
        getter.assert_called_once_with()
        assert resp.status_code == 200
        assert resp.json()["active"]["job_id"] == "abc123"

        with patch("backend.api.cancel_install_job",
                   return_value={"job_id": "abc123", "status": "running"}) as canceller:
            resp = await client.post("/api/datasets/install/abc123/cancel")
        canceller.assert_called_once_with("abc123")
        assert resp.status_code == 200
        assert resp.json() == {"job_id": "abc123", "status": "running"}
