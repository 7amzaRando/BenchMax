"""REST contract for the maintenance, schedule, rescore and inspector endpoints.

Service layers are stubbed — this file pins routing, status codes and response
shapes only. The services have their own focused test suites.
"""
import pytest
from httpx import ASGITransport, AsyncClient

from backend.main import app


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        yield c


@pytest.mark.asyncio
async def test_maintenance_overview_shape(client, monkeypatch):
    from backend.ops import maintenance
    monkeypatch.setattr(maintenance, "storage_overview", lambda: {
        "generated_at": "2026-01-01T00:00:00", "database": {"size_bytes": 1},
        "backups": {}, "exports": {}, "logs": {}, "looplab": {}, "hf_cache": {},
    })
    r = await client.get("/api/maintenance/overview")
    assert r.status_code == 200
    assert r.json()["database"]["size_bytes"] == 1


@pytest.mark.asyncio
async def test_maintenance_action_dispatch_and_bad_action(client, monkeypatch):
    from backend.ops import maintenance
    seen = {}

    def fake(action, **kwargs):
        if action not in {"vacuum", "prune_exports", "prune_backups", "hf_prune", "looplab_cleanup"}:
            raise ValueError(f"Unknown maintenance action: {action}")
        seen.update(action=action, **kwargs)
        return {"status": "ok", "dry_run": True}

    monkeypatch.setattr(maintenance, "run_maintenance", fake)
    r = await client.post("/api/maintenance/vacuum", json={"confirm": False})
    assert r.status_code == 200
    assert seen["action"] == "vacuum"

    r = await client.post("/api/maintenance/nope", json={})
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_webhook_events_catalog(client):
    r = await client.get("/api/webhooks/events")
    assert r.status_code == 200
    ids = {e["id"] for e in r.json()["events"]}
    assert {"run.completed", "run.progress"} <= ids


@pytest.mark.asyncio
async def test_rescore_preview_and_missing_run(client, monkeypatch):
    from backend.ops import rescore
    monkeypatch.setattr(rescore, "list_rescoreable", lambda run_id: {
        "run_id": run_id, "benchmark": "MMLU-Pro", "mode": "text",
        "reason": "", "eligible": True, "result_count": 5, "empty_count": 0,
    })
    r = await client.get("/api/run/12/rescore-preview")
    assert r.status_code == 200
    assert r.json()["eligible"] is True

    from backend.ops.errors import RunNotFoundError
    def boom(run_id, **kwargs):
        raise RunNotFoundError(run_id)
    monkeypatch.setattr(rescore, "rescore_run", boom)
    r = await client.post("/api/run/999/rescore", json={"dry_run": True})
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_sample_meta_404(client):
    r = await client.get("/api/runs/999/samples/123/meta")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_schedule_crud_contract(client, monkeypatch):
    from backend.ops import scheduler

    rows = [{
        "id": 1, "name": None, "model_name": "m", "benchmark_name": "MMLU-Pro",
        "cron": "0 9 * * *", "cron_description": "daily at 09:00", "tz": "UTC",
        "enabled": True, "next_run_at": None, "last_run_at": None,
        "last_run_id": None, "last_status": None, "run_count": 0,
        "created_at": "2026-01-01T00:00:00", "updated_at": "2026-01-01T00:00:00",
        "params": {},
    }]
    monkeypatch.setattr(scheduler, "list_schedules", lambda: rows)
    monkeypatch.setattr(scheduler, "create_schedule", lambda **kw: rows[0])
    monkeypatch.setattr(scheduler, "get_schedule", lambda sid: rows[0] if sid == 1 else (_ for _ in ()).throw(scheduler.ScheduleNotFoundError(sid)))
    monkeypatch.setattr(scheduler, "update_schedule", lambda sid, **kw: rows[0])
    monkeypatch.setattr(scheduler, "delete_schedule", lambda sid: sid == 1)
    monkeypatch.setattr(scheduler, "run_schedule_now", lambda sid: {"schedule_id": sid, "run_id": None, "message": "queued"})

    r = await client.get("/api/schedules")
    assert r.status_code == 200 and len(r.json()["schedules"]) == 1
    r = await client.post("/api/schedules", json={
        "model": "m", "benchmark": "MMLU-Pro", "cron": "0 9 * * *",
    })
    assert r.status_code == 201
    r = await client.get("/api/schedules/1")
    assert r.status_code == 200
    r = await client.get("/api/schedules/999")
    assert r.status_code == 404
    r = await client.patch("/api/schedules/1", json={"enabled": False})
    assert r.status_code == 200
    r = await client.post("/api/schedules/1/run-now")
    assert r.status_code == 200 and r.json()["message"] == "queued"
    r = await client.delete("/api/schedules/1")
    assert r.status_code == 200
    r = await client.delete("/api/schedules/999")
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_schedule_bad_cron_is_400(client, monkeypatch):
    from backend.ops import scheduler
    def bad(**kw):
        raise ValueError("bad cron expression")
    monkeypatch.setattr(scheduler, "create_schedule", bad)
    r = await client.post("/api/schedules", json={
        "model": "m", "benchmark": "MMLU-Pro", "cron": "nope",
    })
    assert r.status_code == 400
