"""Security fixes (AUDIT-2026-11-19) — pins for the remediation batch.

(a) Host-header allowlist in _LanAuthMiddleware: unknown Host -> 403,
    loopback Host -> ok.
(b) ops.webhooks._is_public_hostname: private/loopback/link-local/
    unspecified ranges are rejected; literal public IPs pass.
(c) Webhook registration rejects non-public URLs; delivery-time guard
    refuses to POST them.
(d) /api/auth/login brute-force limiter: 5 failures lock the IP; the
    6th attempt returns 429 before PBKDF2 runs.

ASGITransport presents client=127.0.0.1 with Host=<base_url host>, so the
loopback cases use base_url="http://127.0.0.1".
"""
import pytest
from httpx import AsyncClient, ASGITransport
from unittest.mock import patch, MagicMock

from backend.main import app
from backend import auth as lan_auth
from backend.ops import webhooks


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        yield c


@pytest.fixture
def clean_limiter():
    lan_auth._login_limiter.clear()
    yield
    lan_auth._login_limiter.clear()


class TestHostAllowlist:
    @pytest.mark.asyncio
    async def test_evil_host_rejected_403(self, client):
        resp = await client.get("/api/benchmarks", headers={"host": "evil.example.com"})
        assert resp.status_code == 403
        assert "evil.example.com" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_evil_host_with_port_rejected_403(self, client):
        resp = await client.get("/api/benchmarks", headers={"host": "evil.example.com:8000"})
        assert resp.status_code == 403

    @pytest.mark.asyncio
    async def test_evil_host_rejected_on_health_too(self, client):
        # The allowlist runs before any route dispatch — even open prefixes refuse.
        resp = await client.get("/api/health", headers={"host": "evil.example.com"})
        assert resp.status_code == 403

    @pytest.mark.asyncio
    async def test_loopback_host_ok(self, client):
        resp = await client.get("/api/benchmarks", headers={"host": "127.0.0.1"})
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_localhost_host_ok(self, client):
        resp = await client.get("/api/benchmarks", headers={"host": "localhost:8000"})
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_ipv6_loopback_host_ok(self, client):
        resp = await client.get("/api/benchmarks", headers={"host": "[::1]:8000"})
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_lan_ip_host_ok(self, client):
        # LAN visitors address the server by its IP in the documented
        # BENCHMAX_HOST=0.0.0.0 setup; IP literals cannot be DNS-rebound.
        resp = await client.get("/api/benchmarks", headers={"host": "192.168.1.5:8000"})
        assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_global_ipv6_host_ok(self, client):
        resp = await client.get("/api/benchmarks", headers={"host": "[fd00::12]:8000"})
        assert resp.status_code == 200

    def test_host_hostname_parser(self):
        from backend.main import _host_hostname
        assert _host_hostname("localhost") == "localhost"
        assert _host_hostname("127.0.0.1:8000") == "127.0.0.1"
        assert _host_hostname("LOCALHOST") == "localhost"
        assert _host_hostname("[::1]:8000") == "::1"
        assert _host_hostname("[::1]") == "::1"
        assert _host_hostname("::1") == "::1"
        assert _host_hostname("") == ""
        assert _host_hostname("   ") == ""


class TestIsPublicHostname:
    @pytest.mark.parametrize("host", [
        "localhost",
        "127.0.0.1",
        "10.0.0.5",
        "192.168.1.1",
        "172.16.0.1",
        "169.254.169.254",  # cloud metadata
        "0.0.0.0",
    ])
    def test_non_public_rejected(self, host):
        assert webhooks._is_public_hostname(host) is False

    @pytest.mark.parametrize("host", [
        "8.8.8.8",
        "1.1.1.1",
    ])
    def test_public_literal_accepted(self, host):
        assert webhooks._is_public_hostname(host) is True

    def test_unresolvable_allowed(self):
        # A host with no DNS answer has no internal address to reach: the
        # fetch/delivery itself fails safely, so registration is allowed.
        # (Resolvable internal targets — e.g. literal IPs — are rejected above.)
        with patch("backend.ops.webhooks.socket.gethostbyname", side_effect=OSError("no dns")):
            assert webhooks._is_public_hostname("no-such-host.invalid") is True

    def test_empty_host_rejected(self):
        assert webhooks._is_public_hostname("") is False
        assert webhooks._is_public_hostname("[]") is False

    def test_public_address_policy_uses_is_global(self):
        """CGNAT/metadata ranges are not private but are not public either;
        NAT64 is reserved but legitimate egress."""
        import ipaddress
        from backend.ops.providers import _is_public_address
        for bad in ("100.100.100.200", "100.64.0.1", "192.168.1.5",
                    "127.0.0.1", "169.254.169.254", "::1", "fe80::1",
                    "0.0.0.0", "224.0.0.1", "2001:db8::1"):
            assert not _is_public_address(ipaddress.ip_address(bad)), bad
        for good in ("8.8.8.8", "1.1.1.1", "2606:4700::1111", "64:ff9b::1"):
            assert _is_public_address(ipaddress.ip_address(good)), good


class TestWebhookSSRF:
    def test_register_private_ip_rejected(self):
        with pytest.raises(ValueError, match="public"):
            webhooks.register_webhook("http://192.168.1.5/hook")

    def test_register_loopback_metadata_rejected(self):
        with pytest.raises(ValueError, match="public"):
            webhooks.register_webhook("http://169.254.169.254/latest/meta-data")

    def test_register_localhost_rejected(self):
        with pytest.raises(ValueError, match="public"):
            webhooks.register_webhook("http://localhost:8000/api/health")

    def test_register_bad_scheme_still_rejected(self):
        with pytest.raises(ValueError, match="http"):
            webhooks.register_webhook("file:///etc/passwd")

    def test_deliver_blocked_for_private_url(self):
        # A private URL that predates the guard (e.g. hand-edited store)
        # must not be POSTed to at delivery time either.
        payload = {"run_id": 1, "status": "COMPLETED"}
        with patch("backend.ops.webhooks.httpx.Client") as mock_client:
            webhooks._deliver("http://127.0.0.1:9/internal", payload)
            mock_client.assert_not_called()


class TestLoginLimiter:
    @pytest.mark.asyncio
    async def test_five_failures_then_429_before_verify(self, client, clean_limiter):
        verify = MagicMock(return_value=False)
        with patch("backend.auth.password_is_set", return_value=True), \
                patch("backend.auth.verify_password", verify):
            for attempt in range(5):
                resp = await client.post("/api/auth/login", json={"password": "wrong"})
                assert resp.status_code == 401, f"attempt {attempt + 1} should be 401"
            calls_after_five = verify.call_count
            resp = await client.post("/api/auth/login", json={"password": "wrong"})
            assert resp.status_code == 429
            # The 6th attempt must not reach PBKDF2.
            assert verify.call_count == calls_after_five == 5

    @pytest.mark.asyncio
    async def test_successful_login_clears_failures(self, client, clean_limiter):
        verify = MagicMock(side_effect=[False, False, True])
        with patch("backend.auth.password_is_set", return_value=True), \
                patch("backend.auth.verify_password", verify), \
                patch("backend.auth.issue_token", return_value=("t" * 64, 0.0)):
            await client.post("/api/auth/login", json={"password": "x"})
            await client.post("/api/auth/login", json={"password": "x"})
            resp = await client.post("/api/auth/login", json={"password": "right"})
            assert resp.status_code == 200
            assert lan_auth._login_limiter == {}

    def test_lock_doubles_and_caps(self):
        ip = "203.0.113.7"
        for _ in range(4):
            lan_auth.record_login_failure(ip)
        assert lan_auth.login_lock_remaining(ip) == 0.0
        lan_auth.record_login_failure(ip)  # 5th — locks for 60 s
        first = lan_auth.login_lock_remaining(ip)
        # Generous lower bound: a loaded runner can lose wall-clock seconds
        # between the lock and the read; the upper bound is exact.
        assert 30.0 < first <= 60.0
        lan_auth.record_login_failure(ip)  # 6th — 120 s
        second = lan_auth.login_lock_remaining(ip)
        assert 60.0 < second <= 120.0
        for _ in range(10):
            lan_auth.record_login_failure(ip)
        # Capped at 15 minutes.
        assert lan_auth.login_lock_remaining(ip) <= 900.0
        lan_auth._login_limiter.clear()
