"""Dataset scan/install, provider connect, secrets, Docker status."""

import base64
import ctypes
import getpass
import json
import logging
import os
import socket
import subprocess
import sys
import time
import secrets
import asyncio
import ipaddress
from pathlib import Path
from typing import List
from urllib.parse import urlparse, urlsplit, urlunsplit

import pandas as pd
import httpx
from sqlalchemy.orm import joinedload

from backend.config import ROOT, EXE_DIR, BENCH_NAMES, DATASETS
from backend.database import Run, get_db

import backend.ops.state as _state  # noqa: E402
from backend.ops.state import (  # noqa: E402
    _docker_daemon_running,
    _LB_API_URL,
)
from backend.ops.stats import _compute_result_stats


logger = logging.getLogger(__name__)

# Docker-only benchmarks (benchmax-sandbox image + running daemon). These BLOCK a run
# without Docker because every sample needs the sandbox. Kept at module level so the
# invariant test can pin it against BENCHMARK_META["docker"] — a new Docker benchmark
# must be added here too, or readiness silently reports "ready" and the whole run skips.
_DOCKER_BENCHMARKS = {
    "Aider Polyglot", "Aider Polyglot (Native)", "HumanEval", "HumanEval+",
    "BigCodeBench", "BigCodeBench-Hard", "LiveCodeBench",
}
# Partial-Docker benchmarks: only one slice needs the sandbox (LiveBench coding,
# CRUXEval input generation). These WARN but never block.
_DOCKER_PARTIAL_BENCHMARKS = {"LiveBench", "CRUXEval"}

_dataset_scan_cache: pd.DataFrame | None = None
_dataset_scan_cache_time: float = 0.0
_DATASET_SCAN_CACHE_TTL = 30.0  # seconds

HF_TOKEN_FILE = ROOT / "records" / ".hf_token"
LB_SETTINGS_FILE = ROOT / "records" / ".lb_settings"


# ── Windows DPAPI at-rest protection (stdlib + ctypes only) ──────────────────
# chmod(0o600) is largely ineffective on NTFS, so on Windows we wrap app-owned
# secrets with DPAPI (CryptProtectData) — the ciphertext is tied to the current
# user/machine. Where crypt32 is unavailable (or fails) we fall back to
# plaintext and emit a clear WARNING; we never claim protection we don't have.
# On-disk format is backward compatible: a wrapped value carries a magic
# prefix, any other value is treated as legacy plaintext. Secret values are
# never logged — only exception type names.
_DPAPI_PREFIX = "BMDPAPI1:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_ulong),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


def _crypt32():
    """Return crypt32 on Windows, else None. Guarded; stdlib only."""
    if os.name != "nt":
        return None
    try:
        return ctypes.WinDLL("crypt32", use_last_error=True)
    except Exception:
        return None


def _local_free(ptr) -> None:
    """Free a DPAPI output buffer (LocalFree lives in kernel32, not crypt32)."""
    try:
        ctypes.WinDLL("kernel32", use_last_error=True).LocalFree(ptr)
    except Exception:
        pass


def _dpapi_protect(text: str) -> str | None:
    """Return a DPAPI-wrapped base64 value, or None when unavailable/failed."""
    dll = _crypt32()
    if dll is None:
        return None
    try:
        data = text.encode("utf-8")
        buf = ctypes.create_string_buffer(data)
        src = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        dst = _DATA_BLOB()
        ok = dll.CryptProtectData(ctypes.byref(src), None, None, None, None,
                                  _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(dst))
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            raw = ctypes.string_at(dst.pbData, dst.cbData)
        finally:
            _local_free(dst.pbData)
        return _DPAPI_PREFIX + base64.b64encode(raw).decode("ascii")
    except Exception as e:
        logger.warning("DPAPI protection unavailable (%s); falling back to plaintext at rest",
                       type(e).__name__)
        return None


def _dpapi_unprotect(stored: str) -> str:
    """Unwrap a DPAPI value; '' on failure. Only called for prefixed values."""
    dll = _crypt32()
    if dll is None:
        return ""
    try:
        raw = base64.b64decode(stored[len(_DPAPI_PREFIX):])
        buf = ctypes.create_string_buffer(raw)
        src = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        dst = _DATA_BLOB()
        ok = dll.CryptUnprotectData(ctypes.byref(src), None, None, None, None,
                                    _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(dst))
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.string_at(dst.pbData, dst.cbData).decode("utf-8")
        finally:
            _local_free(dst.pbData)
    except Exception as e:
        logger.warning("Could not decrypt DPAPI-wrapped secret (%s); value unavailable",
                       type(e).__name__)
        return ""


def _protect_secret(value: str) -> tuple[str, bool]:
    """Return (stored_value, protected). Falls back to plaintext with a WARNING."""
    if not value:
        return value, False
    wrapped = _dpapi_protect(value)
    if wrapped is not None:
        return wrapped, True
    logger.warning(
        "Secret cannot be DPAPI-protected on this platform — writing PLAINTEXT "
        "to an app-owned records/ file; secure the directory manually"
    )
    return value, False


def _read_secret(stored: str) -> str:
    """Read a value written by _protect_secret; legacy plaintext stays readable."""
    if not stored:
        return ""
    if not stored.startswith(_DPAPI_PREFIX):
        return stored
    return _dpapi_unprotect(stored)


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
    return not (addr.is_private or addr.is_loopback or addr.is_link_local
                or addr.is_reserved or addr.is_multicast or addr.is_unspecified)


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


def _dataset_files(rel_path) -> list:
    """Normalize a DATASETS path entry (str or list of str) into a list of paths."""
    if isinstance(rel_path, (list, tuple)):
        return list(rel_path)
    return [rel_path]


def _path_size(path: Path) -> int:
    """Total bytes for a file, or for every file under a directory."""
    try:
        if path.is_file():
            return path.stat().st_size
        if path.is_dir():
            total = 0
            for root, _dirs, fnames in os.walk(path):
                for fn in fnames:
                    try:
                        total += os.path.getsize(os.path.join(root, fn))
                    except OSError:
                        pass
            return total
    except OSError:
        pass
    return 0


def format_dataset_size(num_bytes: int) -> str:
    """Human-readable dataset size: '~1 MB' below a megabyte, then MB/GB."""
    if not num_bytes or num_bytes <= 0:
        return "—"
    mb = num_bytes / (1024 * 1024)
    if mb < 1:
        return "~1 MB"
    if mb < 10:
        return f"{mb:.1f} MB"
    if mb < 1024:
        return f"{mb:.0f} MB"
    return f"{mb / 1024:.2f} GB"


def _docker_runtime_issues(benchmark_name: str, blocking: bool) -> List[dict]:
    """Probe Docker daemon + benchmax-sandbox image, return readiness issues.

    Args:
        benchmark_name: Benchmark being checked.
        blocking: True → severity "blocking" (run cannot start); False →
            severity "warning" (run starts anyway, affected slice degraded).

    Returns:
        Empty list when Docker is fully usable (or Docker checks disabled).
    """
    from backend.config import SANDBOX_USE_DOCKER
    if not SANDBOX_USE_DOCKER:
        return []
    native = benchmark_name == "Aider Polyglot (Native)"
    if native:
        from backend.sandbox.aider_native_runner import image_available
        probe = image_available
    else:
        from backend.sandbox.docker_executor import _image_exists
        probe = _image_exists
    daemon_running = _docker_daemon_running()
    try:
        image_built = probe()
    except Exception:
        image_built = False
    if daemon_running and image_built:
        return []
    severity = "blocking" if blocking else "warning"
    if blocking:
        if not daemon_running:
            message = f"{benchmark_name} needs Docker running (start Docker Desktop first)."
        elif native:
            message = (f"{benchmark_name} needs the benchmax-aider-bench image "
                       "(run: python scripts/aider_native.py build).")
        else:
            message = f"{benchmark_name} needs Docker image (click Build Docker Image)."
    else:
        missing = "Docker running" if not daemon_running else "Docker image"
        message = (
            f"{benchmark_name} coding questions need {missing} "
            f"({'start Docker Desktop' if not daemon_running else 'click Build Docker Image'}) — "
            "they will be skipped without it, other categories run normally."
        )
    return [{
        "benchmark": benchmark_name,
        "kind": "runtime",
        "severity": severity,
        "message": message,
        "action": "download_runtime",
    }]


def check_benchmark_readiness(benchmark_name: str, quick_test: bool = False) -> List[dict]:
    """Return a list of readiness issues for a benchmark.

    An empty list means the benchmark is ready to start. Each issue has keys:
    benchmark, kind (``dataset`` | ``runtime``), severity (``blocking`` |
    ``warning``), message, action (``install_dataset`` | ``download_runtime``).
    ``blocking`` issues prevent the run; ``warning`` issues (partial-Docker
    benchmarks like LiveBench) still allow it, with degraded slices.
    """
    issues: List[dict] = []

    # Custom benchmarks carry their samples in records/custom_benchmarks —
    # no data/ datasets and no Docker runtimes apply.
    from backend.ops.custom import is_custom_benchmark
    if is_custom_benchmark(benchmark_name):
        return []

    # Datasets are only required for full runs; quick_test uses the bundled mini set.
    if not quick_test:
        entry = DATASETS.get(benchmark_name)
        if entry:
            rel_path, _ = entry
            missing = []
            for f in _dataset_files(rel_path):
                candidates = [ROOT / f, Path.cwd() / f]
                if EXE_DIR:
                    candidates.extend([EXE_DIR / f, EXE_DIR.parent / f])
                if not any(p.exists() for p in candidates):
                    missing.append(f)
            if missing:
                issues.append({
                    "benchmark": benchmark_name,
                    "kind": "dataset",
                    "severity": "blocking",
                    "message": f"The {benchmark_name} dataset is not installed (missing: {', '.join(missing)}).",
                    "action": "install_dataset",
                })

    if benchmark_name in _DOCKER_BENCHMARKS:
        issues.extend(_docker_runtime_issues(benchmark_name, blocking=True))
    elif benchmark_name in _DOCKER_PARTIAL_BENCHMARKS:
        issues.extend(_docker_runtime_issues(benchmark_name, blocking=False))

    return issues


def _scan_datasets() -> pd.DataFrame:
    global _dataset_scan_cache, _dataset_scan_cache_time
    now = time.time()
    if _dataset_scan_cache is not None and (now - _dataset_scan_cache_time) < _DATASET_SCAN_CACHE_TTL:
        return _dataset_scan_cache

    import json as _json
    from backend.config import BENCHMARK_META
    rows = []
    for name, (rel_path, _) in DATASETS.items():
        files = _dataset_files(rel_path)
        sample_count = "—"
        total_bytes = 0
        found = True
        for f in files:
            candidates = [ROOT / f, Path.cwd() / f]
            if EXE_DIR:
                candidates.extend([EXE_DIR / f, EXE_DIR.parent / f])
            existing = next((p for p in candidates if p.exists()), None)
            if existing is None:
                found = False
                break
            total_bytes += _path_size(existing)
            # Use static count from BENCHMARK_META when available (avoids reading 500 MB files).
            if sample_count == "—" and name in BENCHMARK_META:
                sample_count = f"{BENCHMARK_META[name]['samples']:,}"
            if sample_count == "—":
                for p in candidates:
                    if p.exists():
                        try:
                            # For small/medium files just count JSON length; for huge files this fallback is skipped above.
                            data = _json.loads(p.read_text(encoding="utf-8"))
                            sample_count = str(len(data)) if isinstance(data, list) else str(len(data.keys()))
                            # Normalise with commas
                            try:
                                sample_count = f"{int(sample_count):,}"
                            except Exception:
                                pass
                        except Exception:
                            logger.warning(f"Failed to read dataset file {p}", exc_info=True)
                            sample_count = "?"
                        break
        meta = BENCHMARK_META.get(name, {})
        rows.append({
            "Benchmark": name,
            "Installed": "✅" if found else "❌",
            "Samples": sample_count if found else "—",
            "Size": format_dataset_size(total_bytes) if found else "—",
            "Category": meta.get("category", "—"),
            "Docker": "🐳" if meta.get("docker") else ("◐" if meta.get("docker_partial") else ""),
            "Vision": "👁" if meta.get("vision") else "",
            "Short": meta.get("short", ""),
        })
    result = pd.DataFrame(rows)
    _dataset_scan_cache = result
    _dataset_scan_cache_time = now
    return result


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


async def set_default_provider(url: str) -> dict:
    """Validate, probe, and persist the default provider URL (key never stored)."""
    normalized = validate_provider_url(url)
    os.makedirs(PROVIDER_FILE.parent, exist_ok=True)
    PROVIDER_FILE.write_text(json.dumps({"url": normalized}), encoding="utf-8")
    _harden_secret_file(PROVIDER_FILE)
    try:
        health = await check_provider_health(normalized)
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


async def check_provider_health(api_url: str = "", timeout: float = 10.0) -> dict:
    """Is the LLM backend serving? Times GET <url>/models and counts models.

    Answers the "is LM Studio actually up" question without burning a run.
    Never raises — unreachable backends yield reachable=False + error text.
    """
    import time as _time
    url = resolve_api_url(api_url)
    start = _time.monotonic()
    try:
        # Pin the validated IP at connect time so a DNS rebind cannot redirect
        # this probe to an internal host after validate_provider_url checked it.
        async with _pinned_async_client(url, allow_loopback=True, timeout=timeout) as c:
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
    url = resolve_api_url(api_url)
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


_DEFAULT_FETCH_TIMEOUT = 3600  # seconds
# Above this size a JSON dataset is only structurally checked (truncation)
# instead of parsed fully: loading a 500 MB file just to validate it would
# spike memory during an active benchmark run.
_JSON_FULL_CHECK_MAX_BYTES = 64 * 1024 * 1024


def _fetch_timeout() -> int:
    """Download timeout for fetch scripts, overridable per deployment.

    The old hard 120 s killed LiveCodeBench (~587 MB), MMMU-Pro images, the
    19 BFCL files and GAIA mid-download. BENCHMAX_DATASET_FETCH_TIMEOUT is in
    seconds; invalid/non-positive values fall back to the generous default.
    """
    raw = os.environ.get("BENCHMAX_DATASET_FETCH_TIMEOUT", "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_FETCH_TIMEOUT
    return value if value > 0 else _DEFAULT_FETCH_TIMEOUT


def _resolve_dataset_file(rel_file: str) -> Path | None:
    """Locate one dataset file exactly like the scan/readiness logic does."""
    candidates = [ROOT / rel_file, Path.cwd() / rel_file]
    if EXE_DIR:
        candidates.extend([EXE_DIR / rel_file, EXE_DIR.parent / rel_file])
    return next((p for p in candidates if p.exists()), None)


def _check_json_structure(path: Path) -> None:
    """Cheap truncation check for a huge JSON file (no full parse).

    Verifies it is non-empty, starts with an array/object and ends with the
    matching closer. A partial write almost always breaks one of these.
    """
    size = path.stat().st_size
    if size == 0:
        raise ValueError("empty file")
    with open(path, "rb") as f:
        head = f.read(4096).lstrip()
        f.seek(max(0, size - 4096))
        tail = f.read().rstrip()
    closers = {b"[": b"]", b"{": b"}"}
    first = head[:1]
    if first not in closers:
        raise ValueError("does not start with a JSON array/object")
    if not tail.endswith(closers[first]):
        raise ValueError("truncated (missing closing bracket)")


def _validate_installed_dataset(rel_path) -> str | None:
    """Light post-install check; return an error message or None when OK.

    Every expected file must exist (same path resolution as the scan) and each
    JSON file must parse. Non-JSON entries are only required to exist, so this
    stays generic across the different dataset shapes.
    """
    for rel_file in _dataset_files(rel_path):
        path = _resolve_dataset_file(rel_file)
        if path is None:
            return f"expected file was not written: {rel_file}"
        if path.suffix.lower() != ".json":
            continue
        try:
            if path.stat().st_size > _JSON_FULL_CHECK_MAX_BYTES:
                _check_json_structure(path)
            else:
                with open(path, encoding="utf-8") as f:
                    json.load(f)
        except Exception as e:
            return f"{rel_file} is not valid JSON ({type(e).__name__}: {e})"
    return None


async def install_dataset(bench_name: str, hf_token: str = "") -> str:
    """Install a single benchmark dataset by running its fetch script.

    Args:
        bench_name: Benchmark name (e.g. "HumanEval", "MMLU-Pro").
        hf_token: Optional HuggingFace token for gated datasets.

    Returns:
        str: Status message with success/error details.
    """
    entry = DATASETS.get(bench_name)
    if not entry:
        return f"No dataset entry for {bench_name}."
    _, script_rel = entry
    if not script_rel:
        return f"{bench_name} does not require installation (bundled)."
    script = ROOT / script_rel
    if not script.exists():
        return f"Fetch script not found: {script}"

    env = os.environ.copy()
    if hf_token:
        env["HF_TOKEN"] = hf_token
    else:
        saved_token = _load_hf_token()
        if saved_token:
            env["HF_TOKEN"] = saved_token

    timeout = _fetch_timeout()
    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, str(script)],
            capture_output=True, text=True, timeout=timeout, env=env,
        )
        output = (result.stdout + "\n" + result.stderr).strip()
        if result.returncode == 0:
            problem = _validate_installed_dataset(entry[0])
            if problem:
                return (
                    f"{bench_name} install reported success but the dataset looks "
                    f"invalid: {problem}"
                )
            global _dataset_scan_cache, _dataset_scan_cache_time
            _dataset_scan_cache = None
            return f"{bench_name} installed successfully."
        else:
            return f"Installation failed:\n{output[:500]}"
    except subprocess.TimeoutExpired:
        return (
            f"Installation timed out for {bench_name} after {timeout}s. The download "
            "was interrupted and a partial file may have been written. Re-run the "
            "install to finish it (set BENCHMAX_DATASET_FETCH_TIMEOUT to raise the limit)."
        )
    except Exception as e:
        return f"Error: {e}"


async def install_all_missing(hf_token: str = "") -> str:
    """Install all benchmark datasets that are not yet present on disk.

    Args:
        hf_token: Optional HuggingFace token for gated datasets.

    Returns:
        str: Summary of which datasets were installed/skipped/failed.
    """
    results = []
    for name in BENCH_NAMES:
        entry = DATASETS.get(name)
        if not entry:
            continue
        rel_path, script_rel = entry
        files = _dataset_files(rel_path)
        found = True
        for f in files:
            candidates = [ROOT / f, Path.cwd() / f]
            if EXE_DIR:
                candidates.extend([EXE_DIR / f, EXE_DIR.parent / f])
            if not any(p.exists() for p in candidates):
                found = False
                break
        if found:
            continue
        status = await install_dataset(name, hf_token)
        results.append(f"{name}: {status}")
    global _dataset_scan_cache, _dataset_scan_cache_time
    _dataset_scan_cache = None
    return "\n".join(results) if results else "All datasets already installed."


async def build_docker_image() -> str:
    """Build the benchmax-sandbox Docker image with all runtimes.

    Returns:
        str: Status message with success/error details.
    """
    from backend.sandbox.docker_executor import build_image, _docker_available, _image_exists

    if not _docker_available():
        return "Docker is not available or not running. Install Docker Desktop and try again."

    if _image_exists():
        return "Docker image already built. Ready to run benchmarks."

    # Run build in thread to avoid blocking the event loop
    result = await asyncio.to_thread(build_image)
    if result["success"]:
        return "Docker image built successfully. All runtimes ready."
    else:
        return f"Docker build failed: {result.get('error', 'unknown error')}"


async def get_docker_status() -> dict:
    """Check Docker availability and image status.

    Returns:
        dict with keys: available (bool), image_exists (bool), message (str).
    """
    from backend.sandbox.docker_executor import _docker_available, _image_exists

    available = _docker_available()
    if not available:
        return {"available": False, "image_exists": False,
                "message": "Docker is not installed or not running."}

    exists = _image_exists()
    if exists:
        return {"available": True, "image_exists": True,
                "message": "Docker image ready."}
    else:
        return {"available": True, "image_exists": False,
                "message": "Docker found but image not built yet. Click 'Build Image' to create it."}


def _load_hf_token() -> str:
    if HF_TOKEN_FILE.exists():
        try:
            stored = HF_TOKEN_FILE.read_text(encoding="utf-8").strip()
            # Legacy plaintext gets re-protected on first read, not just next save.
            _migrate_legacy_secret(HF_TOKEN_FILE, stored)
            return _read_secret(stored)
        except Exception:
            logger.warning(f"Failed to read HF token file {HF_TOKEN_FILE}", exc_info=True)
    return ""


def mask_secret(secret: str) -> dict:
    """Return only a constant mask + a boolean — never a prefix or a length.

    Used at the API response boundary by the token and leaderboard-settings
    endpoints so no secret characters leak to callers.
    """
    return {"token": "****", "set": bool(secret)}


def _harden_secret_file(path, *, protected: bool = True) -> None:
    """Best-effort file-permission restriction on an app-owned secret file.

    `chmod(0o600)` is largely ineffective on NTFS; on Windows also try an icacls
    grant to the current user only (guarded subprocess, no shell, no secret
    values in args/logs). `protected=True` means the value itself was wrapped
    with DPAPI, so plaintext exposure is already mitigated and no WARNING is
    needed. When DPAPI was unavailable the caller passes False and we emit a
    clear WARNING — we never claim protection we don't have.
    """
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass
    if os.name == "nt":
        try:
            user = os.environ.get("USERDOMAIN", "") + "\\" + os.environ.get("USERNAME", "")
            if not user.strip("\\"):
                user = getpass.getuser()
            # One argv element, no embedded quotes: icacls parses
            # `DOMAIN\user:(R,W)` itself; `"user":(R,W)` becomes a literal
            # quoted principal that icacls rejects.
            proc = subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(R,W)"],
                capture_output=True, timeout=10, check=False,
            )
            if proc.returncode != 0:
                logger.warning(
                    "icacls could not restrict ACL on %s (exit %s); secure the "
                    "records/ directory manually", path, proc.returncode,
                )
        except Exception:
            logger.warning(
                "Could not restrict Windows ACL on %s; secure the records/ "
                "directory manually", path,
            )
    if not protected:
        logger.warning(
            "Secret file %s stores credentials in PLAINTEXT (DPAPI unavailable "
            "and chmod is ineffective on NTFS — best-effort ACL only; do not "
            "share this directory)", path,
        )


def _migrate_legacy_secret(path, stored: str) -> None:
    """Re-protect a legacy plaintext secret in place on first read.

    Older builds wrote these files unwrapped; wrapping only on the next save
    leaves the plaintext on disk indefinitely. Best effort only: if DPAPI is
    unavailable (or the rewrite fails) we keep the readable plaintext and
    never raise into the caller.
    """
    if not stored or stored.startswith(_DPAPI_PREFIX):
        return
    try:
        wrapped = _dpapi_protect(stored)
        if wrapped is None:
            return
        path.write_text(wrapped, encoding="utf-8")
        _harden_secret_file(path, protected=True)
    except Exception:
        logger.warning("Could not migrate legacy plaintext secret at %s", path,
                       exc_info=True)


def _save_hf_token(token: str) -> str:
    try:
        os.makedirs(HF_TOKEN_FILE.parent, exist_ok=True)
        stored, protected = _protect_secret(token.strip())
        HF_TOKEN_FILE.write_text(stored, encoding="utf-8")
        _harden_secret_file(HF_TOKEN_FILE, protected=protected)
        return "Token saved."
    except Exception as e:
        return f"Failed to save token: {e}"


def save_lb_api_key(key: str) -> str:
    """Save the Supabase API key for online leaderboard sync.

    Args:
        key: The Supabase anon/service key.

    Returns:
        str: Status message ("Saved.").
    """
    try:
        os.makedirs(LB_SETTINGS_FILE.parent, exist_ok=True)
        stored, protected = _protect_secret(key)
        LB_SETTINGS_FILE.write_text(stored, encoding="utf-8")
        _harden_secret_file(LB_SETTINGS_FILE, protected=protected)
        _state._LB_SUPABASE_KEY = key  # single-source mutation (operations.py re-exports the initial value)
        return "API key saved."
    except Exception as e:
        return f"Failed to save: {e}"


def load_lb_settings() -> str:
    """Load the saved Supabase API key from disk.

    Returns:
        str: The API key, or empty string if not configured.
    """
    # Single source of truth is state._LB_SUPABASE_KEY (datasets.py mutates it
    # via attribute write; the from-import copy is only the initial value).
    if not _state._LB_SUPABASE_KEY:
        if LB_SETTINGS_FILE.exists():
            try:
                stored = LB_SETTINGS_FILE.read_text(encoding="utf-8").strip()
                # Legacy plaintext gets re-protected on first read, not just next save.
                _migrate_legacy_secret(LB_SETTINGS_FILE, stored)
                _state._LB_SUPABASE_KEY = _read_secret(stored)
            except Exception:
                logger.warning(f"Failed to read leaderboard settings {LB_SETTINGS_FILE}", exc_info=True)
    return _state._LB_SUPABASE_KEY


async def sync_to_online_leaderboard(_trigger=0, api_key: str | None = None) -> str:
    """Sync local leaderboard entries to the online Supabase leaderboard.

    Args:
        _trigger: Unused (for Gradio event wiring).
        api_key: Optional override for the Supabase API key.

    Returns:
        str: Status message ("Synced N entries." or error).
    """
    try:
        key = api_key or load_lb_settings()
        if not key:
            return "No API key configured."
        with get_db() as db:
            runs = db.query(Run).options(joinedload(Run.results)).filter(Run.status.in_(["COMPLETED", "FAILED"])).order_by(Run.id.desc()).all()
            if not runs:
                return "No completed runs to sync."
            records = []
            for r in runs:
                results = r.results
                stats = _compute_result_stats(results)
                n = stats["total"]
                ok = stats["correct"]
                accuracy = stats["accuracy"]
                avg_tps = stats["avg_tps"]
                avg_ttft = stats["avg_ttft"]
                records.append({
                    "id": secrets.token_hex(8),
                    "benchmark_name": r.benchmark_name,
                    "model_name": r.model_name,
                    "accuracy": accuracy,
                    "samples": n,
                    "passed": ok,
                    "avg_tps": avg_tps,
                    "avg_ttft": avg_ttft,
                    "total_tokens": stats["total_tk"],
                    "timestamp": r.created_at.isoformat() if r.created_at else "",
                })
        headers = {
            "Content-Type": "application/json",
            "apikey": key,
            "Authorization": f"Bearer {key}",
        }
        async with httpx.AsyncClient(timeout=30) as hclient:
            res = await hclient.post(
                _LB_API_URL,
                json=records,
                headers=headers,
            )
        if res.status_code in (200, 201):
            return f"Synced {len(records)} entries."
        else:
            return f"Sync failed ({res.status_code}): {res.text[:200]}"
    except Exception as e:
        return f"Sync error: {e}"
