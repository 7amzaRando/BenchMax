#!/usr/bin/env python3
"""BenchMax CLI — command-line interface for LLM benchmarking.

Wraps the BenchMax REST API. Requires the BenchMax server to be running
(run.bat or ``uvicorn backend.main:app --reload --port 8000``).

Usage:
    py cli.py connect --url http://127.0.0.1:1234
    py cli.py run --model qwen3.5-0.8b --benchmark HumanEval --quick-test --wait
    py cli.py results --run-id 1
"""
import argparse
import base64
import ctypes
import getpass
import json
import sys
import time
import os
import subprocess
from pathlib import Path

CLI_CONFIG = Path(__file__).parent / ".cli_config.json"
try:
    from backend.version import __version__ as VERSION
except ImportError:
    VERSION = "unknown"

try:
    import httpx
except ImportError:
    _venv_python = Path(__file__).parent / ".venv" / "Scripts" / "python.exe"
    if _venv_python.exists():
        os.execv(str(_venv_python), [str(_venv_python)] + sys.argv)
    sys.exit("httpx not installed. Run: .venv\\Scripts\\pip install httpx")

DEFAULT_BASE = os.environ.get("BENCHMAX_URL", "http://127.0.0.1:8000")
_json_mode = False
_verbose_mode = False


# ── DPAPI at-rest protection for the saved api_key ───────────────────────────
# Kept self-contained so the CLI needs no backend imports. On Windows the
# ciphertext is tied to the current user/machine; elsewhere (or on failure) we
# fall back to plaintext with a clear WARNING. The prefix distinguishes wrapped
# values from legacy plaintext so both formats remain readable.
_DPAPI_PREFIX = "BMDPAPI1:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_ulong),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


def _crypt32():
    if os.name != "nt":
        return None
    try:
        return ctypes.WinDLL("crypt32", use_last_error=True)
    except Exception:
        return None


def _local_free(ptr):
    """LocalFree is exported by kernel32, not crypt32."""
    try:
        ctypes.WinDLL("kernel32", use_last_error=True).LocalFree(ptr)
    except Exception:
        pass


def _protect_secret(value):
    """Return (stored_value, protected). Never logs the value itself."""
    if not value:
        return value, False
    dll = _crypt32()
    if dll is not None:
        try:
            data = value.encode("utf-8")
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
            return _DPAPI_PREFIX + base64.b64encode(raw).decode("ascii"), True
        except Exception as e:
            print(f"Warning: DPAPI protection unavailable ({type(e).__name__}); "
                  "falling back to plaintext for the saved API key.", file=sys.stderr)
    print("Warning: API key will be stored in PLAINTEXT (DPAPI unavailable); "
          "secure the config file manually.", file=sys.stderr)
    return value, False


def _read_secret(stored):
    """Read a wrapped or legacy-plaintext secret."""
    if not stored or not stored.startswith(_DPAPI_PREFIX):
        return stored or ""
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
        print(f"Warning: could not decrypt saved API key ({type(e).__name__}).",
              file=sys.stderr)
        return ""


# ── color helpers ────────────────────────────────────────────────────────────

_SUPPORTS_COLOR = hasattr(sys.stdout, "isatty") and sys.stdout.isatty()

def _color(text, code):
    if not _SUPPORTS_COLOR or _json_mode:
        return str(text)
    return f"\033[{code}m{text}\033[0m"

def _green(t): return _color(t, "32")
def _red(t): return _color(t, "31")
def _yellow(t): return _color(t, "33")
def _dim(t): return _color(t, "2")
def _bold(t): return _color(t, "1")


# ── config ───────────────────────────────────────────────────────────────────

def _load_config() -> dict:
    if CLI_CONFIG.exists():
        try:
            cfg = json.loads(CLI_CONFIG.read_text())
            if isinstance(cfg, dict) and "api_key" in cfg:
                cfg["api_key"] = _read_secret(cfg["api_key"])  # legacy plaintext still works
            return cfg
        except Exception:
            pass
    return {}


def _harden_secret_file(path, *, protected: bool = True) -> None:
    """Best-effort restriction for the CLI config file.

    chmod(0600) is largely ineffective on NTFS; try icacls for the current
    user only (guarded subprocess, no shell, no secret values in args/logs).
    When DPAPI protected the key, no plaintext WARNING is needed; otherwise
    say so plainly rather than pretending the key is protected.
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
            # icacls parses `DOMAIN\user:(R,W)` itself; embedding quotes turns
            # the principal into a literal quoted name icacls rejects.
            proc = subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(R,W)"],
                capture_output=True, timeout=10, check=False,
            )
            if proc.returncode != 0:
                print(f"Warning: could not restrict Windows ACL on {path} "
                      f"(icacls exit {proc.returncode}); secure it manually.",
                      file=sys.stderr)
        except Exception:
            print(f"Warning: could not restrict Windows ACL on {path}; "
                  "secure it manually.", file=sys.stderr)
    if not protected:
        print(f"Warning: {path} stores the API key in PLAINTEXT.", file=sys.stderr)


def _save_config(data: dict) -> bool:
    """Persist CLI settings. Returns True only when the write really succeeded."""
    try:
        stored = dict(data)
        protected = True
        if stored.get("api_key"):
            stored["api_key"], protected = _protect_secret(stored["api_key"])
        CLI_CONFIG.write_text(json.dumps(stored, indent=2))
        _harden_secret_file(CLI_CONFIG, protected=protected)
        return True
    except Exception as e:
        print(f"Warning: could not save CLI config {CLI_CONFIG}: {e}",
              file=sys.stderr)
        return False


def _get_saved_url() -> str:
    return _load_config().get("api_url", "")


def _get_saved_api_key() -> str:
    return _load_config().get("api_key", "")


# ── HTTP helpers ─────────────────────────────────────────────────────────────

def _client(base: str) -> httpx.Client:
    # A LAN-bound server gates every /api call behind a Bearer token; the CLI
    # had no way to send one (the MCP server already honors BENCHMAX_TOKEN).
    token = (os.environ.get("BENCHMAX_TOKEN") or "").strip()
    headers = {"Authorization": f"Bearer {token}"} if token else None
    return httpx.Client(base_url=base, timeout=60.0, headers=headers)


_SENSITIVE_KEYS = ("api_key", "api-key", "token", "hf_token", "password")

def _redacted(body):
    if not isinstance(body, dict):
        return body
    return {k: ("****" if k.lower() in _SENSITIVE_KEYS else v) for k, v in body.items()}


def _error_detail(e, limit: int = 200) -> str:
    """Extract a short, bounded error detail from an httpx.HTTPStatusError."""
    try:
        detail = e.response.json().get("detail", "")
    except Exception:
        detail = e.response.text
    return str(detail)[:limit]


def _post(c, path, body=None):
    if _verbose_mode:
        print(_dim(f"POST {path} {json.dumps(_redacted(body or {}), default=str)[:200]}"), file=sys.stderr)
    r = c.post(path, json=body or {})
    if _verbose_mode:
        print(_dim(f"  -> {r.status_code} ({len(r.content)} bytes)"), file=sys.stderr)
    r.raise_for_status()
    return r.json()


def _get(c, path, params=None):
    if _verbose_mode:
        print(_dim(f"GET {path} {params or ''}"), file=sys.stderr)
    r = c.get(path, params=params)
    if _verbose_mode:
        print(_dim(f"  -> {r.status_code} ({len(r.content)} bytes)"), file=sys.stderr)
    r.raise_for_status()
    return r.json()


def _delete(c, path):
    if _verbose_mode:
        print(_dim(f"DELETE {path}"), file=sys.stderr)
    r = c.delete(path)
    if _verbose_mode:
        print(_dim(f"  -> {r.status_code}"), file=sys.stderr)
    r.raise_for_status()
    return r.json()


def _patch(c, path, body=None):
    if _verbose_mode:
        print(_dim(f"PATCH {path} {json.dumps(_redacted(body or {}), default=str)[:200]}"), file=sys.stderr)
    r = c.patch(path, json=body or {})
    if _verbose_mode:
        print(_dim(f"  -> {r.status_code} ({len(r.content)} bytes)"), file=sys.stderr)
    r.raise_for_status()
    return r.json()


# ── output ───────────────────────────────────────────────────────────────────

def _out(data):
    if _json_mode:
        print(json.dumps(data, indent=2, default=str))
    else:
        _print(data)


def _print(data, indent=0):
    p = "  " * indent
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, (dict, list)):
                print(f"{p}{k}:")
                if isinstance(v, dict):
                    for sk, sv in v.items():
                        print(f"{p}  {sk}: {sv}")
                elif isinstance(v, list):
                    for i, item in enumerate(v):
                        if isinstance(item, dict):
                            parts = ", ".join(f"{ik}={iv}" for ik, iv in list(item.items())[:5])
                            print(f"{p}  [{i}] {parts}")
                        else:
                            print(f"{p}  [{i}] {item}")
            elif isinstance(v, float):
                print(f"{p}{k}: {v:.2f}")
            else:
                print(f"{p}{k}: {v}")
    elif isinstance(data, list):
        for i, item in enumerate(data):
            if isinstance(item, dict):
                parts = ", ".join(f"{k}={v}" for k, v in list(item.items())[:6])
                print(f"{p}[{i}] {parts}")
            else:
                print(f"{p}{item}")
    else:
        print(f"{p}{data}")


def _trunc(s, maxlen=30):
    s = str(s)
    return s if len(s) <= maxlen else s[:maxlen-2] + ".."


def _confirm(prompt, yes=False):
    if yes:
        return True
    if _json_mode:
        # --json selects the output format; it is not consent. Refuse instead
        # of destroying data silently or blocking automation on stdin.
        print(f"Refusing without confirmation: {prompt} Pass --yes to proceed.",
              file=sys.stderr)
        return False
    resp = input(f"{prompt} [y/N] ").strip().lower()
    return resp in ("y", "yes")


def _format_eta(seconds):
    if seconds < 60:
        return f"~{int(seconds)}s"
    elif seconds < 3600:
        m, s = divmod(int(seconds), 60)
        return f"~{m}m{s:02d}s"
    else:
        h, rem = divmod(int(seconds), 3600)
        m, s = divmod(rem, 60)
        return f"~{h}h{m:02d}m"


# ── server ───────────────────────────────────────────────────────────────────

def _is_server_up(base):
    try:
        with httpx.Client(base_url=base, timeout=2.0) as c:
            return c.get("/api/health").status_code == 200
    except Exception:
        return False


def _ensure_server(base):
    if _is_server_up(base):
        return True
    port = base.rsplit(":", 1)[-1]
    print(f"Starting server on port {port}...", end="", flush=True)
    subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app",
         "--host", "127.0.0.1", "--port", port],
        cwd=str(Path(__file__).parent),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for i in range(20):
        time.sleep(1)
        print(".", end="", flush=True)
        if _is_server_up(base):
            print(" ready.")
            return True
    print(" failed.")
    return False


# ── polling ──────────────────────────────────────────────────────────────────

def _poll_run(client, run_id, *, interval=3.0):
    terminal = {"COMPLETED", "FAILED", "HALTED"}
    start = time.time()
    while True:
        d = _get(client, f"/api/run/{run_id}/status")
        if not isinstance(d, dict):
            return {"status": "FAILED", "error": str(d)}
        st = d.get("status", "?")
        idx, tot = d.get("current_index", 0), d.get("total_samples", 0)
        acc = d.get("accuracy_display", "?%")

        # ETA calculation based on samples/second
        now = time.time()
        eta_str = ""
        if idx > 0 and tot > 0 and idx < tot:
            elapsed = now - start
            rate = idx / elapsed if elapsed > 0 else 0
            remaining = (tot - idx) / rate if rate > 0 else 0
            eta_str = f"  {_dim(_format_eta(remaining))}"

        sys.stdout.write(f"\r  [{st}] {idx}/{tot}  {acc}{eta_str}  ")
        sys.stdout.flush()
        if st in terminal:
            sys.stdout.write("\r" + " " * 80 + "\r")
            sys.stdout.flush()
            return d
        time.sleep(interval)


def _poll_batch(client, batch_id, *, interval=3.0):
    start = time.time()
    while True:
        s = _get(client, f"/api/batch/{batch_id}")
        rows = s.get("summary", [])
        if not rows:
            return s  # batch gone/empty: waiting forever helps nobody
        # HALTED is terminal too: counting only COMPLETED/FAILED looped forever
        # after a halt.
        done = sum(1 for r in rows
                   if r.get("Status") in ("COMPLETED", "FAILED", "HALTED"))
        total = len(rows)
        eta_str = ""
        if done > 0 and total > 0 and done < total:
            elapsed = time.time() - start
            rate = done / elapsed if elapsed > 0 else 0
            remaining = (total - done) / rate if rate > 0 else 0
            eta_str = f"  {_dim(_format_eta(remaining))}"
        sys.stdout.write(f"\r  Batch: {done}/{total} benchmarks{eta_str}  ")
        sys.stdout.flush()
        if done >= total and total > 0:
            sys.stdout.write("\r" + " " * 80 + "\r")
            sys.stdout.flush()
            return s
        time.sleep(interval)


def _poll_queue(client, *, interval=5.0):
    terminal = ("completed", "halted", "failed", "idle")
    while True:
        d = _get(client, "/api/model-queue/active")
        st = d.get("status", "unknown")
        idx, tot = d.get("current_model_index", 0), d.get("total_models", 0)
        bench = d.get("current_benchmark", "")
        info = f"  {bench}" if bench else ""
        sys.stdout.write(f"\r  [{st}] {idx+1}/{tot}{info}  ")
        sys.stdout.flush()
        if st.lower() in terminal:
            sys.stdout.write("\r" + " " * 80 + "\r")
            sys.stdout.flush()
            return d
        time.sleep(interval)


def _show_result(data):
    st = data.get("status", "?")
    st_color = _green(st) if st == "COMPLETED" else _red(st) if st in ("FAILED", "HALTED") else st
    print(f"\n--- Run #{data.get('run_id', '?')} ---")
    _out({
        "Model": data.get("model_name", "?"),
        "Benchmark": data.get("benchmark_name", "?"),
        "Status": st_color,
        "Progress": f"{data.get('current_index', 0)}/{data.get('total_samples', 0)}",
        "Accuracy": data.get("accuracy_display", data.get("accuracy", "?")),
        "Avg TPS": data.get("avg_tps", 0),
        "Avg TTFT": data.get("avg_ttft", 0),
        "Tokens": data.get("total_tokens", 0),
    })


# ── commands ─────────────────────────────────────────────────────────────────

def cmd_health(args):
    with _client(args.server) as c:
        d = _get(c, "/api/health")
        _out(d)


def cmd_shutdown(args):
    if not _confirm("Shutdown the server?", yes=getattr(args, "yes", False)):
        print("Aborted.")
        return
    with _client(args.server) as c:
        _out(_post(c, "/api/shutdown"))


def cmd_connect(args):
    body = {"api_url": args.url, "api_key": args.api_key or ""}
    with _client(args.server) as c:
        d = _post(c, "/api/connect", body)
        cfg = _load_config()
        cfg["api_url"] = args.url
        if args.api_key:
            cfg["api_key"] = args.api_key
        saved = _save_config(cfg)
        # Connect succeeded regardless of local persistence — report both.
        if _json_mode:
            d = dict(d)
            d["config_saved"] = saved
        elif not saved:
            print("Warning: connected, but CLI settings were not saved.",
                  file=sys.stderr)
        _out(d)


def cmd_models(args):
    params = {"api_url": args.api_url} if args.api_url else None
    with _client(args.server) as c:
        d = _get(c, "/api/models", params)
        if _json_mode:
            _out(d.get("models", []))
            return
        models = d.get("models", [])
        if not models:
            print(f"No models loaded (via {d.get('url', '?')}).")
            return
        print(f"\nLoaded models ({len(models)}):")
        for mid in models:
            print(f"  {_bold(mid)}")


def cmd_provider(args):
    with _client(args.server) as c:
        _out(_get(c, "/api/provider"))


def cmd_provider_set(args):
    with _client(args.server) as c:
        d = _post(c, "/api/provider", {"url": args.url, "api_key": args.api_key or ""})
        if _json_mode:
            _out(d)
            return
        print(f"Default provider: {_bold(d.get('url', '?'))}")
        if d.get("reachable"):
            print(f"  {_green('reachable')} ({d.get('latency_ms', '?')} ms, {d.get('models_loaded', 0)} model(s) loaded)")
        else:
            print(f"  {_yellow('saved, but not reachable right now')} — runs will fail until the backend is up.")


def cmd_provider_health(args):
    params = {"api_url": args.api_url} if args.api_url else None
    with _client(args.server) as c:
        d = _get(c, "/api/provider/health", params)
        if _json_mode:
            _out(d)
            return
        if d.get("reachable"):
            print(f"{_green('UP')} {d.get('url', '')} ({d.get('latency_ms', '?')} ms, {d.get('models_loaded', 0)} model(s))")
        else:
            print(f"{_red('DOWN')} {d.get('url', '')} — {d.get('error', 'no response')}")


def cmd_webhook_add(args):
    events = [e.strip() for e in (getattr(args, "events", "") or "").split(",") if e.strip()]
    with _client(args.server) as c:
        d = _post(c, "/api/webhooks", {"url": args.url, "events": events or None})
        print(f"Webhook {d.get('id', '?')} registered for {', '.join(events) or 'run completions'}.")


def cmd_webhooks(args):
    with _client(args.server) as c:
        d = _get(c, "/api/webhooks")
        hooks = d.get("webhooks", [])
        if _json_mode or not hooks:
            _out(d if _json_mode else "No webhooks registered.")
            return
        for h in hooks:
            print(f"  {h.get('id')}  {h.get('url')}")


def cmd_webhook_delete(args):
    with _client(args.server) as c:
        _out(_delete(c, f"/api/webhooks/{args.id}"))


def cmd_webhook_events(args):
    with _client(args.server) as c:
        _out(_get(c, "/api/webhooks/events"))


def cmd_webhook_events_set(args):
    events = [e.strip() for e in args.events.split(",") if e.strip()]
    with _client(args.server) as c:
        _out(_patch(c, f"/api/webhooks/{args.id}", {"events": events}))


# ── rescore / sample inspector ──────────────────────────────────────────────

def cmd_rescore_preview(args):
    with _client(args.server) as c:
        _out(_get(c, f"/api/run/{args.run_id}/rescore-preview"))


def cmd_rescore(args):
    body = {"dry_run": bool(args.dry_run)}
    if getattr(args, "max_samples", None):
        body["max_samples"] = args.max_samples
    if getattr(args, "include_skipped", False):
        body["include_skipped"] = True
    with _client(args.server) as c:
        _out(_post(c, f"/api/run/{args.run_id}/rescore", body))


def cmd_sample_meta(args):
    with _client(args.server) as c:
        _out(_get(c, f"/api/runs/{args.run_id}/samples/{args.sample_id}/meta"))


# ── data maintenance ────────────────────────────────────────────────────────

def cmd_maintenance_overview(args):
    with _client(args.server) as c:
        _out(_get(c, "/api/maintenance/overview"))


def cmd_maintenance(args):
    body = {
        "confirm": bool(args.confirm),
        "dry_run": not bool(args.confirm),
    }
    # Omit keep unless given: the API applies the per-action default
    # (prune_exports 50, prune_backups 1), which a hardcoded 50 overrode.
    if args.keep is not None:
        body["keep"] = args.keep
    with _client(args.server) as c:
        _out(_post(c, f"/api/maintenance/{args.action}", body))


# ── scheduled runs ──────────────────────────────────────────────────────────

def cmd_schedules(args):
    with _client(args.server) as c:
        _out(_get(c, "/api/schedules"))


def cmd_schedule_add(args):
    body = {
        "name": args.name or None, "model": args.model,
        "benchmark": args.benchmark, "cron": args.cron,
        "tz": args.tz, "enabled": True, "params": {},
    }
    with _client(args.server) as c:
        _out(_post(c, "/api/schedules", body))


def cmd_schedule_get(args):
    with _client(args.server) as c:
        _out(_get(c, f"/api/schedules/{args.id}"))


def cmd_schedule_update(args):
    body = {}
    if args.cron is not None:
        body["cron"] = args.cron
    if args.tz is not None:
        body["tz"] = args.tz
    if args.enabled is not None:
        body["enabled"] = args.enabled.lower() in ("1", "true", "yes", "on")
    if args.name is not None:
        body["name"] = args.name
    with _client(args.server) as c:
        _out(_patch(c, f"/api/schedules/{args.id}", body))


def cmd_schedule_delete(args):
    with _client(args.server) as c:
        _out(_delete(c, f"/api/schedules/{args.id}"))


def cmd_schedule_run(args):
    with _client(args.server) as c:
        _out(_post(c, f"/api/schedules/{args.id}/run-now"))


def cmd_benchmarks(args):
    with _client(args.server) as c:
        d = _get(c, "/api/benchmarks")
        _out(d)


def cmd_datasets(args):
    with _client(args.server) as c:
        d = _get(c, "/api/datasets")
        _out(d)


def _wait_install_job(client, job_id, *, interval=3.0):
    """Poll install-status until the job reaches a terminal state."""
    terminal = {"completed", "failed", "cancelled"}
    last_progress = ""
    while True:
        d = _get(client, "/api/datasets/install-status")
        jobs = (d.get("jobs") or []) if isinstance(d, dict) else []
        job = next((j for j in jobs if j.get("job_id") == job_id), None)
        if job is None:
            return {"job_id": job_id, "status": "unknown"}
        progress = job.get("progress") or ""
        if progress and progress != last_progress:
            print(progress)
            last_progress = progress
        if job.get("status") in terminal:
            return job
        time.sleep(interval)


def cmd_install_dataset(args):
    body = {"hf_token": args.hf_token or ""}
    with _client(args.server) as c:
        print(f"Installing {args.name}...")
        started = _post(c, f"/api/datasets/install/{args.name}", body)
        job_id = started.get("job_id") if isinstance(started, dict) else None
        _out(_wait_install_job(c, job_id) if job_id else started)


def cmd_install_all(args):
    body = {"hf_token": args.hf_token or ""}
    with _client(args.server) as c:
        print("Installing all datasets...")
        started = _post(c, "/api/datasets/install-all", body)
        job_id = started.get("job_id") if isinstance(started, dict) else None
        _out(_wait_install_job(c, job_id) if job_id else started)


def cmd_hf_token(args):
    with _client(args.server) as c:
        d = _post(c, "/api/hf-token", {"token": args.token}) if args.token else _get(c, "/api/hf-token")
        _out(d)


def cmd_judge(args):
    """Read or update the optional judge endpoint used by refusal benchmarks."""
    with _client(args.server) as c:
        if args.url or args.model or args.api_key is not None or args.disable:
            current = _get(c, "/api/judge")
            body = {
                "api_url": args.url or current.get("api_url", ""),
                "model": args.model or current.get("model", ""),
                "enabled": not args.disable,
            }
            if args.api_key is not None:
                body["api_key"] = args.api_key
            _out(_post(c, "/api/judge", body))
        else:
            _out(_get(c, "/api/judge"))


def _build_run_body(args, saved=None):
    saved = saved or _load_config()
    api_url = getattr(args, "api_url", "") or saved.get("api_url", "")
    api_key = getattr(args, "api_key", "") or saved.get("api_key", "")
    if not api_url:
        sys.exit("Error: No API URL saved. Run: py cli.py connect --url http://127.0.0.1:1234")
    body = {"api_url": api_url, "api_key": api_key,
            "temperature": getattr(args, "temperature", None),
            "max_tokens": getattr(args, "max_tokens", 2048),
            "system_prompt": getattr(args, "system_prompt", "") or "",
            "notes": getattr(args, "notes", "") or "",
            "quick_test": getattr(args, "quick_test", False),
            "disable_repetition_detection": getattr(args, "no_repetition_detection", False),
            "stream_timeout": getattr(args, "stream_timeout", None),
            "stream_retries": getattr(args, "stream_retries", None)}
    pause = getattr(args, "pause_on_no_answer", None)
    if pause is not None:
        body["pause_on_no_answer"] = pause
    return body


def cmd_run(args):
    body = _build_run_body(args)
    body["model"] = args.model
    body["benchmark"] = args.benchmark
    with _client(args.server) as c:
        d = _post(c, "/api/run/start", body)
        print(f"Run #{d.get('run_id', '?')} started: {_bold(args.model)} on {_bold(args.benchmark)}")
        if args.wait and d.get("run_id"):
            result = _poll_run(c, d["run_id"])
            _show_result(result)
        elif not _json_mode:
            _out(d)


def cmd_batch(args):
    body = _build_run_body(args)
    body["model"] = args.model
    body["benchmarks"] = args.benchmarks
    with _client(args.server) as c:
        d = _post(c, "/api/batch/start", body)
        print(f"Batch {d.get('batch_id', '?')[:8]} started: {_bold(args.model)} on {', '.join(args.benchmarks)}")
        if args.wait and d.get("batch_id"):
            _out(_poll_batch(c, d["batch_id"]))
        elif not _json_mode:
            _out(d)


def cmd_model_queue(args):
    body = _build_run_body(args)
    body["models"] = args.models
    body["benchmarks"] = args.benchmarks
    with _client(args.server) as c:
        d = _post(c, "/api/model-queue/start", body)
        print(f"Model queue {d.get('queue_id', '?')[:8]} started")
        if args.wait and d.get("queue_id"):
            _out(_poll_queue(c))
        elif not _json_mode:
            _out(d)


def cmd_model_queue_active(args):
    with _client(args.server) as c:
        _out(_get(c, "/api/model-queue/active"))


def cmd_model_queue_halt(args):
    with _client(args.server) as c:
        _out(_post(c, "/api/model-queue/halt"))


def cmd_model_queue_skip(args):
    with _client(args.server) as c:
        _out(_post(c, "/api/model-queue/skip"))


def cmd_model_queue_resume(args):
    with _client(args.server) as c:
        body = {"api_key": getattr(args, "api_key", "") or ""}
        _out(_post(c, "/api/model-queue/resume", body))


def cmd_status(args):
    rid = args.run_id
    with _client(args.server) as c:
        if args.wait:
            result = _poll_run(c, rid)
            _show_result(result)
        else:
            d = _get(c, f"/api/run/{rid}/status")
            _out(d)


def cmd_poll(args):
    with _client(args.server) as c:
        _out(_get(c, "/api/poll", {"active_run_id": args.run_id or 0}))


def cmd_results(args):
    rid = args.run_id
    with _client(args.server) as c:
        d = _get(c, f"/api/runs/{rid}")
        if _json_mode:
            _out(d)
            return
        summary = d.get("summary", {})
        print(f"\n--- Run #{rid} ---")
        _out(summary)
        samples = d.get("samples", [])
        if samples:
            print(f"\nSamples ({len(samples)}):")
            for s in samples:
                passed = str(s.get("Correct", "")).startswith("✅")
                status = _green("PASS") if passed else _red("FAIL")
                tps = f"{s.get('TPS', 0):.1f} tps" if s.get("TPS") else ""
                tokens = s.get("Tokens", "")
                print(f"  [{status}] {s.get('Task', '?')}  {tps}  {tokens} tokens")


def cmd_history(args):
    with _client(args.server) as c:
        params = {}
        if args.limit:
            params["limit"] = args.limit
        if getattr(args, "all", False):
            params["all"] = "true"
        d = _get(c, "/api/runs", params)
        if _json_mode:
            _out(d)
            return
        runs = d.get("runs", [])

        # Client-side filtering
        if args.model:
            runs = [r for r in runs if args.model.lower() in r.get("Model", "").lower()]
        if args.benchmark:
            runs = [r for r in runs if args.benchmark.lower() in r.get("Benchmark", "").lower()]
        if args.status:
            runs = [r for r in runs if args.status.upper() == r.get("Status", "").upper()]

        total = d.get("total", len(runs))
        if not runs:
            print("No runs found.")
            return
        shown = len(runs)
        label = f"{shown}/{total}" if total > shown else str(total)
        print(f"\nHistory ({label} runs):")
        print(f"  {'ID':>5}  {'Status':<10}  {'Model':<30}  {'Benchmark':<20}  {'Accuracy':<10}  {'Det':<4}")
        print(f"  {'-'*5}  {'-'*10}  {'-'*30}  {'-'*20}  {'-'*10}  {'-'*4}")
        for r in runs:
            st = r.get("Status", "?")
            if st == "COMPLETED":
                st_display = _green(st)
            elif st in ("FAILED", "HALTED", "ERROR"):
                st_display = _red(st)
            elif st == "RUNNING":
                st_display = _yellow(st)
            else:
                st_display = st
            det = r.get("Detection Off")
            if det is None:
                det = r.get("Repetition Detection Off")
            det_s = "OFF" if det else "ON"
            print(f"  {r.get('Run ID', '?'):>5}  {st_display:<10}  {_trunc(r.get('Model', '?'), 30):<30}  {_trunc(r.get('Benchmark', '?'), 20):<20}  {r.get('Accuracy', '?'):<10}  {det_s:<4}")


def cmd_diff(args):
    with _client(args.server) as c:
        d = _get(c, f"/api/runs/{args.run_id}/diff/{args.task_id}")
        _out(d)


def cmd_comparison(args):
    with _client(args.server) as c:
        _out(_get(c, "/api/comparison", {"run_ids": args.run_ids}))


def cmd_export(args):
    fmt = args.format or "CSV"
    with _client(args.server) as c:
        r = c.get(f"/api/export/runs/{args.run_id}", params={"format": fmt}, follow_redirects=True)
        r.raise_for_status()
        fname = args.output or f"run_{args.run_id}.{fmt.lower()}"
        Path(fname).write_bytes(r.content)
        print(f"Exported {fname} ({len(r.content):,} bytes)")


def cmd_export_batch(args):
    fmt = args.format or "CSV"
    with _client(args.server) as c:
        r = c.get(f"/api/export/batch/{args.batch_id}", params={"format": fmt}, follow_redirects=True)
        r.raise_for_status()
        fname = args.output or f"batch_{args.batch_id}.{fmt.lower()}"
        Path(fname).write_bytes(r.content)
        print(f"Exported {fname} ({len(r.content):,} bytes)")


def cmd_export_history(args):
    fmt = args.format or "CSV"
    with _client(args.server) as c:
        r = c.get("/api/export/history", params={"format": fmt}, follow_redirects=True)
        r.raise_for_status()
        fname = args.output or f"history.{fmt.lower()}"
        Path(fname).write_bytes(r.content)
        print(f"Exported {fname} ({len(r.content):,} bytes)")


def cmd_export_selected(args):
    fmt = args.format or "CSV"
    with _client(args.server) as c:
        r = c.get("/api/export/selected", params={"run_ids": args.run_ids, "format": fmt}, follow_redirects=True)
        r.raise_for_status()
        fname = args.output or f"selected_{args.run_ids.replace(',', '_')}.{fmt.lower()}"
        Path(fname).write_bytes(r.content)
        print(f"Exported {fname} ({len(r.content):,} bytes)")


def cmd_batch_status(args):
    with _client(args.server) as c:
        _out(_get(c, f"/api/batch/{args.batch_id}"))


def cmd_leaderboard(args):
    with _client(args.server) as c:
        d = _get(c, "/api/leaderboard")
        if _json_mode:
            _out(d)
            return
        lb = d.get("leaderboard", [])
        if not lb:
            print("Leaderboard is empty.")
            return
        print(f"\nLeaderboard ({len(lb)} entries):")
        print(f"  {'ID':>5}  {'Model':<30}  {'Benchmark':<20}  {'Accuracy':<10}  {'Date':<12}")
        print(f"  {'-'*5}  {'-'*30}  {'-'*20}  {'-'*10}  {'-'*12}")
        for e in lb:
            print(f"  {e.get('Run ID', '?'):>5}  {_trunc(e.get('Model', '?'), 30):<30}  {_trunc(e.get('Benchmark', '?'), 20):<20}  {e.get('Accuracy', '?'):<10}  {e.get('Date', '?')}")


def cmd_leaderboard_delete(args):
    if not _confirm(f"Delete run #{args.run_id} from leaderboard?", yes=getattr(args, "yes", False)):
        print("Aborted.")
        return
    with _client(args.server) as c:
        _out(_delete(c, f"/api/leaderboard/{args.run_id}"))


def cmd_leaderboard_clear(args):
    if not _confirm("Clear entire leaderboard?", yes=getattr(args, "yes", False)):
        print("Aborted.")
        return
    with _client(args.server) as c:
        _out(_post(c, "/api/leaderboard/clear", {"confirm_text": "CONFIRM"}))


def cmd_telemetry(args):
    with _client(args.server) as c:
        d = _get(c, "/api/telemetry")
        if _json_mode:
            _out(d)
            return
        gpu = d.get("gpu_name", "N/A") if d.get("gpu_available") else "N/A"
        print("\n--- System Telemetry ---")
        _out({
            "CPU": f"{d.get('cpu_percent', 0):.1f}%",
            "RAM": f"{d.get('ram_used_gb', 0):.1f}/{d.get('ram_total_gb', 0):.1f} GB ({d.get('ram_percent', 0):.1f}%)",
            "GPU": gpu,
            "GPU Load": f"{d.get('gpu_load', 0):.1f}%",
            "VRAM": f"{d.get('vram_used_mb', 0):.0f}/{d.get('vram_total_mb', 0):.0f} MB ({d.get('vram_percent', 0):.1f}%)",
        })


def cmd_pause(args):
    with _client(args.server) as c:
        _out(_post(c, f"/api/run/{args.run_id}/pause"))


def cmd_resume_queue(args):
    with _client(args.server) as c:
        d = _get(c, "/api/resume-queue")
        if _json_mode:
            _out(d)
            return
        q = d.get("queue", [])
        if not q:
            print("Resume queue is empty.")
            return
        print("Queued to resume (FIFO — starts one at a time):")
        for e in q:
            print(f"  #{e.get('position', '?')}  run #{e['run_id']}  {e.get('benchmark_name', '?')}  ({e.get('model_name', '?')})")


def cmd_cancel_resume(args):
    with _client(args.server) as c:
        try:
            _out(_post(c, f"/api/run/{args.run_id}/cancel-resume"))
        except httpx.HTTPStatusError as e:
            sys.exit(f"Error: {_error_detail(e) or e}")


def cmd_queue_move(args):
    with _client(args.server) as c:
        try:
            _out(_post(c, f"/api/resume-queue/{args.run_id}/move", {"direction": args.direction}))
        except httpx.HTTPStatusError as e:
            sys.exit(f"Error: {_error_detail(e) or e}")


def cmd_resume(args):
    saved = _load_config()
    body = {"api_url": args.api_url or saved.get("api_url", ""),
            "api_key": args.api_key or saved.get("api_key", ""),
            "notes": getattr(args, "notes", "") or ""}
    # Send only explicitly set overrides: the server keeps the run's stored
    # values for omitted fields, so always sending defaults silently ignored
    # the user's flags (and reset the stored system prompt to "").
    for key, value in (("temperature", args.temperature),
                       ("max_tokens", args.max_tokens),
                       ("system_prompt", args.system_prompt),
                       ("stream_timeout", args.stream_timeout),
                       ("stream_retries", args.stream_retries)):
        if value is not None and value != "":
            body[key] = value
    pause = getattr(args, "pause_on_no_answer", None)
    if pause is not None:
        body["pause_on_no_answer"] = pause
    if not body["api_url"]:
        sys.exit("Error: No API URL saved. Run: py cli.py connect --url http://127.0.0.1:1234")
    with _client(args.server) as c:
        _out(_post(c, f"/api/run/{args.run_id}/resume", body))


def cmd_halt(args):
    with _client(args.server) as c:
        _out(_post(c, f"/api/run/{args.run_id}/halt"))


def cmd_retry_failed(args):
    with _client(args.server) as c:
        body = {}
        if args.api_url:
            body["api_url"] = args.api_url
        if args.api_key:
            body["api_key"] = args.api_key
        if args.only_skipped:
            body["only_skipped"] = True
        types: list[str] = list(getattr(args, "failure_type", None) or [])
        if getattr(args, "failure_types", ""):
            types += [t.strip() for t in args.failure_types.split(",") if t.strip()]
        if types:
            body["failure_types"] = types
        if getattr(args, "max_completion_tokens", None):
            body["max_completion_tokens"] = args.max_completion_tokens
        d = _post(c, f"/api/run/{args.run_id}/retry-failed", body)
        print(f"Run #{d.get('run_id', '?')} started - retrying {d.get('retried', '?')} failed samples in place.")
        if args.wait and d.get("run_id"):
            result = _poll_run(c, d["run_id"])
            _show_result(result)
        elif not _json_mode:
            _out(d)


def cmd_serve(args):
    port, host = args.port or 8000, args.host or "127.0.0.1"
    if host != "127.0.0.1" and host.lower() != "localhost":
        print(_yellow("Note: sharing on the network — LAN visitors need the LAN password."))
        print(_yellow("Set it first on this machine: py cli.py set-password"))
    print(f"Starting BenchMax on {host}:{port}...")
    os.execvp(sys.executable, [sys.executable, "-m", "uvicorn", "backend.main:app",
                               "--reload", "--host", host, "--port", str(port)])


def cmd_build_docker(args):
    with _client(args.server) as c:
        print("Building Docker image...")
        _out(_post(c, "/api/docker/build"))


def cmd_docker_status(args):
    with _client(args.server) as c:
        _out(_get(c, "/api/docker/status"))


def cmd_version(args):
    print(f"BenchMax CLI v{VERSION}")


def cmd_update_check(args):
    with _client(args.server) as c:
        path = "/api/version?refresh=true" if getattr(args, "refresh", False) else "/api/version"
        d = _get(c, path)
    if _json_mode:
        _out(d)
        return
    cur, latest = d.get("current"), d.get("latest")
    if not latest:
        print(f"BenchMax v{cur} — could not reach GitHub releases (offline?).")
        return
    if d.get("update_available"):
        print(f"Update available: v{cur} → v{latest}")
        print(f"Release: {d.get('html_url')}")
        print(f"Download: {d.get('download_url')}")
    else:
        print(f"BenchMax v{cur} is up to date.")


def cmd_set_password(args):
    import getpass
    password = args.password or getpass.getpass("New LAN password: ")
    if not password.strip():
        sys.exit("Error: password must not be empty.")
    with _client(args.server) as c:
        try:
            d = _post(c, "/api/auth/setup", {"password": password})
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 403:
                sys.exit("Error: set the password from the server machine itself (localhost).")
            raise
        _out(d)
        print("LAN password saved. Visitors on the network will now see a login screen.")


# ── mcp install ──────────────────────────────────────────────────────────────

def cmd_install_mcp(args):
    # NOTE: _get_saved_url() is the LM Studio URL, not the BenchMax server —
    # BENCHMAX_URL must point at BenchMax itself (--url or --server).
    # The file writing lives server-side (backend/ops/update.py) so the
    # Settings tab one-click button shares the exact same code path.
    base = (args.url or args.server or DEFAULT_BASE).rstrip("/")
    body = {"clients": [(args.client or "all").lower()], "url": base,
            "remote": args.remote, "uninstall": args.uninstall}
    with _client(args.server) as c:
        try:
            d = _post(c, "/api/mcp/install", body)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 403:
                sys.exit("Error: install MCP from the server machine itself (localhost).")
            raise
    action = "Removed BenchMax MCP from" if args.uninstall else "Wrote BenchMax MCP to"
    print(f"{action}:")
    for name, path in (d.get("configs") or {}).items():
        print(f"  {name}: {path}")
    print(f"BenchMax server must be running ({base}). Restart your AI app to pick it up.")


# ── parser ───────────────────────────────────────────────────────────────────

def build_parser():
    p = argparse.ArgumentParser(prog="benchmax",
        description="BenchMax CLI — LLM benchmarking from the command line",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
commands (65):
  health                        Check server status
   connect --url URL             Connect to LM Studio / OpenAI-compatible API
   models                        List loaded models
   provider                      Show the default provider endpoint
   provider-set --url URL        Set the default provider endpoint
   provider-health               Check the LLM backend is serving
   webhook-add --url URL         Notify this URL when runs finish
   webhooks                      List webhooks
   webhook-events                List subscribable webhook events
   webhook-events-set --id ID --events run.completed,run.progress
   webhook-delete --id ID        Delete a webhook
   rescore-preview --run-id N    Check whether a finished run can be re-graded
   rescore --run-id N [--dry-run]  Re-grade stored responses with current scorers
   sample-meta --run-id N --sample-id N  Show full stored sample metadata
   maintenance-overview          Show local storage footprint
   maintenance --action A [--confirm]  Preview/run a maintenance action
   schedules                     List scheduled runs
   schedule-add --model M --benchmark B --cron '*/15 * * * *'
   schedule-get/-update/-delete/-run --id N  Manage a schedule
  benchmarks                    List all benchmarks
  datasets                      Show dataset install status
  install-dataset / install-all Install (all) datasets
  hf-token                      Get/set HuggingFace token
  judge [--url U --model M]      Get/set the optional LLM judge endpoint
  run --model M --benchmark B   Run a single benchmark
  batch --model M --benchmarks  Run multiple benchmarks on one model
  model-queue --models M1 M2    Run benchmarks across multiple models
  status --run-id N             Check run progress
  poll                          Poll live telemetry
  model-queue-active            Check model queue status
  model-queue-halt / model-queue-skip  Control the model queue
  results --run-id N            Show run results
  history                       List all past runs
  diff --run-id N --task-id T   Show answer diff
  pause/resume/halt --run-id N  Control a running benchmark
  resume-queue                  Show runs queued to start (FIFO)
  cancel-resume --run-id N      Cancel a queued run so it never starts
  queue-move --run-id N --direction up|down  Move a queued run in the queue
  retry-failed --run-id N [--failure-type T]  Re-run only the failed samples of a finished run
  comparison --run-ids 1,2,3    Compare runs
  export / export-batch / export-history / export-selected  Export results
  batch-status --batch-id ID    Check batch status
  leaderboard                   View leaderboard
  leaderboard-delete / leaderboard-clear  Delete entries
  telemetry                     Show CPU/RAM/GPU stats
  build-docker                  Build Docker sandbox image
  docker-status                 Check Docker availability
   serve --port 8000             Start the server
   set-password                  Set the LAN login password (server machine only)
   install-mcp --client all      Register BenchMax MCP in app configs
   version                       Show CLI version
   update-check                  Check GitHub releases for a newer version

global flags:
  --json                        Machine-readable JSON output
  --verbose                     Show HTTP requests on stderr
  --server URL                  Override server address (default: http://127.0.0.1:8000)
  --yes                         Skip confirmation prompts

examples:
  py cli.py connect --url http://127.0.0.1:1234
  py cli.py run --model qwen3.5-0.8b --benchmark HumanEval --quick-test --wait
  py cli.py batch --model deepseek-r1 --benchmarks HumanEval MMLU-Pro --wait
  py cli.py history --json
  py cli.py history --model deepseek --status COMPLETED
""")
    p.add_argument("--server", default=DEFAULT_BASE, help="Server URL")
    p.add_argument("--json", action="store_true", help="JSON output")
    p.add_argument("--verbose", action="store_true", help="Show HTTP requests")
    p.add_argument("--yes", action="store_true", help="Skip confirmation prompts")
    sub = p.add_subparsers(dest="command")

    # Common parent so the global flags work in any position. SUPPRESS is
    # load-bearing: a subparser default (False/None) would overwrite a value
    # parsed before the subcommand ("benchmax --yes shutdown" used to prompt).
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    common.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS)
    common.add_argument("--yes", action="store_true", default=argparse.SUPPRESS)
    common.add_argument("--server", default=argparse.SUPPRESS)

    sub.add_parser("health", parents=[common], help="Check server status")
    sub.add_parser("shutdown", parents=[common], help="Stop the server")
    sv = sub.add_parser("serve", parents=[common], help="Start the server")
    sv.add_argument("--port", type=int, default=8000)
    sv.add_argument("--host", default="127.0.0.1", help="Use 0.0.0.0 to share on the network (LAN visitors need the LAN password)")

    cn = sub.add_parser("connect", parents=[common], help="Connect to LM Studio / API")
    cn.add_argument("--url", required=True)
    cn.add_argument("--api-key", default="")

    md = sub.add_parser("models", parents=[common], help="List loaded models")
    md.add_argument("--api-url", default="", help="Override API URL (default: saved provider)")

    sub.add_parser("provider", parents=[common], help="Show the default provider endpoint")
    ps = sub.add_parser("provider-set", parents=[common], help="Set the default provider endpoint")
    ps.add_argument("--url", required=True, help="Base URL, e.g. http://127.0.0.1:1234/v1")
    ps.add_argument("--api-key", default="", help="Probe-only key (never stored)")
    ph = sub.add_parser("provider-health", parents=[common], help="Check the LLM backend is serving")
    ph.add_argument("--api-url", default="", help="Override API URL (default: saved provider)")

    wa = sub.add_parser("webhook-add", parents=[common], help="Register a webhook")
    wa.add_argument("--url", required=True, help="https:// URL receiving the JSON POST")
    wa.add_argument("--events", default="", help="Comma-separated events (default: run.completed)")
    sub.add_parser("webhooks", parents=[common], help="List webhooks")
    sub.add_parser("webhook-events", parents=[common], help="List subscribable webhook events")
    wes = sub.add_parser("webhook-events-set", parents=[common], help="Set a webhook's events")
    wes.add_argument("--id", required=True)
    wes.add_argument("--events", required=True, help="Comma-separated event ids")
    wd = sub.add_parser("webhook-delete", parents=[common], help="Delete a webhook")
    wd.add_argument("--id", required=True)

    # rescore + sample inspector
    rp = sub.add_parser("rescore-preview", parents=[common], help="Check if a run can be re-graded")
    rp.add_argument("--run-id", type=int, required=True)
    rs = sub.add_parser("rescore", parents=[common], help="Re-grade a finished run with current scorers")
    rs.add_argument("--run-id", type=int, required=True)
    rs.add_argument("--dry-run", action="store_true", help="Report the diff without writing")
    rs.add_argument("--max-samples", type=int, default=None)
    rs.add_argument("--include-skipped", action="store_true",
                    help="Also re-grade Docker-unavailable skips (stored answers never graded)")
    sm = sub.add_parser("sample-meta", parents=[common], help="Show full stored metadata for one sample")
    sm.add_argument("--run-id", type=int, required=True)
    sm.add_argument("--sample-id", type=int, required=True)

    # data maintenance
    sub.add_parser("maintenance-overview", parents=[common], help="Show local storage footprint")
    mn = sub.add_parser("maintenance", parents=[common], help="Preview or run a maintenance action")
    mn.add_argument("--action", required=True,
                    help="vacuum|prune_exports|prune_backups|hf_prune")
    mn.add_argument("--keep", type=int, default=None,
                    help="Files to keep (default: the action's own default)")
    mn.add_argument("--confirm", action="store_true", help="Actually perform the action")

    # scheduled runs
    sub.add_parser("schedules", parents=[common], help="List scheduled runs")
    sa = sub.add_parser("schedule-add", parents=[common], help="Schedule a recurring benchmark run")
    sa.add_argument("--model", required=True)
    sa.add_argument("--benchmark", required=True)
    sa.add_argument("--cron", required=True, help="5-field cron, e.g. '*/15 * * * *'")
    sa.add_argument("--tz", default="UTC")
    sa.add_argument("--name", default="")
    sg = sub.add_parser("schedule-get", parents=[common], help="Show one schedule")
    sg.add_argument("--id", type=int, required=True)
    su = sub.add_parser("schedule-update", parents=[common], help="Update a schedule")
    su.add_argument("--id", type=int, required=True)
    su.add_argument("--cron")
    su.add_argument("--tz")
    su.add_argument("--name")
    su.add_argument("--enabled", help="true|false")
    sx = sub.add_parser("schedule-delete", parents=[common], help="Delete a schedule")
    sx.add_argument("--id", type=int, required=True)
    sn = sub.add_parser("schedule-run", parents=[common], help="Trigger a schedule now")
    sn.add_argument("--id", type=int, required=True)

    sub.add_parser("benchmarks", parents=[common], help="List all benchmarks")
    sub.add_parser("datasets", parents=[common], help="Show dataset install status")

    di = sub.add_parser("install-dataset", parents=[common], help="Install a dataset")
    di.add_argument("name")
    di.add_argument("--hf-token", default="")
    diall = sub.add_parser("install-all", parents=[common], help="Install all datasets")
    diall.add_argument("--hf-token", default="")
    hft = sub.add_parser("hf-token", parents=[common], help="Get/set HuggingFace token")
    hft.add_argument("--token", default="")
    jd = sub.add_parser("judge", parents=[common],
                        help="Get/set the optional LLM judge endpoint")
    jd.add_argument("--url", default="", help="OpenAI-compatible base URL")
    jd.add_argument("--model", default="", help="Judge model ID")
    jd.add_argument("--api-key", default=None, help="Judge API key (omit to keep)")
    jd.add_argument("--disable", action="store_true", help="Disable the judge")

    # run
    run_p = sub.add_parser("run", parents=[common], help="Run a single benchmark")
    run_p.add_argument("--model", required=True, help="Model name or ID")
    run_p.add_argument("--benchmark", required=True, help="Benchmark name")
    run_p.add_argument("--api-url", default="", help="Override API URL for this run")
    run_p.add_argument("--api-key", default="", help="Override API key for this run")
    run_p.add_argument("--temperature", type=float, default=None)
    run_p.add_argument("--max-tokens", type=int, default=2048)
    run_p.add_argument("--system-prompt", default="")
    run_p.add_argument("--notes", default="", help="Run notes saved with the run, e.g. 'KV cache: Q8_0 · Batch size: 512'")
    run_p.add_argument("--pause-on-no-answer", action="store_true", default=None, help="Pause the run when most answers are cut off mid-thinking")
    run_p.add_argument("--quick-test", action="store_true", default=False, help="Use 5-sample mini dataset")
    run_p.add_argument("--full", action="store_true", help="Use full dataset (default)")
    run_p.add_argument("--no-repetition-detection", action="store_true")
    run_p.add_argument("--stream-timeout", type=float, default=None, help="Max seconds without stream data before a sample is declared stalled (30-3600, default 300)")
    run_p.add_argument("--stream-retries", type=int, default=None, help="Extra attempts per stalled stream (0-5, default 1)")
    run_p.add_argument("--wait", action="store_true", help="Block until done")

    # batch
    batch_p = sub.add_parser("batch", parents=[common], help="Run multiple benchmarks on one model")
    batch_p.add_argument("--model", required=True, help="Model name or ID")
    batch_p.add_argument("--benchmarks", nargs="+", required=True, help="Benchmark names")
    batch_p.add_argument("--api-url", default="", help="Override API URL for this run")
    batch_p.add_argument("--api-key", default="", help="Override API key for this run")
    batch_p.add_argument("--temperature", type=float, default=None)
    batch_p.add_argument("--max-tokens", type=int, default=2048)
    batch_p.add_argument("--system-prompt", default="")
    batch_p.add_argument("--notes", default="", help="Run notes saved with every run in the batch, e.g. 'KV cache: Q8_0 · Batch size: 512'")
    batch_p.add_argument("--pause-on-no-answer", action="store_true", default=None, help="Pause the run when most answers are cut off mid-thinking")
    batch_p.add_argument("--quick-test", action="store_true", default=False, help="Use 5-sample mini dataset")
    batch_p.add_argument("--full", action="store_true", help="Use full dataset (default)")
    batch_p.add_argument("--no-repetition-detection", action="store_true")
    batch_p.add_argument("--stream-timeout", type=float, default=None, help="Max seconds without stream data before a sample is declared stalled (30-3600, default 300)")
    batch_p.add_argument("--stream-retries", type=int, default=None, help="Extra attempts per stalled stream (0-5, default 1)")
    batch_p.add_argument("--wait", action="store_true", help="Block until done")

    # model-queue
    mq_p = sub.add_parser("model-queue", parents=[common], help="Run benchmarks across multiple models")
    mq_p.add_argument("--models", nargs="+", required=True, help="Model names")
    mq_p.add_argument("--benchmarks", nargs="+", required=True, help="Benchmark names")
    mq_p.add_argument("--api-url", default="", help="Override API URL for this run")
    mq_p.add_argument("--api-key", default="", help="Override API key for this run")
    mq_p.add_argument("--temperature", type=float, default=None)
    mq_p.add_argument("--max-tokens", type=int, default=2048)
    mq_p.add_argument("--system-prompt", default="")
    mq_p.add_argument("--notes", default="", help="Run notes saved with every run in the queue, e.g. 'KV cache: Q8_0 · Batch size: 512'")
    mq_p.add_argument("--pause-on-no-answer", action="store_true", default=None, help="Pause the run when most answers are cut off mid-thinking")
    mq_p.add_argument("--quick-test", action="store_true", default=False, help="Use 5-sample mini dataset")
    mq_p.add_argument("--full", action="store_true", help="Use full dataset (default)")
    mq_p.add_argument("--no-repetition-detection", action="store_true")
    mq_p.add_argument("--stream-timeout", type=float, default=None, help="Max seconds without stream data before a sample is declared stalled (30-3600, default 300)")
    mq_p.add_argument("--stream-retries", type=int, default=None, help="Extra attempts per stalled stream (0-5, default 1)")
    mq_p.add_argument("--wait", action="store_true", help="Block until done")

    st = sub.add_parser("status", parents=[common], help="Check run progress")
    st.add_argument("--run-id", type=int, required=True)
    st.add_argument("--wait", action="store_true", help="Block until done")

    pl = sub.add_parser("poll", parents=[common], help="Poll live telemetry")
    pl.add_argument("--run-id", type=int, default=0)

    sub.add_parser("model-queue-active", parents=[common], help="Check model queue status")
    sub.add_parser("model-queue-halt", parents=[common], help="Halt model queue")
    sub.add_parser("model-queue-skip", parents=[common], help="Skip current model in queue")
    mqr = sub.add_parser("model-queue-resume", parents=[common], help="Resume an interrupted model queue")
    mqr.add_argument("--api-key", default="", help="Provider API key (never persisted)")

    pa = sub.add_parser("pause", parents=[common], help="Pause a run")
    pa.add_argument("--run-id", type=int, required=True)
    re = sub.add_parser("resume", parents=[common], help="Resume a run")
    re.add_argument("--run-id", type=int, required=True)
    re.add_argument("--api-url", default="")
    re.add_argument("--api-key", default="")
    re.add_argument("--temperature", type=float, default=None)
    re.add_argument("--max-tokens", type=int, default=None)
    re.add_argument("--system-prompt", default="")
    re.add_argument("--notes", default="", help="Replace the run's notes (omit to keep existing notes)")
    re.add_argument("--pause-on-no-answer", action="store_true", default=None, help="Enable auto-pause on cut-off answers (omit to keep the stored setting)")
    re.add_argument("--stream-timeout", type=float, default=None, help="Max seconds without stream data before a sample is declared stalled (30-3600)")
    re.add_argument("--stream-retries", type=int, default=None, help="Extra attempts per stalled stream (0-5)")
    ha = sub.add_parser("halt", parents=[common], help="Halt a run")
    ha.add_argument("--run-id", type=int, required=True)
    sub.add_parser("resume-queue", parents=[common], help="List runs queued to start (FIFO)")
    cr = sub.add_parser("cancel-resume", parents=[common],
                        help="Cancel a queued run so it never auto-starts")
    cr.add_argument("--run-id", type=int, required=True)
    qm = sub.add_parser("queue-move", parents=[common],
                        help="Move a queued run up/down in the queue")
    qm.add_argument("--run-id", type=int, required=True)
    qm.add_argument("--direction", choices=["up", "down"], required=True,
                    help="up = starts sooner, down = starts later")

    rf = sub.add_parser("retry-failed", parents=[common],
                        help="Re-run only the failed samples of a finished run, in place")
    rf.add_argument("--run-id", type=int, required=True)
    rf.add_argument("--api-url", default="", help="Provider base URL for the child run (default: stored/default)")
    rf.add_argument("--api-key", default="", help="Provider API key for the child run (never persisted)")
    rf.add_argument("--only-skipped", action="store_true",
                    help="Retry only Docker-unavailable skipped samples (not genuine failures)")
    rf.add_argument("--failure-type", action="append", default=[], metavar="TYPE",
                    help="Retry only this failure class (repeatable). One of: repetition, skipped, "
                         "no_answer, extraction, execution, wrong_answer, other")
    rf.add_argument("--failure-types", default="", metavar="TYPE,TYPE",
                    help="Comma-separated failure classes to retry (same values as --failure-type)")
    rf.add_argument("--max-completion-tokens", type=int, default=None,
                    help="One-shot generation budget for this retry pass (e.g. more room for no-answer samples)")
    rf.add_argument("--wait", action="store_true", help="Block until the retry run finishes")

    res = sub.add_parser("results", parents=[common], help="Show run results")
    res.add_argument("--run-id", type=int, required=True)

    hist = sub.add_parser("history", parents=[common], help="List all past runs")
    hist.add_argument("--limit", type=int, default=0, help="Max runs to show (server caps a page at 500; 0 = default page)")
    hist.add_argument("--all", action="store_true", help="Show every run (unbounded)")
    hist.add_argument("--model", default="", help="Filter by model name")
    hist.add_argument("--benchmark", default="", help="Filter by benchmark name")
    hist.add_argument("--status", default="", help="Filter by status (COMPLETED, FAILED, etc)")

    df = sub.add_parser("diff", parents=[common], help="Show answer diff")
    df.add_argument("--run-id", type=int, required=True)
    df.add_argument("--task-id", required=True)

    cmp = sub.add_parser("comparison", parents=[common], help="Compare runs")
    cmp.add_argument("--run-ids", required=True, help="Comma-separated run IDs")

    for name in ("export", "export-batch", "export-history"):
        pr = sub.add_parser(name, parents=[common])
        if name != "export-history":
            pr.add_argument("--run-id" if name == "export" else "--batch-id", required=True)
        pr.add_argument("--format", choices=["CSV", "JSON"], default="CSV")
        pr.add_argument("--output", "-o", default="")

    es = sub.add_parser("export-selected", parents=[common], help="Export selected runs")
    es.add_argument("--run-ids", required=True, help="Comma-separated run IDs")
    es.add_argument("--format", choices=["CSV", "JSON"], default="CSV")
    es.add_argument("--output", "-o", default="")

    bs = sub.add_parser("batch-status", parents=[common], help="Check batch status")
    bs.add_argument("--batch-id", required=True)

    sub.add_parser("leaderboard", parents=[common], help="View leaderboard")
    ld = sub.add_parser("leaderboard-delete", parents=[common], help="Delete from leaderboard")
    ld.add_argument("--run-id", type=int, required=True)
    sub.add_parser("leaderboard-clear", parents=[common], help="Clear leaderboard")

    sub.add_parser("telemetry", parents=[common], help="Show system telemetry")
    sub.add_parser("build-docker", parents=[common], help="Build Docker sandbox image")
    sub.add_parser("docker-status", parents=[common], help="Check Docker status")
    spw = sub.add_parser("set-password", parents=[common], help="Set the LAN login password (run on the server machine)")
    spw.add_argument("--password", default="", help="New password (prompted securely if omitted)")
    mi = sub.add_parser("install-mcp", parents=[common], help="Register BenchMax MCP in app configs")
    mi.add_argument("--client", default="all", help="all|claude|opencode|cursor|vscode")
    mi.add_argument("--url", default="", help="BenchMax base URL (default: saved config or --server)")
    mi.add_argument("--remote", action="store_true", help="Write remote /mcp URL entries instead of stdio")
    mi.add_argument("--uninstall", action="store_true", help="Remove the benchmax entries again")
    sub.add_parser("version", parents=[common], help="Show CLI version")
    uc = sub.add_parser("update-check", parents=[common], help="Check GitHub releases for a newer BenchMax")
    uc.add_argument("--refresh", action="store_true", help="Bypass the 24h server cache")
    return p


COMMANDS = {
    "health": cmd_health, "shutdown": cmd_shutdown, "serve": cmd_serve,
    "connect": cmd_connect, "models": cmd_models, "benchmarks": cmd_benchmarks,
    "provider": cmd_provider, "provider-set": cmd_provider_set,
    "provider-health": cmd_provider_health,
    "webhook-add": cmd_webhook_add, "webhooks": cmd_webhooks,
    "webhook-delete": cmd_webhook_delete,
    "webhook-events": cmd_webhook_events, "webhook-events-set": cmd_webhook_events_set,
    "rescore-preview": cmd_rescore_preview, "rescore": cmd_rescore,
    "sample-meta": cmd_sample_meta,
    "maintenance-overview": cmd_maintenance_overview, "maintenance": cmd_maintenance,
    "schedules": cmd_schedules, "schedule-add": cmd_schedule_add,
    "schedule-get": cmd_schedule_get, "schedule-update": cmd_schedule_update,
    "schedule-delete": cmd_schedule_delete, "schedule-run": cmd_schedule_run,
    "datasets": cmd_datasets, "install-dataset": cmd_install_dataset,
    "install-all": cmd_install_all, "hf-token": cmd_hf_token, "judge": cmd_judge,
    "run": cmd_run, "batch": cmd_batch, "model-queue": cmd_model_queue,
    "model-queue-active": cmd_model_queue_active,
    "model-queue-halt": cmd_model_queue_halt, "model-queue-skip": cmd_model_queue_skip,
    "model-queue-resume": cmd_model_queue_resume,
    "status": cmd_status, "poll": cmd_poll, "results": cmd_results,
    "history": cmd_history, "diff": cmd_diff, "comparison": cmd_comparison,
    "export": cmd_export, "export-batch": cmd_export_batch,
    "export-history": cmd_export_history, "export-selected": cmd_export_selected,
    "batch-status": cmd_batch_status,
    "leaderboard": cmd_leaderboard, "leaderboard-delete": cmd_leaderboard_delete,
    "leaderboard-clear": cmd_leaderboard_clear, "telemetry": cmd_telemetry,
    "pause": cmd_pause, "resume": cmd_resume, "halt": cmd_halt,
    "resume-queue": cmd_resume_queue, "cancel-resume": cmd_cancel_resume, "queue-move": cmd_queue_move,
    "retry-failed": cmd_retry_failed,
    "build-docker": cmd_build_docker, "docker-status": cmd_docker_status, "version": cmd_version,
    "set-password": cmd_set_password, "update-check": cmd_update_check,
    "install-mcp": cmd_install_mcp,
}


def main():
    global _json_mode, _verbose_mode

    # Pre-scan for global flags before argparse (so they work in any position)
    _json_mode = "--json" in sys.argv
    _verbose_mode = "--verbose" in sys.argv

    parser = build_parser()
    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(0)

    # Also check argparse-parsed values (for when flags come after subcommand)
    if hasattr(args, "json") and args.json:
        _json_mode = True
    if hasattr(args, "verbose") and args.verbose:
        _verbose_mode = True

    if args.command == "version":
        cmd_version(args)
        sys.exit(0)

    handler = COMMANDS.get(args.command)
    if not handler:
        parser.print_help()
        sys.exit(1)

    if hasattr(args, "full") and args.full:
        args.quick_test = False

    if args.command != "serve":
        server_url = getattr(args, "server", DEFAULT_BASE)
        if not _is_server_up(server_url):
            if not _ensure_server(server_url):
                sys.exit(f"Cannot start server at {server_url}")

    try:
        handler(args)
    except httpx.ConnectError:
        sys.exit(f"Cannot connect to {args.server}. Is BenchMax running?")
    except httpx.HTTPStatusError as e:
        endpoint = str(e.request.url) if hasattr(e, "request") else ""
        sys.exit(f"HTTP {e.response.status_code} {endpoint}: {_error_detail(e)}")
    except KeyboardInterrupt:
        print("\nInterrupted.")
    except SystemExit:
        raise
    except Exception as e:
        sys.exit(f"Error: {type(e).__name__}: {e}")


if __name__ == "__main__":
    main()
