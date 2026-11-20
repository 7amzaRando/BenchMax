"""LAN password protection for BenchMax.

Single-user local app: requests from localhost (127.0.0.1 / ::1) are always
trusted and never see a login. Requests arriving over LAN (any non-loopback
client IP) must present a Bearer token obtained via POST /api/auth/login.

Password handling:
- Owner sets it locally: ``py cli.py set-password`` (talks to localhost).
- Stored as PBKDF2-HMAC-SHA256 (stdlib only) in records/.lan_password.
- Reset: stop server, delete records/.lan_password, start, set a new one.
  See docs/CONFIGURATION.md "LAN access & password".

LAN switch:
- ``records/.lan_enabled`` (single char) toggles network access at runtime —
  Off refuses ALL non-loopback requests (even with a valid token); loopback
  is never affected. Default: enabled. Managed via Settings -> Access or
  ``POST /api/lan`` (loopback only).
"""

import hashlib
import hmac
import logging
import os
import secrets
import time
from pathlib import Path

from backend.config import ROOT  # frozen-aware (LOCALAPPDATA\BenchMax on .exe builds)

logger = logging.getLogger(__name__)

PASSWORD_FILE = ROOT / "records" / ".lan_password"
LAN_FLAG_FILE = ROOT / "records" / ".lan_enabled"

_ITERATIONS = 210_000
_TOKEN_TTL_SEC = 30 * 24 * 3600  # 30 days
_MAX_PASSWORD_LEN = 256

# token -> expires_at (in-memory only; server restart logs everyone out)
_active_tokens: dict[str, float] = {}

# --- Login brute-force limiter (in-memory, single-process only) ---
# BenchMax serves with a single uvicorn worker, so process-local counters are
# exact. A restart clears them — acceptable for a local app. Shape:
#   ip -> (consecutive_failures, lock_until_epoch)
# After 5 consecutive failures the IP is locked for 60 s; each subsequent
# failure (whether it happens during the lockout or after it expires) doubles
# the lock, capped at 15 minutes. Cleared on successful login.
_login_limiter: dict[str, tuple[int, float]] = {}
_LOCKOUT_BASE_SEC = 60.0
_LOCKOUT_MAX_SEC = 900.0  # 15 minutes
_LOCKOUT_THRESHOLD = 5


def _client_ip(request) -> str:
    """Client IP for the limiter. Prefers the peer address; falls back to
    X-Forwarded-For only when the peer is absent — BenchMax's documented LAN
    trust model has no scrubbing proxy, so a direct peer is always truthful."""
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client else None
    if host:
        return str(host)
    xff = ""
    try:
        xff = request.headers.get("x-forwarded-for", "") or ""
    except Exception:
        pass
    return xff.split(",")[0].strip() if xff else "unknown"


def login_lock_remaining(ip: str) -> float:
    """Seconds of lockout remaining for ip (0 when not locked)."""
    entry = _login_limiter.get(ip)
    if not entry:
        return 0.0
    remaining = entry[1] - time.time()
    return max(0.0, remaining)


def record_login_failure(ip: str) -> None:
    """Register one failed attempt for ip and extend its lock if over the threshold."""
    # Opportunistic prune so the dict can't grow unboundedly.
    if len(_login_limiter) > 1000:
        now = time.time()
        for key in [k for k, (_, lock_until) in _login_limiter.items()
                    if lock_until < now and _login_limiter[k][0] < _LOCKOUT_THRESHOLD]:
            del _login_limiter[key]
    fails, _ = _login_limiter.get(ip, (0, 0.0))
    fails += 1
    lock_until = 0.0
    if fails >= _LOCKOUT_THRESHOLD:
        over = fails - _LOCKOUT_THRESHOLD
        lock = min(_LOCKOUT_BASE_SEC * (2 ** over), _LOCKOUT_MAX_SEC)
        lock_until = time.time() + lock
    _login_limiter[ip] = (fails, lock_until)


def record_login_success(ip: str) -> None:
    _login_limiter.pop(ip, None)


def _is_loopback(client_host: str | None) -> bool:
    if not client_host:
        return False
    host = client_host.strip().lower().strip("[]")
    return host in ("127.0.0.1", "::1", "localhost")


def is_loopback_request(request) -> bool:
    """True when the HTTP client connected via loopback (trusted, no login)."""
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client else None
    # Starlette TestClient reports "testclient" — treat as loopback so the
    # test suite exercises the localhost (open) path.
    if host == "testclient":
        return True
    if host is None:
        # No client info at all (e.g. stripped by a misconfigured proxy) —
        # fail closed instead of trusting the request.
        return False
    return _is_loopback(host)


def password_is_set() -> bool:
    return PASSWORD_FILE.exists() and PASSWORD_FILE.stat().st_size > 0


def lan_enabled() -> bool:
    """Runtime LAN switch (persisted in records/.lan_enabled).

    Default is enabled — matching the historical behavior where a LAN
    client with a valid Bearer token is allowed. Turning it off refuses
    ALL non-loopback requests, even with a valid token; loopback is never
    affected. This gates the login gate itself — it does not change which
    interface uvicorn is bound to (that stays a startup decision).
    """
    try:
        return LAN_FLAG_FILE.read_text(encoding="utf-8").strip().lower() not in ("0", "false", "off", "no")
    except FileNotFoundError:
        return True
    except Exception:
        logger.warning("LAN flag unreadable (%s) — defaulting to enabled", LAN_FLAG_FILE)
        return True


def set_lan_enabled(enabled: bool) -> None:
    LAN_FLAG_FILE.parent.mkdir(parents=True, exist_ok=True)
    LAN_FLAG_FILE.write_text("1" if enabled else "0", encoding="utf-8")
    _harden_file(LAN_FLAG_FILE)
    if not enabled:
        # A security switch: cut everyone off, and make flipping back on
        # require a fresh login instead of resurrecting old sessions.
        _active_tokens.clear()


def _harden_file(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass  # Windows ACLs: best effort, file stays user-readable only


def set_password(password: str) -> None:
    """Hash + store a new LAN password (overwrites). Raises ValueError."""
    if not password or not password.strip():
        raise ValueError("Password must not be empty.")
    if len(password) > _MAX_PASSWORD_LEN:
        raise ValueError("Password too long (max 256 characters).")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERATIONS)
    PASSWORD_FILE.parent.mkdir(parents=True, exist_ok=True)
    PASSWORD_FILE.write_text(
        f"pbkdf2_sha256${_ITERATIONS}${salt.hex()}${digest.hex()}",
        encoding="utf-8",
    )
    _harden_file(PASSWORD_FILE)
    # Changing the password invalidates all existing LAN sessions.
    _active_tokens.clear()


def verify_password(password: str) -> bool:
    """Constant-time check of a candidate password against the stored hash."""
    try:
        raw = PASSWORD_FILE.read_text(encoding="utf-8").strip()
        algo, iters, salt_hex, hash_hex = raw.split("$")
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters)
        )
        return hmac.compare_digest(digest.hex(), hash_hex)
    except Exception:
        logger.warning("LAN password verification failed (missing/corrupt file).")
        return False


def issue_token() -> tuple[str, float]:
    """Create a Bearer token valid for _TOKEN_TTL_SEC. Returns (token, expires_at)."""
    token = secrets.token_hex(32)
    expires_at = time.time() + _TOKEN_TTL_SEC
    _active_tokens[token] = expires_at
    return token, expires_at


def verify_token(token: str | None) -> bool:
    """Check a Bearer token; prunes expired tokens opportunistically."""
    if not token:
        return False
    now = time.time()
    # Opportunistic prune so the dict can't grow unboundedly.
    expired = [t for t, exp in _active_tokens.items() if exp < now]
    for t in expired:
        del _active_tokens[t]
    exp = _active_tokens.get(token)
    return exp is not None and exp >= now


def bearer_from_header(request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    return None


def lan_request_allowed(request) -> bool:
    """Gate for non-loopback traffic: valid Bearer token required.

    A disabled LAN switch refuses every non-loopback request — even a
    valid token — so the owner can lock network access without restarting
    the server or deleting the password.
    """
    if is_loopback_request(request):
        return True
    if not lan_enabled():
        return False
    return verify_token(bearer_from_header(request))
