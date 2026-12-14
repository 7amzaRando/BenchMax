import logging
import os
import sys
import secrets as _secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from backend.logging_setup import configure_logging
configure_logging()
logger = logging.getLogger(__name__)

from backend.database import init_db, get_db  # noqa: E402
from backend.api import SafeJSONResponse  # noqa: E402
from backend.version import __version__ as _APP_VERSION  # noqa: E402

ENABLE_DIAG = False
ROOT = Path(__file__).parent.parent
_admin_token = _secrets.token_hex(16)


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

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:8000", "http://127.0.0.1:8000"],
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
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
        path = request.url.path
        if path.startswith(self._OPEN_PREFIXES):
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

def _is_retry_pass_run(run) -> bool:
    """True when the run was interrupted mid-retry-in-place pass."""
    import json as _json
    try:
        params = _json.loads(run.parameters or "{}")
    except Exception:
        return False
    return bool(params.get("retry_in_place")) and bool(params.get("retry_task_ids"))


def _sweep_stale_runs(db) -> tuple[int, int, int]:
    """Startup sweep for rows orphaned by a hard stop (crash / power loss /
    `os._exit`). Returns (stale_running_marked, stale_retry_marked,
    stale_pending_marked). Retry-in-place passes are resumable merges, so they
    become PAUSED (visible + resumable) instead of FAILED."""
    from backend.database import Run
    stale = db.query(Run).filter(Run.status == "RUNNING").all()
    retry = pending = 0
    for r in stale:
        if _is_retry_pass_run(r):
            logger.warning(
                "Marking stale retry-in-place run #%s (%s) as PAUSED (interrupted mid-retry pass, server restart)",
                r.id, r.benchmark_name,
            )
            r.status = "PAUSED"
            r.termination_reason = "interrupted_mid_retry"
            marker = "interrupted mid-retry pass — resume to continue"
            existing = (r.notes or "").strip()
            r.notes = f"{existing} | {marker}" if existing else marker
            retry += 1
        else:
            logger.warning(f"Marking stale running run #{r.id} ({r.benchmark_name}) as FAILED (server restart)")
            r.status = "FAILED"
            r.termination_reason = "server_restart"
            r.error_class = "ServerRestart"
            r.ended_at = datetime.now(timezone.utc)
    # Queued-at-restart PENDING runs (never started) would otherwise be
    # invisible zombies: History hides PENDING, so flip them to PAUSED —
    # EXCEPT rows that have a persistent queue entry. Those are restored by
    # queue_store.restore_from_db() below and must stay PENDING to auto-start.
    queued_ids = _persisted_queue_run_ids(db)
    pending_runs = db.query(Run).filter(Run.status == "PENDING").all()
    for r in pending_runs:
        if r.id in queued_ids:
            logger.info(
                "Keeping run #%s PENDING — it has a persistent queue entry.", r.id
            )
            continue
        logger.warning(f"Marking stale pending run #{r.id} ({r.benchmark_name}) as PAUSED (server restart)")
        r.status = "PAUSED"
        r.termination_reason = "queued_at_restart"
        pending += 1
    # A crash between the terminal-status commit and the retry-marker restore
    # leaves a finished run carrying retry_in_place/retry_task_ids and the
    # reduced total_samples. Repair it now, otherwise a later retry snapshots
    # the reduced values as its "original". (Mid-pass PAUSED runs are kept.)
    from backend.benchmarks.base import _restore_retry_pass
    repaired = 0
    for r in db.query(Run).filter(
            Run.status.in_(["COMPLETED", "FAILED", "HALTED"])).all():
        if not _is_retry_pass_run(r):
            continue
        _restore_retry_pass(
            r, index_mode="complete" if r.status == "COMPLETED" else "leave")
        repaired += 1
    if repaired:
        logger.warning("Repaired %d half-finalized retry-pass run(s).", repaired)
    return len(stale) - retry, retry, pending


def _persisted_queue_run_ids(db) -> set[int]:
    """Run ids with a durable queue row. Uses raw SQL so startup works even
    before the queue module is imported; an empty set is fail-safe (legacy DB).
    """
    from sqlalchemy import text as _sa_text_q
    try:
        rows = db.execute(_sa_text_q("SELECT run_id FROM run_queue")).fetchall()
        return {int(r[0]) for r in rows}
    except Exception:
        return set()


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
        # The token is random per process and otherwise never shown. Only log it
        # when the server is actually reachable from the network: on loopback
        # the shutdown endpoint is open to the local user anyway, and a token
        # in the log is a liability (logs get attached to bug reports).
        _bind = (os.environ.get("BENCHMAX_HOST") or "").strip().lower()
        if _bind not in ("", "127.0.0.1", "localhost", "::1"):
            logger.warning("Admin shutdown token (this process only): %s", _admin_token)
        logger.info("Database initialized successfully. Admin shutdown token logged at startup when LAN-bound.")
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

import threading  # noqa: E402
from pydantic import BaseModel  # noqa: E402


class _ShutdownBody(BaseModel):
    token: str = ""


@app.post("/api/shutdown")
async def shutdown(request: Request, body: _ShutdownBody | None = None):
    """Shut down the server. The token travels in the JSON body (never the
    URL, so it stays out of logs). An empty token is accepted from loopback
    clients only (never from the network, and never from a cross-origin
    browser page); any non-empty token must be the admin token."""
    from fastapi.responses import JSONResponse
    from urllib.parse import urlparse
    from backend import auth as lan_auth

    token = body.token if body is not None else ""
    token = token or ""

    if token:
        import hmac as _hmac
        if not _hmac.compare_digest(token.encode(), _admin_token.encode()):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
    else:
        # Empty token: loopback only.
        if not lan_auth.is_loopback_request(request):
            return JSONResponse({"error": "Admin token required from LAN clients."}, status_code=401)
        # Defense in depth against cross-origin browser pages killing the app:
        # browsers always attach Sec-Fetch-Site on fetch(), and POSTs carry an
        # Origin header. Reject anything not same-origin / not from localhost.
        fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
        if fetch_site and fetch_site not in ("same-origin", "none"):
            return JSONResponse({"error": "Cross-site shutdown requests are not allowed."}, status_code=403)
        origin = request.headers.get("origin", "").strip().lower()
        if origin:
            host = urlparse(origin).hostname or ""
            if host not in ("localhost", "127.0.0.1", "::1"):
                return JSONResponse({"error": "Cross-origin shutdown requests are not allowed."}, status_code=403)
    def _die():
        import sys
        import time
        time.sleep(0.6)
        # Flush the WAL and close pooled connections before the hard exit:
        # os._exit skips SQLAlchemy dispose and SQLite's checkpoint, leaving a
        # growing -wal file behind. Best effort only.
        try:
            from sqlalchemy import text as _text
            from backend.database import engine
            with engine.connect() as conn:
                conn.execute(_text("PRAGMA wal_checkpoint(TRUNCATE)"))
                conn.commit()
            engine.dispose()
        except Exception:
            pass
        # Only kill the reloader parent when --reload is active; otherwise
        # ppid is the cmd.exe running run.bat and killing it triggers the
        # "Terminate batch job (Y/N)?" prompt.
        if os.environ.get("BENCHMAX_RELOAD") == "1":
            try:
                import signal
                import subprocess
                ppid = os.getppid()
                if sys.platform == "win32":
                    subprocess.run(["taskkill", "/PID", str(ppid), "/T", "/F"], capture_output=True, timeout=2)
                else:
                    os.kill(ppid, signal.SIGTERM)
            except Exception:
                pass
        os._exit(0)
    threading.Thread(target=_die, daemon=True).start()
    return {"status": "shutting_down"}

# Register all REST API routes from api.py
from backend.api import router as api_router  # noqa: E402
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
# API versioning: /api/* is frozen (back-compat). /api/v1/* serves the same
# router so new clients can pin a versioned base path; new breaking
# endpoints go under /api/v2. Excluded from OpenAPI schema to avoid
# duplicate operation IDs in /docs.
app.include_router(api_router, prefix="/api/v1", include_in_schema=False)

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
