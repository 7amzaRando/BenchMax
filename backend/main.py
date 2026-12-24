import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from backend.logging_setup import configure_logging
configure_logging()
logger = logging.getLogger(__name__)

from backend.database import init_db, get_db  # noqa: E402
from backend.api import SafeJSONResponse  # noqa: E402
from backend.ops.recovery import _sweep_stale_runs  # noqa: E402
from backend.version import __version__ as _APP_VERSION  # noqa: E402
from backend.config import ROOT  # noqa: E402  (frozen-aware; never re-derive here)

ENABLE_DIAG = False


def _host_hostname(host: str) -> str:
    """Extract the bare hostname from a Host header value.

    Handles "name[:port]", bracketed "[v6][:port]" and bare IPv6 literals
    ("::1"). Returns "" for blank input (HTTP/1.0 empty Host, which is allowed).
    """
    host = host.strip()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        return host[1:end].lower() if end != -1 else host[1:].lower()
    if host.count(":") > 1:
        # Bare IPv6 literal with no brackets — the whole value is the address.
        return host.lower()
    return host.split(":", 1)[0].lower()


def _build_allowed_hosts() -> set:
    """Loopback names plus the hostname of BENCHMAX_HOST (the --host bind
    address), read once at import. BENCHMAX_HOST is usually 127.0.0.1 or
    0.0.0.0; when it names a specific interface address/name, requests
    addressed to that name are also allowed.

    IP-literal Host headers are always accepted (see the middleware): the
    DNS-rebinding attack this allowlist defends against requires a *name*
    the attacker controls, and an IP literal cannot be rebound. That keeps
    LAN access working in the documented ``BENCHMAX_HOST=0.0.0.0`` setup,
    where visitors address the server by its LAN IP.
    """
    allowed = {"localhost", "127.0.0.1", "::1"}
    raw = (os.environ.get("BENCHMAX_HOST") or "").strip()
    if raw:
        try:
            from urllib.parse import urlparse
            parsed = urlparse(raw if "://" in raw else f"//{raw}")
            name = (parsed.hostname or "").lower()
        except Exception:
            name = ""
        if not name:
            name = _host_hostname(raw)
        if name:
            allowed.add(name)
    return allowed


def _is_ip_literal(hostname: str) -> bool:
    """True when the Host header names an IP address (v4 or v6), not a name."""
    try:
        import ipaddress
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        return False


_ALLOWED_HOSTS = _build_allowed_hosts()

def _resolve_frontend_dist() -> Path:
    """Resolve the static asset root.

    Only three sources are allowed: an explicit BENCHMAX_FRONTEND_DIR override,
    the PyInstaller bundle, or the project checkout. There is deliberately NO
    implicit "directory containing the executable" fallback — that could serve
    arbitrary files from wherever an exe was launched.
    """
    override = (os.environ.get("BENCHMAX_FRONTEND_DIR") or "").strip()
    if override:
        path = Path(override).expanduser()
        logger.info("BENCHMAX_FRONTEND_DIR override: %s", path)
        return path
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass and (Path(meipass) / "frontend" / "dist").exists():
        return Path(meipass) / "frontend" / "dist"
    return ROOT / "frontend" / "dist"


FRONTEND_DIST = _resolve_frontend_dist()
if not getattr(sys, "frozen", False):
    logger.warning(
        "Frontend root resolved to %s (set BENCHMAX_FRONTEND_DIR to override)",
        FRONTEND_DIST,
    )

app = FastAPI(
    title="BenchMax Core Engine",
    description="Backend coordinator for local LLM performance and correctness evaluations",
    version=_APP_VERSION,
    default_response_class=SafeJSONResponse,
)

def _cors_allow_origins() -> list:
    """Browser origins allowed to call the API.

    The server port is configurable (BENCHMAX_PORT, used by run.bat and the
    packaged entrypoint), so the allowed origins derive from it instead of
    hardcoding :8000.
    """
    raw = (os.environ.get("BENCHMAX_PORT") or "8000").strip()
    try:
        port = int(raw)
    except ValueError:
        port = 8000
    return [f"http://localhost:{port}", f"http://127.0.0.1:{port}"]


app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_allow_origins(),
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
    allow_credentials=False,
)

from starlette.middleware.base import BaseHTTPMiddleware  # noqa: E402
from starlette.responses import JSONResponse as _JSONResponse  # noqa: E402


class _SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Defense-in-depth headers on every response (localhost app, no cookies
    to steal — still worth having if ever bound to LAN)."""

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        # No inline <script> is shipped (Vite emits external modules); inline
        # styles stay allowed because React/recharts set style attributes.
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'self'",
        )
        return response


class _LanAuthMiddleware(BaseHTTPMiddleware):
    """Un-skippable LAN gate: loopback clients pass freely; any client
    arriving over the network must present a valid Bearer token issued
    via POST /api/auth/login. Health + auth endpoints stay open so the
    login screen can detect state and authenticate."""

    _OPEN_PREFIXES = ("/api/health", "/api/auth/")
    # Docs expose the full API surface (including admin-ish endpoints), so
    # they are behind the same gate as /api/* and /mcp.
    _GATED_PREFIXES = ("/api/", "/mcp", "/docs", "/redoc", "/openapi.json")

    @staticmethod
    def _normalized_api_path(path: str) -> str:
        """Map the /api/v1 mirror onto /api/* so prefix checks apply to both."""
        if path == "/api/v1" or path.startswith("/api/v1/"):
            return "/api" + path[len("/api/v1"):]
        return path

    async def dispatch(self, request, call_next):
        from backend import auth as lan_auth
        # Host-header allowlist (DNS-rebinding defense): loopback names, the
        # hostname of BENCHMAX_HOST, and any IP-literal Host (a literal cannot
        # be DNS-rebound, and LAN visitors address the server by IP). An empty
        # Host (HTTP/1.0) is allowed.
        host_header = request.headers.get("host")
        if host_header is not None and host_header.strip():
            hostname = _host_hostname(host_header)
            if hostname not in _ALLOWED_HOSTS and not _is_ip_literal(hostname):
                return _JSONResponse(
                    {"detail": f"Host '{hostname}' is not allowed. "
                               "This server only answers to localhost, 127.0.0.1, ::1, "
                               "IP addresses or the BENCHMAX_HOST name."},
                    status_code=403,
                )
        # CSRF defense for loopback peers: any website can make a browser send
        # a mutating request to 127.0.0.1 (CORS only hides the response), so
        # reject cross-site / cross-origin mutations before they reach a route.
        # Same-origin frontend fetches pass; CLI/tools send neither header.
        if request.method not in ("GET", "HEAD", "OPTIONS") and lan_auth.is_loopback_request(request):
            fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
            if fetch_site == "cross-site":
                return _JSONResponse(
                    {"detail": "Cross-site requests are not allowed."},
                    status_code=403,
                )
            origin = request.headers.get("origin", "").strip()
            if origin:
                from urllib.parse import urlparse
                origin_host = (urlparse(origin).hostname or "").lower()
                # localhost origins cover the dev server on another port;
                # origin == Host keeps same-origin access via a LAN IP working.
                if origin_host not in ("localhost", "127.0.0.1", "::1") \
                        and origin_host != _host_hostname(host_header or ""):
                    return _JSONResponse(
                        {"detail": "Cross-origin requests are not allowed."},
                        status_code=403,
                    )
        path = request.url.path
        if self._normalized_api_path(path).startswith(self._OPEN_PREFIXES):
            return await call_next(request)
        # The SPA shell (HTML/JS/CSS) must load so the login screen can
        # render — it carries no data. All data flows through the gated
        # prefixes below (/api/*, /mcp, /docs, /redoc, /openapi.json).
        if not path.startswith(self._GATED_PREFIXES):
            return await call_next(request)
        if not lan_auth.lan_request_allowed(request):
            detail = (
                "LAN login required."
                if lan_auth.lan_enabled()
                else "LAN access is turned off on this server."
            )
            return _JSONResponse({"detail": detail}, status_code=401)
        return await call_next(request)


# Starlette inserts middleware at index 0, so the LAST added runs outermost.
# Security headers must wrap the auth gate too, otherwise its 401/403 replies
# leave the browser without defense-in-depth headers.
app.add_middleware(_LanAuthMiddleware)
app.add_middleware(_SecurityHeadersMiddleware)

# BenchMax is a single-process app: batch/queue/halt/progress state lives in
# process-local memory (backend/ops/state.py) with a bounded run-slot
# semaphore (MAX_CONCURRENT_RUNS). Multiple workers would split that state,
# so refuse to start rather than silently misbehaving.
def _requested_worker_count() -> int | None:
    """Best-effort detection of an explicit multi-worker invocation."""
    for name in ("BENCHMAX_WORKERS", "WEB_CONCURRENCY"):
        raw = (os.environ.get(name) or "").strip()
        if raw:
            try:
                return int(raw)
            except ValueError:
                logger.warning("%s=%r is not an integer; ignoring", name, raw)
    args = list(sys.argv)
    for i, arg in enumerate(args):
        if arg == "--workers" and i + 1 < len(args):
            try:
                return int(args[i + 1])
            except ValueError:
                return None
        if arg.startswith("--workers="):
            try:
                return int(arg.split("=", 1)[1])
            except ValueError:
                return None
    return None


_requested_workers = _requested_worker_count()
if _requested_workers is not None and _requested_workers > 1:
    raise SystemExit(
        "BenchMax requires exactly one uvicorn worker (run/batch/queue/halt "
        f"state is process-local); got {_requested_workers} from "
        "BENCHMAX_WORKERS / WEB_CONCURRENCY / --workers. "
        "Start with: uvicorn backend.main:app --host 127.0.0.1 --port 8000"
    )

def _write_admin_token_file(token: str):
    """Persist the per-process admin shutdown token with owner-only ACLs.

    The token must never appear in logs (logs get attached to bug reports), so
    a LAN-bound server writes it to records/.admin_token and logs only the
    location plus a masked form. Returns the path, or None on failure.
    """
    try:
        from backend.config import ROOT as _data_root
        from backend.ops.secrets import harden_file_acl

        path = _data_root / "records" / ".admin_token"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(token, encoding="utf-8")
        harden_file_acl(path)
        return path
    except Exception as e:
        logger.warning("Could not write the admin shutdown token file: %s", e)
        return None


@asynccontextmanager
async def _app_lifespan(_app):
    """Startup/shutdown lifecycle. DB setup happens on server startup, NOT at
    import time, so importing the app (tests, tooling) never mutates the DB."""
    logger.info("Initializing BenchMax SQLite database...")
    try:
        init_db()
        # Restore an interrupted multi-model queue BEFORE the stale-run sweep:
        # its interrupted runs must stay resumable (PAUSED), not FAILED.
        interrupted_queue = False
        try:
            from backend.ops.modelqueue import restore_interrupted_model_queues
            interrupted_queue = restore_interrupted_model_queues()
        except Exception as e:
            logger.warning(f"Model queue restore failed (non-fatal): {e}")
        with get_db() as db:
            n_stale, n_retry, n_pending = _sweep_stale_runs(db)
            db.commit()
            if n_stale:
                logger.info(f"Marked {n_stale} stale run(s) as FAILED")
            if n_retry:
                logger.info(f"Marked {n_retry} stale retry run(s) as PAUSED")
            if n_pending:
                logger.info(f"Marked {n_pending} stale pending run(s) as PAUSED")
        # Restore the persistent queue BEFORE draining: queued runs survived a
        # restart in run_queue, so rehydrate the in-memory mirror and let the
        # normal FIFO drain start them as soon as the server is idle.
        try:
            from backend.ops import queue_store
            restored = queue_store.restore_from_db()
            if restored:
                logger.info("Restored %d queued run(s) from the database.", restored)
            from backend.ops.lifecycle import _drain_resume_queue
            _drain_resume_queue()
        except Exception as e:
            logger.warning(f"Queue restore failed (non-fatal): {e}")
        # Resume an interrupted model queue from its checkpoint. The worker
        # waits for idle, so this never overlaps the run-queue drain above.
        if interrupted_queue:
            try:
                from backend.ops.modelqueue import resume_model_queue
                _qid, qmsg = resume_model_queue()
                if _qid:
                    logger.warning("Resumed interrupted model queue: %s", qmsg)
            except Exception as e:
                logger.warning(f"Model queue resume failed (non-fatal): {e}")
        # Cron-style scheduled runs are an in-process daemon: one worker only.
        try:
            from backend.ops.scheduler import start_scheduler
            start_scheduler()
        except Exception as e:
            logger.warning(f"Scheduler start failed (non-fatal): {e}")
        # Historical HumanEval runs get their HumanEval+ score replayed from
        # stored completions (no model calls). Background + idempotent; skips
        # itself when Docker cannot grade (BENCHMAX_PAIR_BACKFILL=false opts out).
        try:
            from backend.ops.pair_backfill import start_pair_backfill
            start_pair_backfill()
        except Exception as e:
            logger.warning(f"HumanEval+ backfill start failed (non-fatal): {e}")
        try:
            from backend.ops.exports import prune_old_exports
            prune_old_exports()
        except Exception as e:
            logger.warning(f"Export prune failed (non-fatal): {e}")
        # Dataset-install housekeeping (BM-AUD-020b/c): clear staging dirs
        # left by an interrupted install, and smoke-check the in-process
        # fetcher registry — every fetcher must import in this build;
        # fetchers whose optional deps are absent (e.g. `datasets` in the
        # frozen .exe) are reported, not fatal.
        try:
            from backend.ops.dataset_install import sweep_stale_staging
            swept = sweep_stale_staging()
            if swept:
                logger.info("Removed %d stale dataset-install staging dir(s).", swept)
        except Exception as e:
            logger.warning(f"Staging sweep failed (non-fatal): {e}")
        try:
            from backend.datasets_fetch import check_fetchers, ensure_loaded
            ensure_loaded()
            unavailable = [name for name, info in check_fetchers().items()
                           if not info["available"]]
            if unavailable:
                logger.info(
                    "Dataset fetchers unavailable in this build (missing "
                    "optional deps): %s", ", ".join(unavailable))
        except Exception as e:
            logger.warning(f"Fetcher smoke check failed (non-fatal): {e}")
        # The token is random per process and otherwise never shown. Only hand
        # it out when the server is actually reachable from the network: on
        # loopback the shutdown endpoint is open to the local user anyway, and
        # a token in the log is a liability (logs get attached to bug reports).
        # Write it to an ACL-restricted file instead and log only its location
        # plus a masked form.
        _bind = (os.environ.get("BENCHMAX_HOST") or "").strip().lower()
        if _bind not in ("", "127.0.0.1", "localhost", "::1"):
            from backend import auth as lan_auth
            _token = lan_auth.admin_token()
            token_path = _write_admin_token_file(_token)
            if token_path is not None:
                logger.warning(
                    "Admin shutdown token (this process only): %s… — written to %s",
                    _token[:4], token_path,
                )
            else:
                logger.warning(
                    "LAN-bound server, but the admin shutdown token could not be "
                    "persisted; LAN shutdown will be unavailable this run."
                )
        logger.info("Database initialized successfully. Admin shutdown token file is written when LAN-bound.")
    except Exception as e:
        logger.error(f"Critical error initializing database: {e}")
        raise
    try:
        yield
    finally:
        try:
            from backend.ops.scheduler import stop_scheduler
            stop_scheduler()
        except Exception as e:
            logger.warning(f"Scheduler stop failed (non-fatal): {e}")


# MCP mounting below wraps this lifespan; installing it here keeps the
# composition order (DB init -> MCP session manager) correct.
app.router.lifespan_context = _app_lifespan

@app.get("/api/health")
def health_check():
    return {"status": "healthy", "app": "BenchMax", "database": "connected", "version": _APP_VERSION}

from pydantic import BaseModel  # noqa: E402


class _ShutdownBody(BaseModel):
    token: str = ""


@app.post("/api/shutdown")
async def shutdown(request: Request, body: _ShutdownBody | None = None):
    """Shut down the server. The token travels in the JSON body (never the
    URL, so it stays out of logs). An empty token is accepted from loopback
    clients only (never from the network, and never from a cross-origin
    browser page); any non-empty token must be the admin token."""
    from backend import auth as lan_auth
    from backend.ops.shutdown import schedule_shutdown

    token = (body.token if body is not None else "") or ""
    allowed, status_code, detail = lan_auth.authorize_shutdown(request, token)
    if not allowed:
        raise HTTPException(status_code=status_code, detail=detail)
    schedule_shutdown()
    return {"status": "shutting_down"}

# Register all REST API routes from api.py
from backend.api import api_v1_router, router as api_router  # noqa: E402
app.include_router(api_router, prefix="/api")
# MCP endpoint (Streamable HTTP): remote clients connect to /mcp with any
# MCP-capable app. Stdio mode is mcp_server.py run directly.
try:
    # streamable_http_app() already carries the /mcp path on its routes,
    # so append them directly (mounting would double-prefix to /mcp/mcp).
    # The session manager needs a running task group: provide it via the
    # app lifespan (same pattern as mcp.run() uses internally).
    from mcp_server import mcp as _benchmax_mcp  # noqa: E402

    for _route in _benchmax_mcp.streamable_http_app().routes:
        app.router.routes.append(_route)

    _prev_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def _lifespan_with_mcp(_app):
        if _prev_lifespan is not None:
            async with _prev_lifespan(_app):
                async with _benchmax_mcp.session_manager.run():
                    yield
        else:
            async with _benchmax_mcp.session_manager.run():
                yield

    app.router.lifespan_context = _lifespan_with_mcp
    logger.info("MCP endpoint mounted at /mcp")
except Exception as e:
    logger.warning(f"MCP endpoint not mounted: {e}")
# API versioning: /api/* is the live stable surface (new endpoints appear here).
# /api/v1/* is a frozen snapshot of the route list taken at import time in
# api.py, so pinned v1 clients keep exactly what they had; breaking changes go
# under /api/v2. Excluded from the OpenAPI schema to avoid duplicate operation
# IDs in /docs.
app.include_router(api_v1_router, prefix="/api/v1", include_in_schema=False)

# Diagnostic endpoints
if ENABLE_DIAG:
    @app.get("/api/diag/telemetry")
    def diag_telemetry():
        from backend.operations import telemetry_history, MAX_HISTORY_LEN, _EMA_ALPHA
        return {
            "len": len(telemetry_history),
            "max": MAX_HISTORY_LEN,
            "ema_alpha": _EMA_ALPHA,
            "samples": telemetry_history[-50:] if telemetry_history else [],
        }

# Serve frontend static files
if FRONTEND_DIST.exists():
    logger.info(f"Serving frontend from {FRONTEND_DIST}")

    @app.get("/", include_in_schema=False)
    async def serve_index():
        index_path = FRONTEND_DIST / "index.html"
        if index_path.exists():
            # HTML must always revalidate — it references hashed assets, and a
            # stale copy points at deleted chunks (was: 'This tab crashed').
            return FileResponse(str(index_path), headers={"Cache-Control": "no-cache"})
        return {"error": "Frontend not built"}

    @app.get("/assets/{file_path:path}", include_in_schema=False)
    async def serve_assets(file_path: str):
        candidate = (FRONTEND_DIST / "assets" / file_path).resolve()
        dist_root = FRONTEND_DIST.resolve()
        if candidate.is_relative_to(dist_root) and candidate.exists() and candidate.is_file():
            # Vite fingerprints asset filenames — safe to cache forever.
            return FileResponse(str(candidate), headers={"Cache-Control": "public, max-age=31536000, immutable"})
        return {"error": "Asset not found"}

    # SPA fallback: only for non-API paths
    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str):
        if full_path.startswith("api/") or full_path.startswith("static/"):
            from fastapi.responses import JSONResponse
            return JSONResponse({"error": "Not found"}, status_code=404)
        # Resolve + containment check: prevents ..\ traversal from escaping
        # the frontend dist dir into records/benchmax.db, .hf_token, etc.
        candidate = (FRONTEND_DIST / full_path).resolve()
        dist_root = FRONTEND_DIST.resolve()
        if candidate.is_relative_to(dist_root) and candidate.exists() and candidate.is_file():
            return FileResponse(str(candidate), headers={"Cache-Control": "no-cache"})
        index_path = FRONTEND_DIST / "index.html"
        if index_path.exists():
            return FileResponse(str(index_path), headers={"Cache-Control": "no-cache"})
        return {"error": "Frontend not built"}
else:
    logger.warning(f"Frontend dist not found at {FRONTEND_DIST}. Run: cd frontend && npm run build")
