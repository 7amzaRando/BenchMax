"""Regressions for the two audit findings: benchmark-registry cross-check and
pagination on the run list / run-detail endpoints."""

import pytest
from httpx import ASGITransport, AsyncClient

from backend.main import app
from backend.database import Result, Run, get_db
from backend.ops import bench as bench_mod
from backend.ops.reads import load_history, load_run_details


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        yield c


def _seed_runs(count=3, samples=0):
    ids = []
    with get_db() as db:
        for i in range(count):
            run = Run(
                model_name=f"model-{i}", benchmark_name="BenchMax Lite",
                status="COMPLETED", current_index=samples, total_samples=samples,
            )
            db.add(run)
            db.commit()
            db.refresh(run)
            ids.append(run.id)
            for j in range(samples):
                db.add(Result(
                    run_id=run.id, task_id=f"task/{j}", prompt="q",
                    raw_response="A", correct=(j % 2 == 0),
                    elapsed_time=1.0, tps=10.0, ttft=0.2,
                    thinking_tokens=0, response_tokens=5, prompt_tokens=10,
                ))
            db.commit()
    return ids


# --- Finding 1: registry cross-check ---------------------------------------

def test_registries_are_in_sync_at_import():
    """The check is executed on import; a clean tree must pass it again."""
    bench_mod.validate_registries()


@pytest.mark.parametrize("registry_name", [
    "BENCHMARK_META", "BENCHMARK_CLASSES", "DATASETS",
])
def test_registry_drift_is_caught(monkeypatch, registry_name):
    registry = getattr(bench_mod, registry_name)
    drifted = dict(registry)
    drifted.pop("MMLU-Pro")  # present in BENCHMARKS, now missing from a sibling
    monkeypatch.setattr(bench_mod, registry_name, drifted)
    with pytest.raises(RuntimeError, match="Benchmark registry drift"):
        bench_mod.validate_registries()


def test_runtime_generated_benchmarks_exempt_from_dataset_check(monkeypatch):
    """NIAHS/RULER need no dataset row, so removing theirs must not trip the check."""
    drifted = dict(bench_mod.DATASETS)
    drifted.pop("NIAHS")
    drifted.pop("RULER")
    monkeypatch.setattr(bench_mod, "DATASETS", drifted)
    bench_mod.validate_registries()


def test_variant_names_are_not_canonicalized(monkeypatch):
    """HumanEval+/BigCodeBench-Hard are full keys; dropping one is drift."""
    drifted = dict(bench_mod.BENCHMARK_CLASSES)
    drifted.pop("HumanEval+")
    monkeypatch.setattr(bench_mod, "BENCHMARK_CLASSES", drifted)
    with pytest.raises(RuntimeError, match="HumanEval\\+"):
        bench_mod.validate_registries()


# --- Finding 2: pagination --------------------------------------------------

@pytest.mark.asyncio
async def test_history_default_unchanged(client):
    _seed_runs(3)
    resp = await client.get("/api/runs")
    assert resp.status_code == 200
    data = resp.json()
    assert set(data) == {"runs", "total", "offset", "limit"}
    assert len(data["runs"]) == 3
    assert data["total"] == 3
    # The default page is bounded at 500 and the response echoes that
    # effective limit (not the raw limit=0 query default).
    assert (data["offset"], data["limit"]) == (0, 500)


@pytest.mark.asyncio
async def test_history_pagination(client):
    ids = _seed_runs(3)
    resp = await client.get("/api/runs?offset=1&limit=1")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 3
    assert len(data["runs"]) == 1
    assert data["runs"][0]["Run ID"] == ids[1]
    assert data["limit"] == 1  # explicit limit is echoed as-is
    # An offset without a limit still skips rows (limit=0 is unlimited).
    # History is newest-first, so offset=2 leaves the oldest of three runs.
    resp2 = await client.get("/api/runs?offset=2")
    assert resp2.status_code == 200
    assert [r["Run ID"] for r in resp2.json()["runs"]] == [ids[0]]
    # all=true keeps the historical unbounded behavior and echoes limit=0.
    resp3 = await client.get("/api/runs?all=true")
    assert resp3.status_code == 200
    assert resp3.json()["limit"] == 0
    assert len(resp3.json()["runs"]) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["offset=-1", "limit=-1", "limit=501"])
async def test_history_bad_params_400(client, query):
    _seed_runs(1)
    resp = await client.get(f"/api/runs?{query}")
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_history_rows_carry_scoring_revision(client):
    """Old runs must not look comparable to runs graded with current semantics."""
    from backend.observability import SCORER_REV
    [rid] = _seed_runs(1)
    with get_db() as db:
        run = db.query(Run).filter(Run.id == rid).first()
        run.set_meta({"scorer_rev": "2000-01-01.1"})
        db.commit()
    row = (await client.get("/api/runs")).json()["runs"][0]
    assert row["Scoring Rev"] == "2000-01-01.1"
    assert row["Scoring Stale"] is True

    # A rescore supersedes the original revision, so the run is current again.
    with get_db() as db:
        run = db.query(Run).filter(Run.id == rid).first()
        run.set_meta({"last_rescore_scorer_rev": SCORER_REV})
        db.commit()
    row = (await client.get("/api/runs")).json()["runs"][0]
    assert row["Scoring Rev"] == SCORER_REV
    assert row["Scoring Stale"] is False


@pytest.mark.asyncio
async def test_run_details_default_unchanged(client):
    [rid] = _seed_runs(1, samples=3)
    resp = await client.get(f"/api/runs/{rid}")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["samples"]) == 3
    assert data["samples_total"] == 3
    assert (data["sample_offset"], data["sample_limit"]) == (0, 0)
    # Charts/summary are still built from the whole run.
    assert "Accuracy:" in data["summary"]


@pytest.mark.asyncio
async def test_run_details_pagination(client):
    [rid] = _seed_runs(1, samples=3)
    resp = await client.get(f"/api/runs/{rid}?offset=1&limit=1")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["samples"]) == 1
    assert data["samples"][0]["Task"] == "task/1"
    assert data["samples_total"] == 3
    assert (data["sample_offset"], data["sample_limit"]) == (1, 1)
    # Legacy query names remain supported for the frontend/CLI.
    legacy = await client.get(f"/api/runs/{rid}?sample_offset=2&sample_limit=1")
    assert legacy.status_code == 200
    assert legacy.json()["samples"][0]["Task"] == "task/2"
    assert legacy.json()["samples_total"] == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["offset=-1", "limit=-1", "sample_offset=-1", "sample_limit=-1"])
async def test_run_details_bad_params_400(client, query):
    [rid] = _seed_runs(1, samples=2)
    resp = await client.get(f"/api/runs/{rid}?{query}")
    assert resp.status_code == 400


def test_read_functions_accept_pagination_params():
    ids = _seed_runs(2, samples=3)
    df, total = load_history(offset=1, limit=1)
    assert total == 2 and len(df) == 1
    assert df.iloc[0]["Run ID"] == ids[0]  # newest-first ordering
    _, samples, failed, *_ = load_run_details(str(ids[0]), offset=1, limit=1)
    assert len(samples) == 1
    assert samples.iloc[0]["Task"] == "task/1"
    assert len(failed) == 1  # failure list still covers the unpaginated run
