"""Run webhooks — push instead of poll.

An agent driving BenchMax unattended registers an HTTP(S) URL once; by default
it receives one background POST for each terminal run (COMPLETED / FAILED /
HALTED). Hooks may instead (or also) subscribe to ``run.progress`` and the
lifecycle stage events (started / paused / resumed / halted / cancelled /
queued). Delivery never blocks or breaks the run if it fails.

Storage is records/.webhooks.json (DPAPI-wrapped where available, best-effort
0600 + Windows ACL otherwise — never expose the raw value in list views or logs).
Delivery is a daemon thread with a 10s timeout; all errors are logged,
never raised. A hook with no ``events`` key keeps the legacy completion-only
behavior.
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
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit

import httpx

from backend.config import ROOT

logger = logging.getLogger(__name__)

WEBHOOK_FILE = ROOT / "records" / ".webhooks.json"
_DELIVERY_TIMEOUT = 10.0

# All event names a hook may subscribe to. Completion is the legacy default.
WEBHOOK_EVENTS = frozenset({
    "run.completed", "run.progress", "run.started", "run.paused",
    "run.resumed", "run.halted", "run.cancelled", "run.queued",
})
_DEFAULT_EVENTS = ["run.completed"]
_STAGE_EVENTS = frozenset({
    "started", "paused", "resumed", "halted", "cancelled", "queued",
})

# Progress throttling: dedupe repeated identical keys and rate-limit the
# per-sample RUNNING stream. Bounded so a long-lived server cannot grow it
# without limit; insertion order gives cheap oldest-first eviction.
_PROGRESS_INTERVAL_S = 10.0
_PROGRESS_CACHE_MAX = 256
_progress_seen: dict[tuple, float] = {}       # (run_id, status, samples_done) -> ts
_progress_running_at: dict[int, float] = {}   # run_id -> last RUNNING delivery ts
_progress_lock = threading.Lock()

_lock = threading.Lock()


def _normalize_events(value, *, strict: bool = False) -> list[str]:
    """Normalize a user-supplied event collection to a de-duped allowlist.

    ``strict=True`` rejects unknown names (used for registration/PATCH).
    Otherwise unknown names are dropped; an empty result falls back to the
    legacy completion-only subscription.
    """
    if value is None:
        return list(_DEFAULT_EVENTS)
    if isinstance(value, str):
        candidates = [p.strip() for p in value.split(",")]
    elif isinstance(value, (list, tuple, set, frozenset)):
        candidates = [str(v).strip() for v in value]
    else:
        candidates = [str(value).strip()]
    out: list[str] = []
    for name in candidates:
        if not name:
            continue
        if name not in WEBHOOK_EVENTS:
            if strict:
                raise ValueError(
                    f"Unknown webhook event {name!r}; allowed: "
                    + ", ".join(sorted(WEBHOOK_EVENTS))
                )
            continue
        if name not in out:
            out.append(name)
    return out or list(_DEFAULT_EVENTS)


def get_hook_events(hook: dict) -> list[str]:
    """Return a hook's normalized event list (missing/empty -> completion only)."""
    try:
        return _normalize_events(hook.get("events") if isinstance(hook, dict) else None)
    except Exception:
        return list(_DEFAULT_EVENTS)


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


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
            _migrate_legacy_urls(hooks)
            return _unprotect_urls(hooks)
    except Exception:
        logger.warning(f"Failed to read webhook file {WEBHOOK_FILE}", exc_info=True)
    return []


def _migrate_legacy_urls(hooks: list) -> None:
    """Re-wrap legacy plaintext URLs in place on first read (best effort).

    Older builds stored URLs unwrapped; only wrapping them on the next save
    leaves plaintext (possibly with embedded secrets) on disk indefinitely.
    Uses the raw DPAPI helper so an unavailable DPAPI is a silent no-op rather
    than a warning on every read.
    """
    try:
        from backend.ops.datasets import _DPAPI_PREFIX, _dpapi_protect
        out, changed = [], False
        for h in hooks:
            item = dict(h)
            url = item.get("url", "")
            if url and not url.startswith(_DPAPI_PREFIX):
                wrapped = _dpapi_protect(url)
                if wrapped is not None:
                    item["url"] = wrapped
                    changed = True
            out.append(item)
        if changed:
            WEBHOOK_FILE.write_text(json.dumps(out, indent=2), encoding="utf-8")
            _harden_secret_file(WEBHOOK_FILE, protected=True)
    except Exception:
        logger.warning("Could not migrate legacy plaintext webhook URLs", exc_info=True)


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
            proc = subprocess.run(
                # No embedded quotes: icacls wants `DOMAIN\user:(R,W)` as one
                # argument; a quoted principal is rejected.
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


def register_webhook(url: str, events: list[str] | None = None) -> dict:
    """Register a webhook. Returns a masked ``{id, url, events}`` dict.

    ``events`` may be a list or a comma-separated string; missing/empty keeps
    the legacy behavior (completion events only). Unknown names raise
    ``ValueError``.
    """
    url = (url or "").strip()
    events = _normalize_events(events, strict=True)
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
                return {"id": h["id"], "url": mask_webhook_url(url),
                        "events": get_hook_events(h), "duplicate": True}
        hook = {"id": uuid.uuid4().hex[:12], "url": url,
                "created_at": int(time.time()), "events": events}
        hooks.append(hook)
        _save(hooks)
    # Never echo a secret-bearing URL back to the caller; the raw value is
    # still stored on disk and used verbatim by _deliver.
    return {"id": hook["id"], "url": mask_webhook_url(url), "events": events}


def list_webhooks() -> list:
    """Registered webhooks with MASKED URLs — safe for the LAN-gated response.

    The raw URL stays in the file and is used by the delivery helpers; only
    this read path hides userinfo/secret query/path portions. Every hook also
    carries its normalized ``events`` list (legacy hooks: ``run.completed``).
    """
    with _lock:
        return [
            {**h, "url": mask_webhook_url(h.get("url", "")),
             "events": get_hook_events(h)}
            for h in _load()
        ]


def set_webhook_events(hook_id: str, events: list[str]) -> bool:
    """Replace a hook's subscriptions. False when the id is unknown.

    Invalid event names raise ``ValueError`` (same allowlist as registration).
    """
    events = _normalize_events(events, strict=True)
    with _lock:
        hooks = _load()
        found = False
        for h in hooks:
            if h.get("id") == hook_id:
                h["events"] = events
                found = True
                break
        if not found:
            return False
        _save(hooks)
    return True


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
    that does not resolve returns (None, True): `_deliver` refuses it too,
    because an unpinned httpx client would re-resolve on its own.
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
    if transport is None:
        # No validated IP to pin means httpx would resolve on its own, opening
        # a rebinding window. Refuse instead of falling back to plain DNS.
        logger.warning(f"Webhook delivery to {host!r} blocked: host did not resolve")
        return
    try:
        with httpx.Client(timeout=_DELIVERY_TIMEOUT, transport=transport) as c:
            r = c.post(url, json=payload)
            logger.info(f"Webhook {urlparse(url).netloc} <- run {payload.get('run_id')} "
                        f"{payload.get('status')} (HTTP {r.status_code})")
    except Exception as e:
        logger.warning(f"Webhook delivery to {urlparse(url).netloc} failed: {e}")


def _dispatch(event: str, payload: dict) -> None:
    """POST one payload to every hook subscribed to ``event``.

    Delivery runs in daemon threads; a broken store or failed delivery is
    logged but never propagates to the caller.
    """
    try:
        with _lock:
            hooks = _load()
        urls = [h.get("url", "") for h in hooks if event in get_hook_events(h)]
        for url in urls:
            if url:
                threading.Thread(target=_deliver, args=(url, payload), daemon=True).start()
    except Exception:
        logger.warning("Webhook dispatch for %s failed", event, exc_info=True)


def _allow_progress(run_id: int, status: str, samples_done: int) -> bool:
    """Apply the progress throttle. Caller must not deliver when False."""
    now = time.monotonic()
    key = (run_id, status, samples_done)
    repeated_running = str(status).upper() == "RUNNING"
    with _progress_lock:
        # Duplicate (run, status, sample) keys never produce two events.
        if key in _progress_seen:
            return False
        # Only a stream of RUNNING samples is rate-limited; stage transitions
        # (paused/resumed/halted/completed/...) always get through.
        if repeated_running:
            last = _progress_running_at.get(run_id)
            if last is not None and (now - last) < _PROGRESS_INTERVAL_S:
                return False
        if len(_progress_seen) >= _PROGRESS_CACHE_MAX:
            _progress_seen.pop(next(iter(_progress_seen)), None)
        _progress_seen[key] = now
        if repeated_running:
            if len(_progress_running_at) >= _PROGRESS_CACHE_MAX:
                _progress_running_at.pop(next(iter(_progress_running_at)), None)
            _progress_running_at[run_id] = now
        return True


def reset_progress_throttle(run_id: int | None = None) -> None:
    """Forget progress-throttle state for one run, or all runs when None."""
    with _progress_lock:
        if run_id is None:
            _progress_seen.clear()
            _progress_running_at.clear()
            return
        for key in [k for k in _progress_seen if k[0] == run_id]:
            _progress_seen.pop(key, None)
        _progress_running_at.pop(run_id, None)


def fire_run_progress(run_id: int, status: str, model_name: str = "",
                      benchmark_name: str = "", samples_done: int = 0,
                      total_samples: int = 0, batch_id: str = "",
                      detail: dict | None = None) -> None:
    """Fire-and-forget progress notice for agents following a live run.

    Throttled to one delivery per (run, status, samples_done) and at most one
    RUNNING sample per 10 seconds. Never raises, never blocks.
    """
    try:
        if not _allow_progress(run_id, status, samples_done):
            return
        try:
            done = int(samples_done or 0)
            total = int(total_samples or 0)
        except (TypeError, ValueError):
            done, total = 0, 0
        payload = {
            "event": "run.progress",
            "ts": _iso_now(),
            "run_id": run_id,
            "status": status,
            "model_name": model_name,
            "benchmark_name": benchmark_name,
            "samples_done": done,
            "total_samples": total,
            "pct": round(done / total * 100, 2) if total > 0 else 0.0,
        }
        if batch_id:
            payload["batch_id"] = batch_id
        if detail is not None:
            payload["detail"] = detail
        _dispatch("run.progress", payload)
    except Exception:
        logger.warning("fire_run_progress failed", exc_info=True)


def fire_run_stage(run_id: int, stage: str, model_name: str = "",
                   benchmark_name: str = "", **fields) -> None:
    """Fire a lifecycle stage event (run.started, run.paused, ...).

    Legacy hooks do not receive stage events. Unknown stages are ignored;
    the function never raises.
    """
    if stage not in _STAGE_EVENTS:
        logger.warning("Ignoring unknown webhook stage %r for run %s", stage, run_id)
        return
    try:
        event = f"run.{stage}"
        payload = {"event": event, "ts": _iso_now(), "run_id": run_id,
                   "status": stage, "model_name": model_name,
                   "benchmark_name": benchmark_name}
        if fields:
            payload["detail"] = fields
        _dispatch(event, payload)
    except Exception:
        logger.warning("fire_run_stage failed for %s", stage, exc_info=True)


def fire_run_webhook(run_id: int, status: str, model_name: str = "",
                     benchmark_name: str = "", samples_done: int = 0,
                     total_samples: int = 0) -> None:
    """Fire-and-forget completion notice. Never raises, never blocks."""
    try:
        payload = {"event": "run.completed", "run_id": run_id, "status": status,
                   "model_name": model_name, "benchmark_name": benchmark_name,
                   "samples_done": samples_done, "total_samples": total_samples}
        _dispatch("run.completed", payload)
    except Exception:
        logger.warning("fire_run_webhook failed", exc_info=True)


def _reset_for_tests(path: Path | None = None) -> None:
    """Test helper: point the store at a tmp file (None restores default)."""
    global WEBHOOK_FILE
    WEBHOOK_FILE = path or (ROOT / "records" / ".webhooks.json")
    reset_progress_throttle()
