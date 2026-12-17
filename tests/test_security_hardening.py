"""Security hardening regressions: DNS rebinding / IP pinning and secret-at-rest.

Covers the four deferrals closed in this change set:
- rebinding hostnames (public on validation, private on re-resolution)
- rejecting *every* A/AAAA address (not just the first)
- the narrow loopback allowlist for local LM Studio
- DPAPI wrap/unwrap with a legacy-plaintext read path (never logging values)
"""
import json
import socket

import httpx
import pytest


def _addr_info(ip, port=443, family=socket.AF_INET):
    return [(family, socket.SOCK_STREAM, 6, "", (ip, port))]


# ── DNS rebinding / IP pinning ───────────────────────────────────────────────

def test_rebinding_public_then_private_is_rejected(monkeypatch):
    import backend.ops.datasets as ds

    calls = {"n": 0}

    def fake_getaddrinfo(host, port, *a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            return _addr_info("93.184.216.34")  # public — passes validation
        return _addr_info("169.254.169.254")    # metadata IP on re-resolution

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    url = "http://rebind.example.com/v1"
    assert ds._resolve_validated_target(url)[0] == "93.184.216.34"
    # The rebind must be caught on the next validation — never connect to it.
    with pytest.raises(ValueError) as exc:
        ds._resolve_validated_target(url)
    assert "169.254.169.254" in str(exc.value)


def test_all_addresses_are_checked(monkeypatch):
    import backend.ops.datasets as ds

    mixed = _addr_info("93.184.216.34") + _addr_info("10.0.0.5")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: mixed)
    with pytest.raises(ValueError) as exc:
        ds._resolve_validated_target("https://mixed.example.com", allow_loopback=False)
    assert "10.0.0.5" in str(exc.value)

    # A private IPv6 (AAAA) answer must also be rejected.
    v6 = [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("fd00::1", 443, 0, 0))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: v6)
    with pytest.raises(ValueError):
        ds._resolve_validated_target("https://v6.example.com", allow_loopback=False)


def test_loopback_allowlist_still_works(monkeypatch):
    import backend.ops.datasets as ds

    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda *a, **k: _addr_info("127.0.0.1", port=1234))
    assert ds._resolve_validated_target(
        "http://127.0.0.1:1234/v1", allow_loopback=True)[0] == "127.0.0.1"
    assert ds.validate_provider_url("http://localhost:1234/v1") == \
        "http://localhost:1234/v1"
    # A non-allowlisted hostname resolving to loopback is still refused.
    with pytest.raises(ValueError):
        ds._resolve_validated_target("http://evil.example.com/v1", allow_loopback=True)


def test_pinned_transport_keeps_host_header_and_sni():
    import backend.ops.datasets as ds

    transport = ds._PinnedHTTPTransport("93.184.216.34", "example.com")
    request = httpx.Request("GET", "https://example.com:8443/a?q=1",
                            headers={"X-Test": "1"})
    pinned = transport._pinned_request(request)
    assert pinned.url.host == "93.184.216.34"
    assert pinned.url.port == 8443
    assert pinned.headers["host"] == "example.com:8443"
    assert pinned.headers["x-test"] == "1"
    assert pinned.extensions["sni_hostname"] == "example.com"


def test_gaia_ssrf_check_rejects_any_private_hop(monkeypatch):
    from backend.benchmarks import gaia

    infos = _addr_info("93.184.216.34") + _addr_info("192.168.1.10")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: infos)
    reason = gaia._ssrf_check("http://example.com/page")
    assert reason is not None and "192.168.1.10" in reason


# ── Secrets at rest ──────────────────────────────────────────────────────────

def test_dpapi_roundtrip_or_graceful_fallback():
    from backend.ops import secrets as secret_store

    stored, protected = secret_store._protect_secret("unit-secret-value")
    assert isinstance(stored, str) and isinstance(protected, bool)
    assert secret_store._read_secret(stored) == "unit-secret-value"
    if protected:
        assert stored.startswith(secret_store._DPAPI_PREFIX)
        assert "unit-secret-value" not in stored  # never stored in the clear


def test_legacy_plaintext_hf_token_read(tmp_path, monkeypatch):
    from backend.ops import datasets as ds
    from backend.ops import dataset_install

    fake = tmp_path / ".hf_token"
    fake.write_text("legacy_token_abc", encoding="utf-8")
    monkeypatch.setattr(dataset_install, "HF_TOKEN_FILE", fake)
    assert ds._load_hf_token() == "legacy_token_abc"


def test_webhook_store_wrap_and_legacy_read(tmp_path, monkeypatch):
    from backend.ops import datasets as ds
    from backend.ops import webhooks as wh

    f = tmp_path / ".webhooks.json"
    monkeypatch.setattr(wh, "WEBHOOK_FILE", f)
    url = "https://agent.example.com/hook"

    # Legacy plaintext file is still readable.
    f.write_text(json.dumps([{"id": "x", "url": url, "created_at": 1}]),
                 encoding="utf-8")
    assert wh._load()[0]["url"] == url

    # New writes are DPAPI-wrapped when available and round-trip transparently.
    wh._save([{"id": "x", "url": url, "created_at": 1}])
    assert wh._load()[0]["url"] == url
    from backend.ops.secrets import _protect_secret
    if _protect_secret(url)[1]:
        assert url not in f.read_text(encoding="utf-8")


def test_cli_config_wrap_and_legacy_read(tmp_path, monkeypatch):
    import cli

    f = tmp_path / ".cli_config.json"
    monkeypatch.setattr(cli, "CLI_CONFIG", f)
    f.write_text(json.dumps({"api_url": "http://x", "api_key": "legacykey"}),
                 encoding="utf-8")
    assert cli._get_saved_api_key() == "legacykey"

    assert cli._save_config({"api_url": "http://x", "api_key": "newkey"}) is True
    assert cli._get_saved_api_key() == "newkey"
