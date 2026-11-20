"""Tests for backlog items #7 (depth-results endpoint) and #13 (export_comparison CSV).

#7: GET /api/runs/{id}/depth-results — previously untested data path.
#13: export_comparison — CSV bytes opened and header names asserted, incl. the
     `Total` → `Total Tokens` rename on the tokens frame.
"""
import csv
import io
import json
import os

import pytest
from httpx import AsyncClient, ASGITransport

from backend.main import app


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        yield c


def _seed_run(status="COMPLETED", benchmark="NIAHS", model="depth-model", total=1):
    from backend.database import Run, get_db
    with get_db() as db:
        run = Run(model_name=model, benchmark_name=benchmark, status=status,
                  current_index=total, total_samples=total,
                  parameters='{"context_length": 4096}')
        db.add(run)
        db.commit()
        db.refresh(run)
        return run.id


def _seed_result(rid, task_id, correct, scoring_details):
    from backend.database import Result, get_db
    with get_db() as db:
        db.add(Result(run_id=rid, task_id=task_id, prompt="p",
                      raw_response="r", correct=correct,
                      elapsed_time=1.0, tps=10.0, ttft=0.2,
                      thinking_tokens=0, response_tokens=5, prompt_tokens=10,
                      scoring_details=json.dumps(scoring_details)))
        db.commit()


@pytest.mark.asyncio
async def test_depth_results_multi_needle(client):
    rid = _seed_run()
    _seed_result(rid, "niahs/0", True, {
        "context_length": 4096,
        "per_depth_correct": {"0.0": True, "0.25": False, "0.5": True, "0.75": True, "1.0": False},
    })
    resp = await client.get(f"/api/runs/{rid}/depth-results")
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert len(results) == 5  # one point per needle depth
    by_depth = {p["depth"]: p for p in results}
    assert set(by_depth) == {0.0, 0.25, 0.5, 0.75, 1.0}
    assert by_depth[0.0]["correct"] is True
    assert by_depth[0.25]["correct"] is False
    assert by_depth[1.0]["task_id"] == "niahs/0@100%"
    assert by_depth[0.25]["task_id"] == "niahs/0@25%"
    assert all(p["context_length"] == 4096 for p in results)


@pytest.mark.asyncio
async def test_depth_results_legacy_single_needle(client):
    rid = _seed_run()
    _seed_result(rid, "niahs/legacy", True, {"depth": 0.5, "context_length": 8192})
    resp = await client.get(f"/api/runs/{rid}/depth-results")
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert len(results) == 1
    point = results[0]
    assert point["task_id"] == "niahs/legacy"
    assert point["correct"] is True
    assert point["depth"] == 0.5
    assert point["context_length"] == 8192


@pytest.mark.asyncio
async def test_depth_results_malformed_scoring_details(client):
    rid = _seed_run()
    from backend.database import Result, get_db
    with get_db() as db:
        db.add(Result(run_id=rid, task_id="niahs/bad", prompt="p",
                      raw_response="r", correct=False,
                      elapsed_time=1.0, tps=10.0, ttft=0.2,
                      thinking_tokens=0, response_tokens=5, prompt_tokens=10,
                      scoring_details="{not json"))
        db.commit()
    resp = await client.get(f"/api/runs/{rid}/depth-results")
    assert resp.status_code == 200
    results = resp.json()["results"]
    # Malformed JSON degrades to the legacy single-point shape, never a 500
    assert len(results) == 1
    assert results[0]["task_id"] == "niahs/bad"
    assert results[0]["depth"] == 0
    assert results[0]["context_length"] == 0


@pytest.mark.asyncio
async def test_depth_results_unknown_run_returns_empty(client):
    resp = await client.get("/api/runs/999999999/depth-results")
    assert resp.status_code == 200
    assert resp.json() == {"results": []}


def test_export_comparison_csv_headers(tmp_path):
    from backend.operations import export_comparison
    rid1 = _seed_run(benchmark="MMLU-Pro", model="model-a", total=1)
    rid2 = _seed_run(benchmark="HumanEval", model="model-b", total=1)
    _seed_result(rid1, "mmlu/0", True, {})
    _seed_result(rid2, "humaneval/0", False, {})
    path, msg = export_comparison(f"{rid1},{rid2}", format_type="CSV")
    assert path is not None, msg
    try:
        with open(path, "rb") as f:
            raw = f.read()
        # Must be valid UTF-8 CSV with real bytes (not an error page)
        text = raw.decode("utf-8")
        rows = list(csv.reader(io.StringIO(text)))
        header = rows[0]
        # The disambiguating rename: accuracy's count stays `Total`,
        # tokens' count becomes `Total Tokens`. No `Total.1` / `Total_y` suffixes.
        assert "Total Tokens" in header
        assert "Total" in header
        assert not any(h.endswith((".1", "_y", "_x")) for h in header)
        assert header.count("Total") == 1
        for col in ("Run", "Model", "Benchmark", "Accuracy", "Avg TPS",
                    "Avg TTFT (s)", "Thinking", "Response", "Avg Tokens/Sample"):
            assert col in header, f"missing column {col!r} in {header}"
        # One data row per run
        assert len(rows) == 3
    finally:
        if path and os.path.exists(path):
            os.remove(path)


def test_export_comparison_unknown_ids():
    from backend.operations import export_comparison
    path, msg = export_comparison("999999999", format_type="CSV")
    # No matching runs → no file, explicit message (not a crash, not an empty file)
    assert path is None
