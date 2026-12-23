"""LLM-provider plumbing: connect, URL validation, model listing, health.

Split out of ``backend/ops/datasets.py`` (2026-12-16). The SSRF guard and the
DNS-pinned httpx transport live here together because every provider request
(connect probe, health check, model listing) must go through them: addresses
are validated once and the TCP connection is pinned to the validated IP, so a
rebinding DNS answer cannot redirect the api_key-bearing request.
"""

import asyncio
import ipaddress
import json
import logging
import os
import socket
from urllib.parse import urlparse, urlsplit, urlunsplit

import httpx
import pandas as pd

from backend.config import ROOT
from backend.ops.secrets import _harden_secret_file


logger = logging.getLogger(__name__)


# ── DNS-rebinding-resistant transport ────────────────────────────────────────
# validate_provider_url / _ssrf_check resolve every A/AAAA record and reject
# non-public answers, but httpx/httpcore re-resolves at connect time — a hostile
# DNS server could answer public here and private there. We eliminate the
# second resolution by connecting to a validated IP directly. The transport
# below swaps only the *connection* host; the HTTP Host header and TLS SNI
# (httpcore 1.x `sni_hostname` extension, also used for certificate checks)
# stay the original hostname, so virtual-hosting and TLS cert verification
# keep working. IMPORTANT: the URL/authority seen by callers is unchanged.
def _is_public_address(addr) -> bool:
    """Public = globally routable unicast (is_global).

    Checking only is_private let non-global-but-not-private ranges through:
    CGNAT 100.64.0.0/10 (which includes Tailscale and Alibaba's metadata
    address 100.100.100.200). Conversely is_reserved wrongly rejected NAT64
    (64:ff9b::/96), which is_global accepts because it is legitimate egress
    for IPv6-only clients.
    """
    # is_multicast is excluded explicitly: ipaddress reports is_global True
    # for 224.0.0.0/4 on some versions while multicast is never a valid target.
    return bool(addr.is_global and not addr.is_multicast)


def _resolve_validated_target(url: str, *, allow_loopback: bool = False) -> tuple[str, str]:
    """Resolve ALL A/AAAA records of url's host, validate every address, and
    return (chosen_ip, original_host). Raises ValueError on any violation.

    allow_loopback=True keeps the narrow local-LM-Studio exception: only the
    literal name 'localhost' or a loopback literal, and only when every
    resolved address is loopback. Everything else is public-only.
    """
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme {parsed.scheme!r}")
    if parsed.username or parsed.password:
        raise ValueError("URLs must not embed credentials in userinfo")
    host = parsed.hostname or ""
    if not host:
        raise ValueError("URL has no host")
    try:
        infos = socket.getaddrinfo(host, parsed.port, type=socket.SOCK_STREAM)
    except (socket.gaierror, ValueError, OSError) as e:
        raise ValueError(f"Cannot resolve host {host!r} for pinned connection: {e}") from e
    addrs = []
    for info in infos:
        try:
            addrs.append(ipaddress.ip_address(info[4][0]))
        except (ValueError, IndexError) as e:
            raise ValueError(f"Unclassifiable address for host {host!r}") from e
    if not addrs:
        raise ValueError(f"Host {host!r} has no addresses")
    loopback_ok = allow_loopback and (
        host.lower() in _LOOPBACK_HOST_ALLOWLIST or _is_loopback_literal(host)
    )
    for addr in addrs:
        if loopback_ok:
            if not addr.is_loopback:
                raise ValueError(f"Host {host!r} resolves to a non-loopback address {addr}")
        elif not _is_public_address(addr):
            raise ValueError(
                f"Refusing non-public address {addr} for host {host!r} "
                "(private/loopback/link-local/reserved/metadata targets are blocked)"
            )
    chosen = next((a for a in addrs if a.version == 4), addrs[0])
    return str(chosen), host


class _PinnedTransportMixin:
    """Rewrite only the connect target of an httpx.Request to a validated IP."""
    _pinned_ip: str = ""
    _sni_host: str = ""

    def _pinned_request(self, request):
        host_header = request.headers.get("host") or request.url.netloc.decode("ascii")
        headers = [(k, v) for k, v in request.headers.raw if k.lower() != b"host"]
        headers.append((b"host", host_header.encode("ascii")))
        ext = dict(request.extensions)
        ext["sni_hostname"] = self._sni_host  # TLS SNI + certificate host (httpcore 1.x)
        return httpx.Request(
            request.method,
            request.url.copy_with(host=self._pinned_ip),
            headers=headers,
            content=request.read(),
            extensions=ext,
        )


class _PinnedHTTPTransport(_PinnedTransportMixin, httpx.HTTPTransport):
    def __init__(self, pinned_ip: str, sni_host: str, **kwargs):
        super().__init__(**kwargs)
        self._pinned_ip, self._sni_host = pinned_ip, sni_host

    def handle_request(self, request):
        return super().handle_request(self._pinned_request(request))


class _PinnedAsyncHTTPTransport(_PinnedTransportMixin, httpx.AsyncHTTPTransport):
    def __init__(self, pinned_ip: str, sni_host: str, **kwargs):
        super().__init__(**kwargs)
        self._pinned_ip, self._sni_host = pinned_ip, sni_host

    async def handle_async_request(self, request):
        return await super().handle_async_request(self._pinned_request(request))


def _pinned_client(url: str, *, allow_loopback: bool = False,
                   timeout=None, headers=None, **kwargs) -> httpx.Client:
    ip, host = _resolve_validated_target(url, allow_loopback=allow_loopback)
    return httpx.Client(transport=_PinnedHTTPTransport(ip, host),
                        timeout=timeout, headers=headers, **kwargs)


def _pinned_async_client(url: str, *, allow_loopback: bool = False,
                         timeout=None, headers=None, **kwargs) -> httpx.AsyncClient:
    ip, host = _resolve_validated_target(url, allow_loopback=allow_loopback)
    return httpx.AsyncClient(transport=_PinnedAsyncHTTPTransport(ip, host),
                             timeout=timeout, headers=headers, **kwargs)


def _safe_url_for_log(url: str) -> str:
    """Strip anything secret-bearing before echoing a URL in an error/log."""
    try:
        p = urlsplit(url)
        netloc = p.netloc.rsplit("@", 1)[-1] if "@" in p.netloc else p.netloc
        return urlunsplit((p.scheme, netloc, p.path, "****" if p.query else "", ""))
    except Exception:
        return "****"


async def _pinned_loaded_models(client: httpx.AsyncClient, url: str) -> list:
    """Pinned equivalent of LMStudioClient.get_loaded_models (GET /v1/models)."""
    r = await client.get(f"{url.rstrip('/')}/models", timeout=10)
    if r.status_code != 200:
        return []
    data = r.json()
    models = data.get("data", []) if isinstance(data, dict) else []
    if not models and isinstance(data, dict) and "models" in data:
        models = data["models"]
    if not models and isinstance(data, list):
        models = data
    out = []
    for m in models:
        if isinstance(m, dict):
            if "id" not in m:
                m["id"] = m.get("name") or m.get("model") or str(m)
            out.append(m)
        else:
            out.append({"id": m})
    return out


async def _pinned_models_metadata(client: httpx.AsyncClient, url: str) -> dict:
    """Pinned equivalent of LMStudioClient.get_models_metadata (GET /api/v0/models)."""
    base = url.rsplit('/v1', 1)[0] if '/v1' in url else url
    try:
        r = await client.get(f"{base}/api/v0/models")
        if r.status_code == 200:
            data = r.json()
            entries = data.get("data", []) if isinstance(data, dict) else []
            return {m["id"]: m for m in entries if isinstance(m, dict) and "id" in m}
    except Exception:
        logger.debug("Could not fetch pinned provider model metadata", exc_info=True)
    return {}


async def connect_lm_studio(api_url: str, api_key: str = "") -> tuple[str, pd.DataFrame, list, dict]:
    """Hits /v1/models (simple list) and /api/v0/models (metadata: context length) and merges them.

    Both probes use a DNS-pinned client: addresses are validated once and the
    TCP connection goes to that IP (Host header / TLS SNI keep the hostname),
    so a rebinding answer cannot redirect the api_key-bearing request.
    """
    metadata = {}
    try:
        # Validate BEFORE constructing the client: an unsafe host must never
        # receive the caller's api_key (even for a one-shot probe).
        url = validate_provider_url(api_url)
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        client = _pinned_async_client(url, allow_loopback=True, timeout=None, headers=headers)
        try:
            models_raw, meta = await asyncio.gather(
                _pinned_loaded_models(client, url),
                _pinned_models_metadata(client, url),
            )
        finally:
            await client.aclose()

        if not models_raw:
            status = "Connected, but no models loaded."
            df = pd.DataFrame(columns=["id"])
            choices = []
        else:
            model_ids = [m.get("id", f"model_{i}") for i, m in enumerate(models_raw)]
            df = pd.DataFrame({"id": model_ids, "Model": model_ids})
            choices = model_ids
            status = f"Connected — {len(model_ids)} model(s) loaded."

        if meta:
            metadata = meta
            for mid in meta:
                ctx = meta[mid].get("max_context_length", "?")
                status += f"\n  {mid}: context={ctx}"
    except Exception as e:
        logger.error(f"connect_lm_studio failed: {e}", exc_info=True)
        status = f"Connection failed: {e}"
        df = pd.DataFrame(columns=["id"])
        choices = []

    return status, df, choices, metadata


PROVIDER_FILE = ROOT / "records" / ".provider.json"
DEFAULT_API_URL = "http://127.0.0.1:1234/v1"


def normalize_provider_url(raw: str) -> str:
    """Clean an LLM-provider base URL. Prepends http:// when the scheme is
    missing (the classic agent mistake that surfaces later as httpx
    "Request URL is missing an 'http://' or 'https://' protocol").

    Raises:
        ValueError: when the result still has no http(s) scheme or no host.
    """
    from urllib.parse import urlparse
    raw_url = (raw or "").strip()
    if "://" in raw_url and not urlparse(raw_url).netloc:
        # e.g. "http://" — rstrip('/') would otherwise turn it into "http:"
        # and the naive scheme-prepend below would invent a host named "http".
        raise ValueError(f"Bad provider URL {_safe_url_for_log(raw)!r} — missing host")
    url = raw_url.rstrip("/")
    if url and "://" not in url:
        url = "http://" + url
    host = urlparse(url).hostname or ""

    # Any non-empty host is syntactically fine here (single-label LAN names
    # included); the SSRF guard in validate_provider_url decides whether its
    # addresses may actually be contacted.
    def _host_ok(h: str) -> bool:
        return bool(h)

    if urlparse(url).scheme not in ("http", "https") or not _host_ok(host):
        raise ValueError(
            f"Bad provider URL {_safe_url_for_log(raw)!r} — use http(s)://host[:port][/v1] "
            "(e.g. http://127.0.0.1:1234/v1)."
        )
    return url


# Narrow SSRF allowlist for this *local* app: LM Studio normally listens on
# loopback, so 127.0.0.1/8 and ::1 (plus the literal name "localhost" when it
# resolves only to loopback) are explicitly permitted. Everything else must
# resolve to public addresses only. Private LAN addresses are deliberately NOT
# allowed: the API accepts a URL from an untrusted agent/UI request and attaches
# the caller's api_key to it, so an internal host would be an SSRF credential
# exfiltration target. Operators wanting a LAN provider can put a public DNS
# name / reverse proxy in front of it.
#
# Why ANY loopback port stays allowed instead of only the configured/default
# LM Studio URL: local model servers live on user-chosen ports (LM Studio,
# llama.cpp, vLLM, Ollama), and the Connect flow validates a typed URL before
# it is ever saved as the default — restricting this to the saved URL would
# break connecting to a new port. The exposure is bounded: only loopback
# literals (never private LAN ranges), LAN callers already need a Bearer token,
# and cross-site browser requests to mutating endpoints are rejected by the
# CSRF check in backend/main.py. A LAN-authenticated caller can therefore probe
# services on the server machine's loopback, which is the same trust level as
# an operator at the keyboard for this single-user app.
_LOOPBACK_HOST_ALLOWLIST = frozenset({"localhost"})


def _is_loopback_literal(host: str) -> bool:
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def validate_provider_url(raw: str) -> str:
    """normalize_provider_url + SSRF guard. Returns the normalized URL or raises
    ValueError. Every explicit api_url reaching the provider is routed here so
    the per-run api_key can never be attached to an internal/metadata host.

    Resolves ALL A/AAAA records (`gethostbyname` would check only the first IPv4
    answer and let a private AAAA or second A record through) via the shared
    `_resolve_validated_target` guard. If a host has no DNS answer at all there
    is no internal address to vet, so it is allowed to fail naturally at connect
    time (this preserves back-compat with saved placeholder URLs).

    DNS rebinding between validation and connect is defeated at the transport
    layer: provider requests use `_pinned_async_client`, which connects to the
    validated IP (Host header + TLS SNI keep the original hostname). This
    function stays URL-in/URL-out for compatibility with existing callers/tests.
    """
    url = normalize_provider_url(raw)
    try:
        _resolve_validated_target(url, allow_loopback=True)
    except ValueError as e:
        # Back-compat: unresolvable placeholders are allowed to fail at connect
        # time; the pinned client itself still fails closed (it needs an IP).
        if "Cannot resolve host" in str(e):
            logger.warning("Provider host %r did not resolve during SSRF validation",
                           urlparse(url).hostname)
            return url
        raise
    return url


def get_default_provider() -> dict:
    """Server-side default provider. URL only — api keys are memory-only
    by security policy and are never persisted."""
    url = ""
    try:
        if PROVIDER_FILE.exists():
            url = (json.loads(PROVIDER_FILE.read_text(encoding="utf-8")) or {}).get("url", "") or ""
    except Exception:
        logger.warning(f"Failed to read provider file {PROVIDER_FILE}", exc_info=True)
    return {"url": url, "set": bool(url)}


async def set_default_provider(url: str, api_key: str = "") -> dict:
    """Validate, probe, and persist the default provider URL (key never stored)."""
    normalized = validate_provider_url(url)
    os.makedirs(PROVIDER_FILE.parent, exist_ok=True)
    PROVIDER_FILE.write_text(json.dumps({"url": normalized}), encoding="utf-8")
    _harden_secret_file(PROVIDER_FILE)
    try:
        health = await check_provider_health(normalized, api_key=api_key)
    except Exception:
        logger.warning("Provider probe after save failed", exc_info=True)
        health = {"reachable": False, "latency_ms": None, "models_loaded": 0, "models": []}
    return {"url": normalized, **health}


def resolve_api_url(explicit: str = "") -> str:
    """Run-time provider URL: explicit per-run override, else the saved
    default, else the LM Studio default. Every branch is normalized and
    SSRF-checked before the URL (and possibly an api_key) reaches the network;
    an unsafe URL raises ValueError so no request is made at all.

    Callers in api.py (connect, provider health, models, run/start, batch/start,
    model-queue/start, resume, retry-failed) invoke this synchronously;
    ValueError becomes an HTTP error there, which is the intended fail-closed
    behavior.
    """
    if (explicit or "").strip():
        return validate_provider_url(explicit.strip())
    saved = get_default_provider()["url"] or DEFAULT_API_URL
    return validate_provider_url(saved)


async def check_provider_health(api_url: str = "", timeout: float = 10.0,
                                api_key: str = "") -> dict:
    """Is the LLM backend serving? Times GET <url>/models and counts models.

    Answers the "is LM Studio actually up" question without burning a run.
    Never raises — unreachable backends yield reachable=False + error text.
    """
    import time as _time
    try:
        url = resolve_api_url(api_url)
    except ValueError as e:
        # Keep the documented "never raises" contract for an SSRF-rejected URL.
        return {"url": (api_url or "").strip(), "reachable": False, "latency_ms": 0,
                "models_loaded": 0, "models": [], "error": f"ValueError: {e}"[:300]}
    start = _time.monotonic()
    try:
        # Pin the validated IP at connect time so a DNS rebind cannot redirect
        # this probe to an internal host after validate_provider_url checked it.
        # Probe-only key: sent on this request, never stored.
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
        async with _pinned_async_client(url, allow_loopback=True, timeout=timeout,
                                        headers=headers) as c:
            r = await c.get(f"{url.rstrip('/')}/models")
            r.raise_for_status()
            data = r.json()
        models = [m.get("id", "?") for m in data.get("data", []) if isinstance(m, dict)]
        return {"url": url, "reachable": True,
                "latency_ms": round((_time.monotonic() - start) * 1000),
                "models_loaded": len(models), "models": models}
    except Exception as e:
        return {"url": url, "reachable": False,
                "latency_ms": round((_time.monotonic() - start) * 1000),
                "models_loaded": 0, "models": [],
                "error": f"{type(e).__name__}: {e}"[:300]}


async def list_provider_models(api_url: str = "") -> dict:
    """Loaded-model IDs at the provider (default or explicit URL).

    Never raises — a dead backend yields an empty list plus error text,
    so agents can branch on it instead of catching HTTP 500s.
    """
    try:
        url = resolve_api_url(api_url)
    except ValueError as e:
        return {"url": (api_url or "").strip(), "models": [],
                "error": f"ValueError: {e}"[:300]}
    try:
        client = _pinned_async_client(url, allow_loopback=True, timeout=None)
        try:
            models_raw = await _pinned_loaded_models(client, url)
        finally:
            await client.aclose()
    except Exception as e:
        return {"url": url, "models": [],
                "error": f"{type(e).__name__}: {e}"[:300]}
    ids = [m.get("id", f"model_{i}") for i, m in enumerate(models_raw or [])]
    return {"url": url, "models": ids}
