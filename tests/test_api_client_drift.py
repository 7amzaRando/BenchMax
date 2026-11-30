"""Tests for the REST API ↔ client drift detector.

The detector is the guardrail for BenchMax's hand-maintained clients: a new
backend route must be referenced somewhere in cli.py, mcp_server.py or the
React source, and a client path must correspond to a real route. A vacuous
pass (empty sets on both sides) is treated as a failure here.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_api_client_drift as drift  # noqa: E402


class _StubApp:
    """Minimal stand-in for FastAPI's ``app.openapi()``."""

    def __init__(self, paths: dict[str, dict]) -> None:
        self._paths = paths

    def openapi(self) -> dict:
        return {"paths": self._paths}


def test_current_tree_has_no_unexplained_drift() -> None:
    report = drift.analyze()

    # Guard against a silently vacuous detector: both sides must be populated.
    assert len(report.backend_paths) > 50
    assert len(report.client_paths) > 50
    assert report.unreferenced_backend == ()
    assert report.orphan_client == ()
    assert not report.has_drift
    assert "no unexplained drift" in report.render()


def test_backend_only_drift_is_detected() -> None:
    app = _StubApp(
        {
            "/api/new-field": {"get": {}},
            "/api/runs/{run_id}/status": {"get": {}},
        }
    )
    sources = {
        "cli.py": '_get(c, f"/api/runs/{run_id}/status")',
        "mcp_server.py": '_api("GET", f"/api/runs/{run_id}/status")',
        "frontend/src/lib/api.ts": "fetchJson(`/runs/${id}/status`)",
    }

    report = drift.analyze(app_obj=app, sources=sources)

    assert "/api/new-field" in report.unreferenced_backend
    assert report.orphan_client == ()
    assert report.has_drift


def test_client_only_drift_is_detected() -> None:
    app = _StubApp({"/api/runs/{run_id}/status": {"get": {}}})
    sources = {
        "cli.py": '_get(c, "/api/phantom")',
        "mcp_server.py": '_api("GET", f"/api/runs/{run_id}/status")',
        "frontend/src/lib/api.ts": "fetchJson(`/runs/${id}/status`)",
    }

    report = drift.analyze(app_obj=app, sources=sources)

    assert "/api/phantom" in report.orphan_client
    assert report.unreferenced_backend == ()
    assert report.has_drift


def test_normalizer_folds_client_dialects_onto_one_path() -> None:
    # TS: relative base, query string variables, path placeholders, v1 mirror.
    ts = """
    const q = activeRunId ? `?active_run_id=${activeRunId}` : '';
    fetchJson(`/poll${q}`);
    fetch(`${BASE}/poll/stream${q}`);
    fetchJson(`/runs/${runId}/diff/${encodeURIComponent(taskId)}`);
    fetchJson('/api/v1/custom-benchmarks/${encodeURIComponent(slug)}');
    """
    paths = drift.extract_ts_paths(ts)
    assert "/api/poll" in paths
    assert "/api/poll/stream" in paths
    assert "/api/runs/{}/diff/{}" in paths
    assert "/api/custom-benchmarks/{}" in paths

    # Python f-strings and FastAPI converters normalize identically.
    py = '_get(c, f"/api/runs/{run_id}/diff/{task_id}")'
    assert drift.extract_python_paths(py) == {"/api/runs/{}/diff/{}"}
    assert drift.normalize_backend_path("/api/runs/{run_id}/diff/{task_id:path}") == (
        "/api/runs/{}/diff/{}"
    )


def test_allowlist_is_explicit_and_not_a_wildcard() -> None:
    # Every entry must carry a reason; "/" is the SPA fallback, not a prefix
    # that would excuse every path in the tree.
    assert all(reason.strip() for reason in drift.ALLOWLIST.values())
    assert not drift._is_allowed("/api/runs/{}/diff/{}")
    assert drift._is_allowed("/api/health")
    assert drift._is_allowed("/api/diag/poll")
