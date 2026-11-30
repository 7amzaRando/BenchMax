"""Run-completion webhooks — push instead of poll.

An agent driving BenchMax unattended registers an HTTP(S) URL once; every
run that reaches a terminal state (COMPLETED / FAILED / HALTED) fires one
background POST and never blocks or breaks the run if delivery fails.

Storage is records/.webhooks.json (DPAPI-wrapped where available, best-effort
0600 + Windows ACL otherwise — never expose the raw value in list views or logs).
Delivery is a daemon thread with a 10s timeout; all errors are logged,
never raised.
"""
import getpass
import ipaddress
import json
import logging
import os
import socket
import subprocess
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit

import httpx

from backend.config import ROOT

logger = logging.getLogger(__name__)

WEBHOOK_FILE = ROOT / "records" / ".webhooks.json"
_DELIVERY_TIMEOUT = 10.0

_lock = threading.Lock()


def _is_public_hostname(host: str) -> bool:
    """True when host is safe to target; False for resolvable internal targets.

    Resolves ALL A/AAAA records (the old gethostbyname checked only the first
    IPv4 answer) and rejects the URL if ANY address is loopback / private /
    link-local / reserved / multicast / unspecified (e.g. 127.0.0.1, 10.x,
    192.168.x, 169.254.169.254). A host that does not resolve at all is
    allowed: there is no address to block, httpx fails the connection on its
    own, and _deliver re-checks at delivery time. (Deliberately
    stricter-but-divergent sibling of gaia.py's fail-closed guard, which also
    rejects unresolvable hosts.)
    """
    host = (host or "").strip().strip("[]")
    if not host:
        return False
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except Exception:
        # No resolution, no reachable internal address — allow; the delivery
        # itself will fail safely (and is re-checked at delivery).
        return True
    addrs = []
    for info in infos:
        try:
            addrs.append(ipaddress.ip_address(info[4][0]))
        except (ValueError, IndexError):
            return False
    if not addrs:
        return False
    return not any(a.is_private or a.is_loopback or a.is_link_local
                   or a.is_reserved or a.is_multicast or a.is_unspecified
                   for a in addrs)


def _load() -> list:
    try:
        if WEBHOOK_FILE.exists():
            data = json.loads(WEBHOOK_FILE.read_text(encoding="utf-8"))
            hooks = data if isinstance(data, list) else []
            return _unprotect_urls(hooks)
    except Exception:
        logger.warning(f"Failed to read webhook file {WEBHOOK_FILE}", exc_info=True)
    return []


_SECRET_QUERY_PARTS = ("token", "key", "secret", "password", "passwd", "auth",
                       "sig", "signature", "code", "pass")


def mask_webhook_url(url: str) -> str:
    """Return a display-safe copy. The STORED value stays raw so delivery works.

    Strips userinfo and masks secret-looking query values plus long opaque
    path segments (Slack-style webhook tokens live in the path). The API layer
    applies this helper at the response boundary for /api/webhooks.
    """
    try:
        parts = urlsplit(url)
        netloc = parts.netloc.rsplit("@", 1)[-1] if "@" in parts.netloc else parts.netloc
        pairs = [
            (k, "****" if v and any(s in k.lower() for s in _SECRET_QUERY_PARTS) else v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
        ]
        path = "/".join(
            "****" if len(seg) >= 16 and all(c.isalnum() or c in "-_" for c in seg) else seg
            for seg in parts.path.split("/")
        )
        return urlunsplit((parts.scheme, netloc, path, urlencode(pairs), parts.fragment))
    except Exception:
        return "****"


def _harden_secret_file(path, *, protected: bool = True) -> None:
    """Best-effort file-permission restriction for the webhook store.

    chmod(0600) is ineffective on NTFS; also try an icacls grant to the current
    user only (guarded subprocess, no shell, no secret values in args/logs).
    With `protected=False` (DPAPI unavailable) emit a clear WARNING rather than
    claiming the plaintext URLs are protected.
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
            subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r", f'"{user}":(R,W)'],
                capture_output=True, timeout=10, check=False,
            )
        except Exception:
            logger.warning(
                "Could not restrict Windows ACL on %s; secure the records/ "
                "directory manually", path,
            )
    if not protected:
        logger.warning(
            "Webhook store %s contains PLAINTEXT URLs (possibly with embedded "
            "secrets) — DPAPI unavailable and chmod is ineffective on NTFS; "
            "best-effort ACL only", path,
        )


def _protect_urls(hooks: list) -> tuple[list, bool]:
    """Return a copy with each url DPAPI-wrapped where possible."""
    from backend.ops.datasets import _protect_secret
    out, protected_all = [], True
    for h in hooks:
        item = dict(h)
        stored, protected = _protect_secret(item.get("url", ""))
        item["url"] = stored
        protected_all = protected_all and protected
        out.append(item)
    return out, protected_all


def _unprotect_urls(hooks: list) -> list:
    """Return a copy with each url unwrapped (legacy plaintext stays readable)."""
    from backend.ops.datasets import _read_secret
    return [{**h, "url": _read_secret(h.get("url", ""))} for h in hooks]


def _save(hooks: list) -> None:
    os.makedirs(WEBHOOK_FILE.parent, exist_ok=True)
    stored, protected = _protect_urls(hooks)
    WEBHOOK_FILE.write_text(json.dumps(stored, indent=2), encoding="utf-8")
    _harden_secret_file(WEBHOOK_FILE, protected=protected)


def register_webhook(url: str) -> dict:
    """Register a completion webhook. Returns {id, url}."""
    url = (url or "").strip()
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(
            f"Bad webhook URL {mask_webhook_url(url)!r} — must be an http(s) URL "
            "(e.g. https://my-agent.example.com/benchmax-hook)."
        )
    if parts.username or parts.password:
        raise ValueError("Webhook URLs must not embed credentials in userinfo")
    if not _is_public_hostname(parts.hostname or ""):
        raise ValueError(
            f"Bad webhook URL {mask_webhook_url(url)!r} — host does not resolve to a public "
            "address (loopback, private, link-local, reserved, multicast and "
            "unspecified targets are blocked)."
        )
    with _lock:
        hooks = _load()
        for h in hooks:
            if h.get("url") == url:
                return {"id": h["id"], "url": mask_webhook_url(url), "duplicate": True}
        hook = {"id": uuid.uuid4().hex[:12], "url": url,
                "created_at": int(time.time())}
        hooks.append(hook)
        _save(hooks)
    # Never echo a secret-bearing URL back to the caller; the raw value is
    # still stored on disk and used verbatim by _deliver.
    return {"id": hook["id"], "url": mask_webhook_url(url)}


def list_webhooks() -> list:
    """Registered webhooks with MASKED URLs — safe for the LAN-gated response.

    The raw URL stays in the file and is used by fire_run_webhook; only this
    read path hides userinfo/secret query/path portions.
    """
    with _lock:
        return [
            {**h, "url": mask_webhook_url(h.get("url", ""))}
            for h in _load()
        ]


def delete_webhook(hook_id: str) -> bool:
    """Remove a webhook. Returns True when something was deleted."""
    with _lock:
        hooks = _load()
        kept = [h for h in hooks if h.get("id") != hook_id]
        if len(kept) == len(hooks):
            return False
        _save(kept)
        return True


def _pinned_transport_for(url: str) -> tuple[object | None, bool]:
    """Resolve+validate every address and build an IP-pinned transport.

    Returns (transport_or_None, safe). `safe=False` means the host resolved to
    a non-public address at delivery time — delivery must be refused. A host
    that genuinely does not resolve stays safe (the POST fails on its own),
    preserving the historic allow-unresolvable behavior.
    """
    try:
        from backend.ops.datasets import _PinnedHTTPTransport, _resolve_validated_target
        ip, host = _resolve_validated_target(url, allow_loopback=False)
        return _PinnedHTTPTransport(ip, host), True
    except ValueError as e:
        if "Cannot resolve host" in str(e):
            return None, True
        return None, False


def _deliver(url: str, payload: dict) -> None:
    # Re-validate at delivery time: the DNS answer may have changed since
    # registration (or registration predates this guard).
    host = urlparse(url).hostname or ""
    if not _is_public_hostname(host):
        logger.warning(f"Webhook delivery to {host!r} blocked: not a public address")
        return
    transport, safe = _pinned_transport_for(url)
    if not safe:
        logger.warning(f"Webhook delivery to {host!r} blocked: address changed "
                       "to a non-public target since registration")
        return
    kwargs = {"timeout": _DELIVERY_TIMEOUT}
    if transport is not None:
        kwargs["transport"] = transport
    try:
        with httpx.Client(**kwargs) as c:
            r = c.post(url, json=payload)
            logger.info(f"Webhook {urlparse(url).netloc} <- run {payload.get('run_id')} "
                        f"{payload.get('status')} (HTTP {r.status_code})")
    except Exception as e:
        logger.warning(f"Webhook delivery to {urlparse(url).netloc} failed: {e}")


def fire_run_webhook(run_id: int, status: str, model_name: str = "",
                     benchmark_name: str = "", samples_done: int = 0,
                     total_samples: int = 0) -> None:
    """Fire-and-forget completion notice. Never raises, never blocks."""
    try:
        with _lock:
            urls = [h.get("url", "") for h in _load()]
        urls = [u for u in urls if u]
        if not urls:
            return
        payload = {"event": "run.completed", "run_id": run_id, "status": status,
                   "model_name": model_name, "benchmark_name": benchmark_name,
                   "samples_done": samples_done, "total_samples": total_samples}
        for url in urls:
            threading.Thread(target=_deliver, args=(url, payload), daemon=True).start()
    except Exception:
        logger.warning("fire_run_webhook failed", exc_info=True)


def _reset_for_tests(path: Path | None = None) -> None:
    """Test helper: point the store at a tmp file (None restores default)."""
    global WEBHOOK_FILE
    WEBHOOK_FILE = path or (ROOT / "records" / ".webhooks.json")
