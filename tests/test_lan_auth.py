"""LAN password gate: loopback stays open, LAN needs a Bearer token."""
import pytest
from httpx import AsyncClient, ASGITransport
from backend.main import app
from backend import auth as lan_auth


@pytest.fixture
async def client():
    # Loopback base_url — the app's Host-header allowlist (DNS-rebinding
    # defense) rejects non-allowlisted Host names with 403.
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        yield c


@pytest.fixture
def clean_password_file(tmp_path, monkeypatch):
    """Point the LAN password file at a tmp path — never touch records/.lan_password."""
    password_file = tmp_path / ".lan_password"
    monkeypatch.setattr(lan_auth, "PASSWORD_FILE", password_file)
    lan_auth._active_tokens.clear()
    yield
    lan_auth._active_tokens.clear()


@pytest.fixture
def clean_lan_flag(tmp_path, monkeypatch):
    """Point the LAN flag at a tmp path — never touch records/.lan_enabled."""
    flag = tmp_path / ".lan_enabled"
    monkeypatch.setattr(lan_auth, "LAN_FLAG_FILE", flag)
    lan_auth._active_tokens.clear()
    yield flag
    lan_auth._active_tokens.clear()


class _FakeClient:
    def __init__(self, host):
        self.host = host


class _FakeReq:
    def __init__(self, host, token=None):
        self.client = _FakeClient(host)
        self.headers = {"authorization": f"Bearer {token}"} if token else {}


@pytest.mark.asyncio
async def test_auth_status_open_on_loopback(client, clean_password_file):
    resp = await client.get("/api/auth/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["lan_required"] is False
    assert data["password_set"] is False
    assert data["authenticated"] is True


@pytest.mark.asyncio
async def test_setup_rejects_empty(client, clean_password_file):
    resp = await client.post("/api/auth/setup", json={"password": "  "})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_setup_login_roundtrip(client, clean_password_file):
    assert (await client.post("/api/auth/setup", json={"password": "owner-secret"})).status_code == 200
    assert lan_auth.password_is_set()
    # Wrong password rejected
    assert (await client.post("/api/auth/login", json={"password": "nope"})).status_code == 401
    # Right password issues a token
    resp = await client.post("/api/auth/login", json={"password": "owner-secret"})
    assert resp.status_code == 200
    assert len(resp.json()["token"]) == 64


@pytest.mark.asyncio
async def test_login_without_password_is_conflict(client, clean_password_file):
    resp = await client.post("/api/auth/login", json={"password": "anything"})
    assert resp.status_code == 409


def test_lan_gate_matrix(clean_password_file, clean_lan_flag):
    # No password set: loopback open, LAN closed
    assert lan_auth.lan_request_allowed(_FakeReq("127.0.0.1")) is True
    assert lan_auth.lan_request_allowed(_FakeReq("::1")) is True
    assert lan_auth.lan_request_allowed(_FakeReq("192.168.1.5")) is False
    # With password + token: LAN open with token, closed without
    lan_auth.set_password("owner-secret")
    token, _ = lan_auth.issue_token()
    assert lan_auth.lan_request_allowed(_FakeReq("192.168.1.5", token)) is True
    assert lan_auth.lan_request_allowed(_FakeReq("192.168.1.5", "bogus")) is False
    assert lan_auth.lan_request_allowed(_FakeReq("192.168.1.5")) is False
    # Rotating the password kills existing sessions
    lan_auth.set_password("brand-new")
    assert lan_auth.lan_request_allowed(_FakeReq("192.168.1.5", token)) is False
    assert lan_auth.verify_password("brand-new") is True
    assert lan_auth.verify_password("owner-secret") is False


def test_lan_default_is_enabled(clean_lan_flag):
    assert lan_auth.lan_enabled() is True


def test_lan_disabled_refuses_even_valid_tokens(clean_lan_flag, clean_password_file):
    lan_auth.set_password("owner-secret")
    token, _ = lan_auth.issue_token()
    assert lan_auth.lan_request_allowed(_FakeReq("192.168.1.5", token)) is True
    lan_auth.set_lan_enabled(False)
    try:
        # Even a valid token is refused — the switch beats the token
        assert lan_auth.lan_request_allowed(_FakeReq("192.168.1.5", token)) is False
        # Loopback stays open regardless
        assert lan_auth.lan_request_allowed(_FakeReq("127.0.0.1")) is True
        # Flag persists as a plain char for inspection
        assert lan_auth.LAN_FLAG_FILE.read_text(encoding="utf-8").strip() == "0"
    finally:
        lan_auth.set_lan_enabled(True)


def test_lan_disable_logs_out_existing_sessions(clean_lan_flag, clean_password_file):
    lan_auth.set_password("owner-secret")
    token, _ = lan_auth.issue_token()
    lan_auth.set_lan_enabled(False)
    lan_auth.set_lan_enabled(True)
    # The pre-disable token must not come back to life
    assert lan_auth.lan_request_allowed(_FakeReq("192.168.1.5", token)) is False


def test_lan_api_loopback_only(clean_lan_flag):
    from fastapi import HTTPException
    from backend.api import api_get_lan, api_set_lan, LanEnabledBody

    # Loopback can read and flip the switch
    assert api_get_lan(_FakeReq("127.0.0.1"))["enabled"] is True
    assert api_set_lan(_FakeReq("127.0.0.1"), LanEnabledBody(enabled=False))["enabled"] is False
    assert api_get_lan(_FakeReq("127.0.0.1"))["enabled"] is False
    assert api_set_lan(_FakeReq("127.0.0.1"), LanEnabledBody(enabled=True))["enabled"] is True
    # A LAN client can never read or flip it
    with pytest.raises(HTTPException) as exc:
        api_get_lan(_FakeReq("192.168.1.5", "any-token"))
    assert exc.value.status_code == 403
    with pytest.raises(HTTPException) as exc:
        api_set_lan(_FakeReq("192.168.1.5", "any-token"), LanEnabledBody(enabled=False))
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_logout_revokes_the_bearer_token(client, clean_password_file):
    assert (await client.post("/api/auth/setup", json={"password": "owner-secret"})).status_code == 200
    token = (await client.post("/api/auth/login", json={"password": "owner-secret"})).json()["token"]
    assert lan_auth.verify_token(token) is True

    resp = await client.post("/api/auth/logout", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200 and resp.json()["revoked"] is True
    assert lan_auth.verify_token(token) is False

    # Logging out again is a harmless no-op, not an error.
    again = await client.post("/api/auth/logout", headers={"Authorization": f"Bearer {token}"})
    assert again.status_code == 200 and again.json()["revoked"] is False
