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
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from backend.config import ROOT  # frozen-aware (LOCALAPPDATA\BenchMax on .exe builds)

logger = logging.getLogger(__name__)

PASSWORD_FILE = ROOT / "records" / ".lan_password"
LAN_FLAG_FILE = ROOT / "records" / ".lan_enabled"

_ITERATIONS = 210_000
_TOKEN_TTL_SEC = 30 * 24 * 3600  # 30 days
_MAX_PASSWORD_LEN = 256

# token -> expires_at (in-memory only; server restart logs everyone out)
_active_tokens: dict[str, float] = {}
# Mutated from FastAPI threadpool threads (issue/verify/revoke/login), so every
# access goes through this lock: concurrent prune+lookup used to raise.
_active_tokens_lock = threading.Lock()

# --- Admin token (privileged local actions: POST /api/shutdown) ---
# Random per process; a LAN-bound server persists it to records/.admin_token
# (owner-only ACLs) so a remote operator can authenticate. Never logged raw.
_ADMIN_TOKEN = secrets.token_hex(16)

# --- Login brute-force limiter (in-memory, single-process only) ---
# BenchMax serves with a single uvicorn worker, so process-local counters are
# exact. A restart clears them — acceptable for a local app. Shape:
#   ip -> (consecutive_failures, lock_until_epoch)
# After 5 consecutive failures the IP is locked for 60 s; each subsequent
# failure (whether it happens during the lockout or after it expires) doubles
# the lock, capped at 15 minutes. Cleared on successful login.
_login_limiter: dict[str, tuple[int, float]] = {}
_login_limiter_lock = threading.Lock()
_LOCKOUT_BASE_SEC = 60.0
_LOCKOUT_MAX_SEC = 900.0  # 15 minutes
_LOCKOUT_THRESHOLD = 5


def _trust_proxy() -> bool:
    """Whether X-Forwarded-* headers may be trusted (BENCHMAX_TRUST_PROXY=1).

    Only enable this when BenchMax is reachable *exclusively* through a
    reverse proxy that sets/append the forwarding headers itself.
    """
    return (os.environ.get("BENCHMAX_TRUST_PROXY") or "").strip().lower() in ("1", "true", "yes")


def _forwarded_client_host(request) -> str | None:
    """Rightmost X-Forwarded-For hop = the address the nearest proxy saw.

    The proxy appends the peer it accepted the connection from, so the last
    entry is the most trustworthy one; earlier entries are client-supplied.
    """
    try:
        xff = request.headers.get("x-forwarded-for", "") or ""
    except Exception:
        return None
    hops = [hop.strip() for hop in xff.split(",") if hop.strip()]
    return hops[-1] if hops else None


def _forwarding_headers_present(request) -> bool:
    """True when the request carries proxy-injected client-address headers."""
    try:
        if (request.headers.get("x-forwarded-for") or "").strip():
            return True
        return bool((request.headers.get("x-real-ip") or "").strip())
    except Exception:
        return False


def _client_ip(request) -> str:
    """Client IP for the login limiter.

    Behind a trusted proxy (BENCHMAX_TRUST_PROXY) the effective client is the
    rightmost X-Forwarded-For hop; otherwise the direct peer address is used
    (an untrusted client can otherwise choose its own limiter key).
    """
    if _trust_proxy():
        forwarded = _forwarded_client_host(request)
        if forwarded:
            return forwarded
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client else None
    return str(host) if host else "unknown"


def login_lock_remaining(ip: str) -> float:
    """Seconds of lockout remaining for ip (0 when not locked)."""
    with _login_limiter_lock:
        entry = _login_limiter.get(ip)
    if not entry:
        return 0.0
    remaining = entry[1] - time.time()
    return max(0.0, remaining)


def record_login_failure(ip: str) -> None:
    """Register one failed attempt for ip and extend its lock if over the threshold."""
    with _login_limiter_lock:
        # Opportunistic prune so the dict can't grow unboundedly: drop every
        # entry whose lock has expired (escalation memory is cheap to re-earn).
        if len(_login_limiter) > 1000:
            now = time.time()
            for key in [k for k, (_, lock_until) in _login_limiter.items() if lock_until < now]:
                _login_limiter.pop(key, None)
        fails, _ = _login_limiter.get(ip, (0, 0.0))
        fails += 1
        lock_until = 0.0
        if fails >= _LOCKOUT_THRESHOLD:
            over = fails - _LOCKOUT_THRESHOLD
            # Cap the exponent: 2**over overflows float conversion after
            # ~1024 failures, which used to turn every login into a 500.
            lock = min(_LOCKOUT_BASE_SEC * (2 ** min(over, 30)), _LOCKOUT_MAX_SEC)
            lock_until = time.time() + lock
        _login_limiter[ip] = (fails, lock_until)


def record_login_success(ip: str) -> None:
    with _login_limiter_lock:
        _login_limiter.pop(ip, None)


def _is_loopback(client_host: str | None) -> bool:
    if not client_host:
        return False
    host = client_host.strip().lower().strip("[]")
    return host in ("127.0.0.1", "::1", "localhost")


def _trust_testclient_host() -> bool:
    """Whether the synthetic ``testclient`` peer may be treated as loopback.

    Starlette's TestClient reports ``testclient`` instead of a real IP. That
    shortcut is ONLY valid under pytest (or with an explicit opt-in flag);
    production code must never trust an unidentifiable peer.
    """
    if os.environ.get("BENCHMAX_ALLOW_TESTCLIENT_LOOPBACK") == "1":
        return True
    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def is_loopback_request(request) -> bool:
    """True when the HTTP client connected via loopback (trusted, no login).

    Behind a reverse proxy (BENCHMAX_TRUST_PROXY) the direct peer is the proxy
    itself, so the effective client is the rightmost X-Forwarded-For hop.
    Forwarding headers from an untrusted source fail closed: a request that
    claims to be proxied when the proxy is not trusted is treated as
    non-loopback rather than trusting an address the client chose.
    """
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client else None
    if host == "testclient":
        if _trust_testclient_host():
            return True
        logger.warning("Rejecting synthetic 'testclient' peer outside pytest (fail closed)")
        return False
    if _trust_proxy():
        forwarded = _forwarded_client_host(request)
        if forwarded:
            return _is_loopback(forwarded)
        # No forwarding header: fall back to the direct peer address.
    elif _forwarding_headers_present(request):
        logger.warning(
            "Ignoring forwarding headers (BENCHMAX_TRUST_PROXY is not set); "
            "treating request as non-loopback"
        )
        return False
    if host is None:
        # No client info at all (e.g. stripped by a misconfigured proxy) —
        # fail closed instead of trusting the request.
        return False
    return _is_loopback(host)


def password_is_set() -> bool:
    return PASSWORD_FILE.exists() and PASSWORD_FILE.stat().st_size > 0


_LAN_ENABLED_TOKENS = frozenset({"1", "true", "yes", "on"})
_LAN_DISABLED_TOKENS = frozenset({"0", "false", "no", "off"})


def lan_enabled() -> bool:
    """Runtime LAN switch (persisted in records/.lan_enabled).

    Default is enabled ONLY when the flag file does not exist yet (first
    run). An unreadable or corrupt flag fails CLOSED (LAN disabled) with a
    warning — a broken security switch must never silently widen access.
    Turning LAN off refuses ALL non-loopback requests, even with a valid
    token; loopback is never affected. This gates the login gate itself —
    it does not change which interface uvicorn is bound to.
    """
    try:
        value = LAN_FLAG_FILE.read_text(encoding="utf-8").strip().lower()
    except FileNotFoundError:
        return True  # first run: no flag file yet, keep the historical default
    except Exception as exc:
        logger.warning(
            "LAN flag unreadable (%s): %s — failing closed (LAN disabled)",
            LAN_FLAG_FILE, exc,
        )
        return False
    if value in _LAN_ENABLED_TOKENS:
        return True
    if value in _LAN_DISABLED_TOKENS:
        return False
    logger.warning(
        "LAN flag has invalid content %r (%s) — failing closed (LAN disabled)",
        value, LAN_FLAG_FILE,
    )
    return False


def set_lan_enabled(enabled: bool) -> None:
    from backend.ops.secrets import write_secret_text

    write_secret_text(LAN_FLAG_FILE, "1" if enabled else "0")
    _harden_file(LAN_FLAG_FILE)
    if not enabled:
        # A security switch: cut everyone off, and make flipping back on
        # require a fresh login instead of resurrecting old sessions.
        with _active_tokens_lock:
            _active_tokens.clear()


def _harden_file(path: Path) -> None:
    """Restrict an auth file to the owner (chmod + Windows icacls).

    chmod(0o600) alone is ineffective on NTFS, so reuse the ACL hardening
    shared with the secret-storage helpers.
    """
    from backend.ops.secrets import harden_file_acl

    harden_file_acl(path)


def set_password(password: str) -> None:
    """Hash + store a new LAN password (overwrites). Raises ValueError."""
    if not password or not password.strip():
        raise ValueError("Password must not be empty.")
    if len(password) > _MAX_PASSWORD_LEN:
        raise ValueError("Password too long (max 256 characters).")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERATIONS)
    from backend.ops.secrets import write_secret_text

    write_secret_text(
        PASSWORD_FILE,
        f"pbkdf2_sha256${_ITERATIONS}${salt.hex()}${digest.hex()}",
    )
    _harden_file(PASSWORD_FILE)
    # Changing the password invalidates all existing LAN sessions.
    with _active_tokens_lock:
        _active_tokens.clear()


def verify_password(password: str) -> bool:
    """Constant-time check of a candidate password against the stored hash."""
    try:
        raw = PASSWORD_FILE.read_text(encoding="utf-8").strip()
        algo, iters, salt_hex, hash_hex = raw.split("$")
        if algo != "pbkdf2_sha256":
            return False
        iterations = int(iters)
        # A corrupted/tampered file must not turn every login into a CPU bomb.
        if not 100_000 <= iterations <= 1_000_000:
            logger.warning("LAN password file has an out-of-range iteration count; refusing.")
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), iterations
        )
        return hmac.compare_digest(digest.hex(), hash_hex)
    except Exception:
        logger.warning("LAN password verification failed (missing/corrupt file).")
        return False


def issue_token() -> tuple[str, float]:
    """Create a Bearer token valid for _TOKEN_TTL_SEC. Returns (token, expires_at)."""
    token = secrets.token_hex(32)
    expires_at = time.time() + _TOKEN_TTL_SEC
    with _active_tokens_lock:
        _active_tokens[token] = expires_at
    return token, expires_at


def verify_token(token: str | None) -> bool:
    """Check a Bearer token; prunes expired tokens opportunistically."""
    if not token:
        return False
    now = time.time()
    with _active_tokens_lock:
        # Opportunistic prune so the dict can't grow unboundedly.
        expired = [t for t, exp in _active_tokens.items() if exp < now]
        for t in expired:
            _active_tokens.pop(t, None)
        exp = _active_tokens.get(token)
    return exp is not None and exp >= now


def revoke_token(token: str | None) -> bool:
    """Drop one issued Bearer token (logout). True when it existed."""
    if not token:
        return False
    with _active_tokens_lock:
        return _active_tokens.pop(token, None) is not None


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


# --- Admin shutdown authorization -------------------------------------------

def admin_token() -> str:
    """The current process's admin token (for the shutdown endpoint).

    Callers must never log it raw; main.py writes it to an ACL-restricted
    file only when the server is LAN-bound.
    """
    return _ADMIN_TOKEN


def admin_token_matches(token: str) -> bool:
    """Constant-time check of a candidate admin token (empty never matches)."""
    token = token or ""
    if not token:
        return False
    return hmac.compare_digest(token.encode(), _ADMIN_TOKEN.encode())


def authorize_shutdown(request, token: str) -> tuple[bool, int, str]:
    """Decide whether a shutdown request may proceed.

    Returns ``(allowed, http_status, detail)``. A non-empty token must match
    the per-process admin token (from LAN or loopback). An empty token is
    accepted from loopback clients only, and never from a cross-site /
    cross-origin browser page: browsers attach ``Sec-Fetch-Site`` on fetch()
    and ``Origin`` on POSTs, which is the CSRF defense-in-depth check here.
    """
    token = token or ""
    if token:
        if admin_token_matches(token):
            return True, 200, ""
        return False, 401, "Unauthorized"
    if not is_loopback_request(request):
        return False, 401, "Admin token required from LAN clients."
    fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
    if fetch_site and fetch_site not in ("same-origin", "none"):
        return False, 403, "Cross-site shutdown requests are not allowed."
    origin = request.headers.get("origin", "").strip().lower()
    if origin:
        host = urlparse(origin).hostname or ""
        if host not in ("localhost", "127.0.0.1", "::1"):
            return False, 403, "Cross-origin shutdown requests are not allowed."
    return True, 200, ""
