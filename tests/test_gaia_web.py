"""Tests for GAIA web/document access plumbing added 2026-11-17.

All HTTP is mocked — no network required. Covers:
- _fetch_url: challenge-shell detection, Wayback fallback, explicit-unavailable marker
"""
from backend.benchmarks import gaia


class TestOfficialExtraction:
    def test_marker_required_no_marker_scores_zero(self):
        assert gaia._extract_final_answer_official("**Answer: 519 at-bats**") == ""

    def test_last_marker_wins(self):
        text = "FINAL ANSWER: 41\nmore thinking\nFINAL ANSWER: 519"
        assert gaia._extract_final_answer_official(text) == "519"


class _FakeStreamResp:
    def __init__(self, body: bytes, ctype: str = "text/html; charset=utf-8", status: int = 200):
        self._body = body
        self._headers = {"content-type": ctype}
        self.status_code = status
        self.encoding = "utf-8"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    @property
    def headers(self):
        return self._headers

    def iter_bytes(self):
        yield self._body


class TestFetchUrl:
    def test_blocks_are_detected_and_reported(self, monkeypatch):
        challenge = b"<html><title>Client Challenge</title><body>challenge-platform</body></html>"
        monkeypatch.setattr(gaia.httpx, "stream",
                            lambda *a, **k: _FakeStreamResp(challenge))

        def fake_get(url, **kwargs):
            class R:
                status_code = 200
                def json(self):
                    return {"archived_snapshots": {}}
            return R()
        monkeypatch.setattr(gaia.httpx, "get", fake_get)

        out = gaia._fetch_url("https://www.jstor.org/stable/j.ctv9b2xdv")
        assert out.startswith("fetch_url: document unavailable")
        assert "anti-bot" in out

    def test_wayback_snapshot_used_when_direct_fails(self, monkeypatch):
        challenge = b"<html><title>Just a moment</title><body>checking your browser</body></html>"
        monkeypatch.setattr(gaia.httpx, "stream",
                            lambda *a, **k: _FakeStreamResp(challenge))

        snap_body = b"<html><body>ISBN verification failed at column 7 and 9</body></html>"

        class Avail:
            status_code = 200
            def json(self):
                return {"archived_snapshots": {"closest": {
                    "url": "http://web.archive.org/web/20200101000000/https://example.com/page"}}}

        def fake_get(url, **kwargs):
            return Avail()
        monkeypatch.setattr(gaia.httpx, "get", fake_get)

        # snapshot fetch goes through _fetch_page_text -> monkeypatched stream still returns challenge
        # so to prove the archive path works, make stream succeed for archive.org URLs only.
        def stream_dispatch(method, url, *a, **k):
            if "web.archive.org" in url:
                return _FakeStreamResp(snap_body)
            return _FakeStreamResp(challenge)
        monkeypatch.setattr(gaia.httpx, "stream", stream_dispatch)

        out = gaia._fetch_url("https://example.com/page")
        assert out.startswith("(Wayback Machine snapshot of https://example.com/page)")
        assert "ISBN verification" in out

    def test_direct_success(self, monkeypatch):
        body = b"<html><body>EC 3.1.3.1 and 1.11.1.7</body></html>"
        monkeypatch.setattr(gaia.httpx, "stream",
                            lambda *a, **k: _FakeStreamResp(body))
        out = gaia._fetch_url("https://example.com/paper")
        assert "3.1.3.1" in out
