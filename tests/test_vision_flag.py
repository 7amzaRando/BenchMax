"""Regression tests for the `vision` benchmark flag end-to-end.

The flag is built from BENCHMARK_META in backend/config.py, mirrored into the
/api/benchmarks payload (built-ins *and* custom entries), and surfaced as a
Vision column by the dataset scan that feeds the Connection tab table.
"""
import pytest
from httpx import ASGITransport, AsyncClient

from backend.main import app


@pytest.fixture
async def client():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as c:
        yield c


@pytest.mark.asyncio
async def test_benchmarks_expose_vision_flag(client):
    resp = await client.get("/api/benchmarks")
    assert resp.status_code == 200
    entries = resp.json()["benchmarks"]
    assert all("vision" in b for b in entries)
    by_name = {b["name"]: b for b in entries}

    # MMMU-Pro sends images on every task; AIME is text-only. GAIA's conditional
    # image attachments are documented in config.py (the badge is informational).
    assert by_name["MMMU-Pro"]["vision"] is True
    assert by_name["AIME"]["vision"] is False
    assert by_name["HumanEval"]["vision"] is False


@pytest.mark.asyncio
async def test_custom_benchmarks_expose_vision_field(client, monkeypatch):
    from backend.ops import custom as custom_ops

    monkeypatch.setattr(custom_ops, "custom_benchmark_names", lambda: {
        "My Text Eval": {
            "name": "My Text Eval",
            "samples": 3,
            "category": "Custom",
            "description": "User-authored, text-only",
        },
    })
    resp = await client.get("/api/benchmarks")
    assert resp.status_code == 200
    custom_entries = [b for b in resp.json()["benchmarks"] if b.get("custom")]
    assert len(custom_entries) == 1
    assert custom_entries[0]["vision"] is False
    # The field is always present so the frontend needn't special-case custom.
    assert "vision" in custom_entries[0]


@pytest.mark.asyncio
async def test_dataset_scan_exposes_vision_column(client):
    resp = await client.get("/api/datasets")
    assert resp.status_code == 200
    by_name = {d["Benchmark"]: d for d in resp.json()["datasets"]}
    assert by_name["MMMU-Pro"]["Vision"] == "👁"
    assert by_name["AIME"]["Vision"] == ""
