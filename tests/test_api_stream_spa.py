"""Tests for the SSE poll stream handler and the SPA static-file guard.

The poll stream is exercised at the handler boundary (its StreamingResponse
body_iterator) rather than through ASGITransport: Starlette's BaseHTTPMiddleware
buffers streamed bodies in-process, so an ASGI client never sees the heartbeat
without a real socket. The SPA routes *are* driven through ASGI.
"""
import asyncio
import json
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from backend import api as api_mod
from backend.main import app
from backend.config import ROOT


DIST = ROOT / "frontend" / "dist"


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1")


class TestPollStream:
    _PAYLOAD = {
        "telemetry": {"cpu_percent": 12.5, "ram_percent": 40.0},
        "run_progress": {"status": "RUNNING", "accuracy": 0.5},
        "batch_progress": None,
        "live_turn": None,
    }

    def test_heartbeat_data_frame_and_payload_parity(self):
        fixed = dict(self._PAYLOAD)

        async def go():
            with patch.object(api_mod, "build_poll_payload", return_value=fixed), \
                 patch.object(api_mod, "poll", return_value={"sentinel": True}):
                resp = await api_mod.api_poll_stream(active_run_id=0)
                assert resp.media_type == "text/event-stream"
                assert resp.headers["cache-control"] == "no-cache"
                assert resp.headers["x-accel-buffering"] == "no"
                chunks = []
                async for chunk in resp.body_iterator:
                    chunks.append(chunk)
                    if any(c.startswith("data: ") for c in chunks):
                        break
                await resp.body_iterator.aclose()
                plain = api_mod.api_poll(0)
                return chunks, plain

        chunks, plain = asyncio.run(go())
        text = "".join(chunks)
        assert text.startswith("retry: 3000\n\n")
        data_lines = [line for line in text.splitlines() if line.startswith("data: ")]
        assert data_lines
        assert json.loads(data_lines[0][len("data: "):]) == fixed
        assert plain == fixed  # the stream pushes exactly GET /api/poll's payload

    def test_cancelled_poll_ends_stream_without_error_frame(self):
        calls = []

        def _cancel(*args, **kwargs):
            calls.append(1)
            raise asyncio.CancelledError()

        async def go():
            with patch.object(api_mod, "poll", side_effect=_cancel):
                resp = await api_mod.api_poll_stream(active_run_id=0)
                text = ""
                async for chunk in resp.body_iterator:
                    text += chunk
                return text

        text = asyncio.run(go())
        assert calls
        assert "retry: 3000" in text
        assert "event: error" not in text


@pytest.mark.skipif(not (DIST / "index.html").exists(), reason="frontend not built")
class TestSpaStaticGuard:
    def test_index_no_cache(self):
        async def go():
            async with _client() as c:
                return await c.get("/")

        r = asyncio.run(go())
        assert r.status_code == 200
        assert r.headers["cache-control"] == "no-cache"
        assert "<html" in r.text.lower()

    def test_asset_cache_header(self):
        asset = next((DIST / "assets").iterdir())
        async def go():
            async with _client() as c:
                return await c.get(f"/assets/{asset.name}")

        r = asyncio.run(go())
        assert r.status_code == 200
        assert r.headers["cache-control"] == "public, max-age=31536000, immutable"

    def test_traversal_does_not_leak_db_file(self):
        # Encoded .. segments must not escape dist via either static route.
        for path in ("/assets/%2e%2e%2f%2e%2e%2frecords%2fbenchmax.db",
                     "/%2e%2e%2f%2e%2e%2frecords%2fbenchmax.db"):
            async def go(p=path):
                async with _client() as c:
                    return await c.get(p)

            r = asyncio.run(go())
            assert r.status_code in (200, 404)
            assert "SQLite format" not in r.text
            if path.startswith("/assets/"):
                assert r.json() == {"error": "Asset not found"}

    def test_containment_guard_direct(self):
        dist_root = DIST.resolve()
        candidate = (dist_root / "assets" / ".." / ".." / "records" / "benchmax.db").resolve()
        assert not candidate.is_relative_to(dist_root)
