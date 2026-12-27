"""Docker-based sandbox for code execution isolation.

Uses a single combined Docker image with all runtimes (Python, Node, GCC,
Java, Go, Rust) for cross-language benchmark execution. Replaces the 6
separate images with one unified image.

Architecture:
    1. Host writes config JSON to tmpdir
    2. Host starts container with tmpdir mounted at /workspace
    3. Container runs /opt/benchmax/container_runner.py which reads config,
       executes code, writes result JSON
    4. Host reads result JSON from tmpdir
    5. Host cleans up tmpdir

Requires Docker Desktop (Windows/Mac) or Docker Engine (Linux).

Build: docker build -t benchmax-sandbox -f backend/docker/Dockerfile .
"""

import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import stat
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

IMAGE_NAME = "benchmax-sandbox"
DOCKERFILE_DIR = str(Path(__file__).parents[2] / "backend" / "docker")
CONTAINER_RUNNER = "/opt/benchmax/container_runner.py"
CONTAINER_SUPERVISOR = "/opt/benchmax/container_supervisor.py"

# Container-shared tmpdirs are writable by the sandboxed process. A malicious
# model can try to replace the result file with a symlink to a host file, a
# FIFO (hang the host reader), or a huge/NaN payload. Cap and validate it.
_MAX_RESULT_BYTES = 2 * 1024 * 1024


def read_container_result(path: str) -> Any:
    """Read a container-written result JSON safely; raise ValueError on abuse.

    Rejects anything that is not a regular file (symlinks, FIFOs, devices) both
    before and after opening, follows at most a hard-capped read, and reports
    malformed JSON as a clear error instead of hanging or crashing the host.
    """
    try:
        st = os.lstat(path)
    except OSError as e:
        raise ValueError(f"Container result file is unavailable: {e}") from e
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(
            "Container result file is not a regular file (symlink/FIFO/device "
            "rejected) — treating the sample as failed"
        )
    if st.st_size > _MAX_RESULT_BYTES:
        raise ValueError(f"Container result file is too large ({st.st_size} bytes)")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError("Container result changed to a non-regular file during read")
        with os.fdopen(fd, "r", encoding="utf-8") as f:
            fd = -1  # fdopen now owns it
            raw = f.read(_MAX_RESULT_BYTES + 1)
    finally:
        if fd != -1:
            os.close(fd)
    if len(raw) > _MAX_RESULT_BYTES:
        raise ValueError("Container result exceeded the size cap while reading")
    try:
        return json.loads(raw)
    except (ValueError, TypeError) as e:
        raise ValueError(f"Container result is not valid JSON: {e}") from e


_ENVELOPE_VERSION = 2


def _reject_json_constant(value: str):
    raise ValueError(f"non-finite number {value!r} is not allowed")


def _payload_indicates_pass(result) -> bool:
    """True when a container verdict claims success (for exit-code gating)."""
    if isinstance(result, dict):
        return (result.get("success") is True
                or str(result.get("result") or "").lower() == "passed")
    first = result[0] if isinstance(result, list) and result else None
    if isinstance(first, str):
        return first.strip().lower() in ("passed", "success")
    if isinstance(first, dict):
        return (first.get("success") is True
                or str(first.get("result") or "").lower() == "passed")
    return False


def new_result_nonce() -> str:
    """Per-sample secret for the supervisor's result MAC (stdin only)."""
    return secrets.token_hex(32)


def trusted_result(path: str, nonce: str, func: str | None = None,
                   exit_code: int | None = None):
    """Authenticate and validate the supervisor's result envelope.

    The candidate shares the writable mount, so the file alone is not
    trustworthy: only an HMAC over the body with the per-sample nonce (which
    never touches the filesystem, argv or environment) proves the trusted
    supervisor wrote it. Raises ValueError on anything else.
    """
    raw = read_container_result(path)  # regular file + size cap + JSON checks
    if not isinstance(raw, dict) or set(raw) != {"v", "body", "mac"}:
        raise ValueError("not a signed result envelope")
    if raw.get("v") != _ENVELOPE_VERSION:
        raise ValueError(f"unsupported envelope version {raw.get('v')!r}")
    try:
        body = base64.b64decode(str(raw["body"]), validate=True)
        expected = hmac.new(nonce.encode(), body, hashlib.sha256).hexdigest()
    except (ValueError, TypeError) as e:
        raise ValueError(f"undecodable envelope: {e}") from e
    if not hmac.compare_digest(expected, str(raw["mac"])):
        raise ValueError("result signature mismatch")
    try:
        payload = json.loads(body.decode("utf-8"),
                             parse_constant=_reject_json_constant)
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError(f"signed body is not valid JSON: {e}") from e
    if not isinstance(payload, dict) or payload.get("v") != _ENVELOPE_VERSION:
        raise ValueError("unsupported signed payload")
    if func is not None and payload.get("func") != func:
        raise ValueError(f"result is for {payload.get('func')!r}, expected {func!r}")
    result = payload.get("result")
    # Callers index/append a list; a dict payload would KeyError downstream.
    # The supervisor always writes a list, so reject anything else here.
    if not isinstance(result, list):
        raise ValueError("signed result has an unexpected shape")
    if exit_code not in (None, 0) and _payload_indicates_pass(result):
        raise ValueError(f"pass payload with non-zero container exit code {exit_code}")
    return result


def _docker_available(timeout: float = 20) -> bool:
    """Check if Docker CLI is available and daemon is running.

    ``docker info`` can hang past 10s when the host is busy (LM Studio +
    Docker Desktop + a large image), so a single 10s shot produces false
    negatives. 20s timeout + one retry before declaring the daemon down.
    ``timeout`` is shortened by the mid-run retry loop, which must not spend
    more time probing than the retry schedule allows.
    """
    for _attempt in range(2):
        try:
            result = subprocess.run(
                ["docker", "info"],
                capture_output=True, timeout=timeout,
            )
            return result.returncode == 0
        except FileNotFoundError:
            return False
        except subprocess.TimeoutExpired:
            continue
        except OSError as e:
            # e.g. WinError 1455 (pagefile exhausted) — daemon unreachable;
            # callers treat this as "Docker unavailable" instead of crashing.
            logger.warning("Docker availability probe failed: %s", e)
            return False
    return False


def is_docker_available() -> bool:
    """Public probe: Docker CLI present and daemon running.

    Stable wrapper around :func:`_docker_available` so callers never need
    the private name (previously ``livebench.py`` imported ``_docker_available``
    directly).
    """
    return _docker_available()


def is_sandbox_usable() -> bool:
    """Public probe: Docker daemon up AND the benchmax-sandbox image built."""
    try:
        return bool(_docker_available() and _image_exists())
    except Exception:
        return False


# --- Cached probes for run-level decisions -----------------------------------
# `docker info` can take up to 40s on a wedged host. Run preflight, batch
# chaining and mid-run abort checks must never pay that per sample or per poll
# tick, so their answers are cached for a short TTL. User-facing one-shot
# probes (/api/docker/status) stay uncached for freshness.
_PROBE_TTL = 30.0
_probe_cache: Dict[str, Dict[str, Any]] = {
    "daemon": {"at": float("-inf"), "ok": False},
    "image": {"at": float("-inf"), "ok": False},
}
_probe_lock = threading.Lock()


def _cached_probe(kind: str, probe, ttl: float = _PROBE_TTL) -> bool:
    now = time.monotonic()
    with _probe_lock:
        entry = _probe_cache[kind]
        if now - entry["at"] < ttl:
            return bool(entry["ok"])
    ok = bool(probe())
    with _probe_lock:
        _probe_cache[kind] = {"at": time.monotonic(), "ok": ok}
    return ok


def is_docker_available_cached(ttl: float = _PROBE_TTL) -> bool:
    """Short-TTL cached version of :func:`is_docker_available`."""
    return _cached_probe("daemon", _docker_available, ttl)


def is_sandbox_usable_cached(ttl: float = _PROBE_TTL) -> bool:
    """Short-TTL cached version of :func:`is_sandbox_usable`.

    Checks the daemon first (cached); the image probe only runs when the
    daemon is up, and is cached separately.
    """
    if not is_docker_available_cached(ttl):
        return False
    return _cached_probe("image", _image_exists, ttl)


def invalidate_docker_probe_cache() -> None:
    """Drop cached probe answers (e.g. after the user restarts Docker)."""
    with _probe_lock:
        for entry in _probe_cache.values():
            entry["at"] = float("-inf")


# --- Daemon-loss recovery ----------------------------------------------------
# A Docker Desktop/WSL hiccup can drop the daemon mid-run. Instead of aborting
# the whole benchmark, wait for it to come back with a bounded, front-loaded
# backoff: short waits catch a quick restart, the long tail covers a full
# daemon restart without hanging the run forever.
DOCKER_RETRY_SCHEDULE = (5, 5, 5, 10, 30, 60, 120, 240)
# `docker info` can take 40s when the host is wedged; during retries we probe
# with a short timeout so the schedule means what it says.
_RETRY_PROBE_TIMEOUT = 5.0
# After a full schedule is exhausted, remember it briefly so the next
# Docker-only benchmark in a batch doesn't burn another ~8 minutes.
_DOCKER_COOLDOWN_SEC = 300.0
_docker_down_until = 0.0
_docker_down_lock = threading.Lock()


def mark_docker_exhausted(cooldown: float = _DOCKER_COOLDOWN_SEC) -> None:
    """Remember that Docker just failed a full retry schedule."""
    global _docker_down_until
    with _docker_down_lock:
        _docker_down_until = time.monotonic() + cooldown


def docker_cooldown_remaining() -> float:
    """Seconds left on the post-exhaustion cool-down (0 when none)."""
    with _docker_down_lock:
        return max(0.0, _docker_down_until - time.monotonic())


def wait_for_docker(schedule=DOCKER_RETRY_SCHEDULE, stop_check=None,
                    on_wait=None, probe=None, sleep=None) -> bool:
    """Wait for the Docker daemon to come back after a mid-run loss.

    Probes first, then sleeps each delay and re-probes. Sleeps are sliced
    (0.5s) so a halt stays responsive. Returns True when the daemon answers,
    False when the schedule is exhausted (which arms the shared cool-down),
    a halt arrives, or a recent exhaustion is still cooling down.

    ``probe``/``sleep``/``on_wait`` are injectable for tests: ``probe`` is a
    zero-arg callable, ``sleep`` takes seconds, ``on_wait(attempt, total,
    delay)`` is called before each sleep (the UI's "waiting for Docker").
    """
    if docker_cooldown_remaining() > 0:
        return False
    check = probe or (lambda: _docker_available(timeout=_RETRY_PROBE_TIMEOUT))
    sleeper = sleep or time.sleep
    for attempt, delay in enumerate(schedule, 1):
        if stop_check is not None and stop_check():
            return False
        if check():
            invalidate_docker_probe_cache()
            return True
        if on_wait is not None:
            try:
                on_wait(attempt, len(schedule), delay)
            except Exception:
                pass
        remaining = float(delay)
        while remaining > 0:
            if stop_check is not None and stop_check():
                return False
            step = min(0.5, remaining)
            sleeper(step)
            remaining -= step
    if check():
        invalidate_docker_probe_cache()
        return True
    mark_docker_exhausted()
    return False


# --- Engine-wedge detection --------------------------------------------------
# `docker info` / `docker ps` can succeed while container *start* hangs
# forever (wedged Docker Desktop backend — observed 2026-09-19: every
# `docker run`, even hello-world, hung; readiness stayed green). When a
# benchmark container times out, this probe distinguishes "slow test" from
# "engine cannot start containers" so the error names the real cause.
_ENGINE_PROBE_TTL = 300.0
# `at` starts at -inf, not 0.0: time.monotonic() is seconds-since-boot on
# Windows, so a 0.0 sentinel reads as "probed just now" for the first TTL
# seconds of uptime and the wedge probe never runs on a fresh boot.
_engine_probe_cache: Dict[str, Any] = {"at": float("-inf"), "ok": True}
_engine_probe_lock = threading.Lock()


def _engine_can_start_containers(timeout: float = 30.0) -> bool:
    """Try starting a trivial container in the sandbox image. Cached (TTL 5 min).

    Returns True when the engine starts containers, False when start hangs
    or fails. Never raises. Only called on the container-timeout path, so
    the happy path pays nothing.
    """
    now = time.monotonic()
    with _engine_probe_lock:
        if now - _engine_probe_cache["at"] < _ENGINE_PROBE_TTL:
            return _engine_probe_cache["ok"]
    try:
        result = subprocess.run(
            ["docker", "run", "--rm", "--network", "none", "--cap-drop", "ALL",
             "--read-only", IMAGE_NAME, "echo", "ok"],
            capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace",
        )
        ok = result.returncode == 0 and "ok" in (result.stdout or "")
    except Exception:
        ok = False
    with _engine_probe_lock:
        _engine_probe_cache["at"] = time.monotonic()
        _engine_probe_cache["ok"] = ok
    return ok


def _engine_wedge_suffix(timeout: float = 30.0) -> str:
    """Return '' when the engine starts containers, else a diagnosis suffix."""
    if _engine_can_start_containers(timeout):
        return ""
    logger.warning("Docker engine wedge detected: daemon responds but containers won't start")
    return (
        " — Docker engine cannot start containers "
        "(daemon responds but container start hangs). "
        "Restart Docker Desktop and verify with: "
        "docker run --rm benchmax-sandbox echo ok"
    )


class DockerEngineLost(RuntimeError):
    """The daemon/engine vanished mid-command (infrastructure, not a grade)."""


# stderr shapes Docker CLI emits when the daemon dies between probe and run.
_ENGINE_LOST_MARKERS = (
    "cannot connect to the docker daemon",
    "error during connect",
    "is the docker daemon running",
    "docker daemon is not running",
    "open //./pipe/docker",
)


def _looks_like_engine_loss(stderr: str) -> bool:
    low = (stderr or "").lower()
    return any(marker in low for marker in _ENGINE_LOST_MARKERS)


def _image_exists() -> bool:
    """Check if the benchmax-sandbox image exists locally.

    Same 20s + one-retry contract as :func:`_docker_available` — a busy
    host must not report a missing image that is in fact built.
    """
    for _attempt in range(2):
        try:
            result = subprocess.run(
                ["docker", "image", "inspect", IMAGE_NAME],
                capture_output=True, timeout=20,
            )
            return result.returncode == 0
        except FileNotFoundError:
            return False
        except subprocess.TimeoutExpired:
            continue
        except OSError as e:
            logger.warning("Docker image probe failed: %s", e)
            return False
    return False


def build_image() -> Dict[str, Any]:
    """Build the benchmax-sandbox Docker image.

    Returns dict with 'success' bool and optional 'error' message.
    """
    if not _docker_available():
        return {"success": False, "error": "Docker is not available or not running"}

    project_root = str(Path(__file__).parents[2])
    logger.info("Building Docker image %s from %s", IMAGE_NAME, DOCKERFILE_DIR)

    try:
        result = subprocess.run(
            ["docker", "build", "-t", IMAGE_NAME, "-f",
             os.path.join(DOCKERFILE_DIR, "Dockerfile"), project_root],
            capture_output=True, text=True, timeout=600,
            encoding="utf-8", errors="replace",
        )
        if result.returncode == 0:
            logger.info("Docker image built successfully")
            return {"success": True}
        else:
            error = result.stderr[-500:] if result.stderr else "Build failed"
            logger.error("Docker build failed: %s", error)
            return {"success": False, "error": error}
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "Docker build timed out (600s)"}
    except Exception as e:
        return {"success": False, "error": str(e)}


def ensure_image() -> bool:
    """Ensure the Docker image exists, building if necessary.

    Returns True if image is ready, False if build failed.
    """
    if _image_exists():
        return True
    logger.info("Docker image not found, building...")
    result = build_image()
    return result["success"]


# Standalone sidecar program mounted read-only into the egress containers.
_SIDECAR_SCRIPT = Path(__file__).with_name("net_sidecar.py")


def _docker(*args: str, timeout: float = 60.0) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], capture_output=True, text=True,
                          timeout=timeout, encoding="utf-8", errors="replace")


class EgressSidecar:
    """Handle for one running sidecar: network name, container name, env."""

    def __init__(self, network: str, name: str, env: Dict[str, str]):
        self.network = network
        self.name = name
        self.env = env


def _egress_name(prefix: str, limit: int = 40) -> str:
    """Docker-safe short name that stays unique when truncated.

    The tail of a prefix usually carries the per-run token, so cutting at a
    fixed length silently collapsed every run onto one container/network
    name (consecutive runs then fought over the same sidecar). Keep the head
    readable and append a hash of the full prefix instead.
    """
    safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", prefix)
    if len(safe) <= limit:
        return safe
    # Hash the raw prefix: sanitizing can map distinct prefixes onto the same
    # safe string, and the name must stay unique across runs.
    digest = hashlib.sha1(prefix.encode("utf-8")).hexdigest()[:8]
    return f"{safe[:limit - 9]}_{digest}"


@contextlib.contextmanager
def egress_sidecar(prefix: str, *, image: str, sidecar_args: List[str],
                   env: Dict[str, str] | None = None):
    """Internal Docker network plus one egress sidecar, cleaned up after.

    The sidecar is attached to the default bridge (real egress) and to a new
    ``--internal`` network. The benchmark container runs only on the internal
    network, so its sole route out is the sidecar - an HTTP proxy that rejects
    non-public addresses, or a TCP forwarder to one fixed model endpoint.
    """
    safe = _egress_name(prefix)
    network = f"benchmax_{safe}_net"
    sidecar = f"benchmax_{safe}_sidecar"
    network_created = sidecar_created = False
    try:
        r = _docker("network", "create", "--internal", network)
        if r.returncode != 0 and "already exists" in (r.stderr or "").lower():
            # Leftover from a crashed prior run (the same fixed name is
            # reused): drop it and recreate rather than failing every sample.
            _docker("network", "rm", network)
            r = _docker("network", "create", "--internal", network)
        if r.returncode != 0:
            raise RuntimeError(f"docker network create failed: {(r.stderr or '').strip()[:300]}")
        network_created = True
        r = _docker(
            "run", "-d", "--rm", "--name", sidecar,
            # Only the sidecar gets a route to the host; the benchmark
            # container never does. The proxy needs no writes/caps/files:
            # confine it like the benchmark containers (read-only rootfs,
            # dropped caps, memory/pid caps) despite its LAN route.
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--read-only", "--tmpfs", "/tmp:rw,nosuid,size=16m",
            "--memory", "256m", "--memory-swap", "256m", "--pids-limit", "128",
            "--add-host", "host.docker.internal:host-gateway",
            "-v", f"{_SIDECAR_SCRIPT}:/sidecar.py:ro",
            image, "python", "/sidecar.py", *sidecar_args,
        )
        if r.returncode != 0:
            raise RuntimeError(f"egress sidecar failed to start: {(r.stderr or '').strip()[:300]}")
        sidecar_created = True
        r = _docker("network", "connect", network, sidecar)
        if r.returncode != 0:
            raise RuntimeError(f"docker network connect failed: {(r.stderr or '').strip()[:300]}")
        _wait_sidecar_ready(sidecar)
        yield EgressSidecar(network, sidecar, dict(env or {}))
    finally:
        if sidecar_created:
            try:
                _docker("rm", "-f", sidecar)
            except Exception:
                logger.debug("egress sidecar removal failed", exc_info=True)
        if network_created:
            try:
                _docker("network", "rm", network)
            except Exception:
                logger.debug("egress network removal failed", exc_info=True)


def _wait_sidecar_ready(name: str, timeout: float = 20.0) -> None:
    """Wait until the sidecar prints READY (it binds before serving)."""
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        r = _docker("logs", name)
        last = (r.stdout or "") + (r.stderr or "")
        if "READY" in last:
            return
        time.sleep(0.25)
    raise RuntimeError(f"egress sidecar {name} did not become ready: {last[-300:]}")


def _build_docker_cmd(
    tmpdir: str,
    block_network: bool = True,
    memory: str = "512m",
    container_name: str = "",
    pids_limit: str = "256",
    extra_hosts: List[str] | None = None,
    extra_env: Dict[str, str] | None = None,
    network: str | None = None,
) -> List[str]:
    """Build a docker run command with standard security hardening."""
    # The sandbox runs as appuser (uid 1000), but the host temp dir comes from
    # mkdtemp (0700, owned by the runner user). On POSIX the container cannot
    # even traverse /workspace to read the config or write the result. Widen
    # only this ephemeral per-run directory; Windows has no POSIX mode bits.
    if os.name != "nt":
        try:
            os.chmod(tmpdir, 0o777)
        except OSError:
            pass
    cmd = [
        "docker", "run", "--rm", "-i",  # -i: the nonce arrives on stdin
        "-v", f"{tmpdir}:/workspace",
        "-w", "/workspace",
        "--network", network or ("none" if block_network else "bridge"),
        "--memory", memory,
        "--memory-swap", memory,
        "--cpus", "2",
        "--pids-limit", pids_limit,
        # Per-file size cap (defense-in-depth; the host-side workspace-size
        # watchdog in run_in_container bounds the aggregate).
        "--ulimit", "fsize=1073741824:1073741824",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--read-only", "--tmpfs", "/tmp:rw,nosuid,size=64m",
        "--init",
    ]
    for host in (extra_hosts or []):
        cmd.extend(["--add-host", host])
    for key, value in (extra_env or {}).items():
        cmd.extend(["-e", f"{key}={value}"])
    if container_name:
        cmd.extend(["--name", container_name])
    cmd.extend([
        IMAGE_NAME,
        # Trusted supervisor, not the executor: it writes the authenticated
        # result after the executor finishes in a child process.
        "python", CONTAINER_SUPERVISOR,
        "/workspace/_docker_config.json", "/workspace/_docker_result.json",
    ])
    return cmd


def _container_name_for_tmpdir(tmpdir: str) -> str:
    """Generate a deterministic container name from tmpdir path."""
    return f"benchmax_{os.path.basename(tmpdir)}"


# Aggregate cap for the host bind-mounted /workspace: graded code runs with
# /workspace writable, so without a bound it could fill the host disk during
# the run (cleanup only happens afterwards). Enforced host-side by polling
# the temp dir and killing the container — portable across storage drivers,
# unlike --storage-opt size (overlay2-only).
_WORKSPACE_MAX_BYTES = 2 * 1024 * 1024 * 1024


def _workspace_size_bytes(root: str, entry_cap: int = 50000) -> int:
    """Total size of regular files under root (best-effort, entry-capped)."""
    total = 0
    seen = 0
    stack = [root]
    while stack and seen < entry_cap:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            seen += 1
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
            if seen >= entry_cap:
                break
    return total


def run_in_container(
    config: Dict[str, Any],
    tmpdir: str,
    timeout: float = 30.0,
    block_network: bool = True,
    meta_out: Dict[str, Any] | None = None,
) -> List[Any]:
    """Run a code execution config inside a Docker container.

    Args:
        config: Dict with 'func' key (humaneval/bigcodebench/livecodebench/aider/cruxeval)
                plus function-specific args.
        tmpdir: Host directory to mount at /workspace inside container.
        timeout: Max seconds to wait for container.
        block_network: If True, disables container network access.

    Returns:
        List of result dicts (same format as multiprocessing.Manager.list()).
    """
    if not ensure_image():
        raise RuntimeError(
            "Docker image not available — build with: "
            "docker build -t benchmax-sandbox -f backend/docker/Dockerfile ."
        )

    config_path = os.path.join(tmpdir, "_docker_config.json")
    output_path = os.path.join(tmpdir, "_docker_result.json")

    with open(config_path, "w") as f:
        json.dump(config, f)

    nonce = new_result_nonce()
    name = _container_name_for_tmpdir(tmpdir)
    memory = "1g" if not block_network else "512m"
    # BigCodeBench mirrors the official writable test environment; HOME=/tmp
    # lets libraries that lazily write to ~ (e.g. nltk data) succeed on the
    # read-only root filesystem.
    extra_env = {"HOME": "/tmp"} if config.get("func") == "bigcodebench" else None

    t0 = time.monotonic()
    meta: Dict[str, Any] = meta_out if meta_out is not None else {}
    meta.update({"image": IMAGE_NAME, "func": config.get("func"),
                 "network_blocked": bool(block_network),
                 "network_mode": "none" if block_network else "bridge",
                 "exit_code": None, "elapsed_s": None, "stderr_tail": ""})

    def _with_meta(value: List[Any], *, elapsed: float | None = None,
                   stderr: str = "", exit_code: int | None = None) -> List[Any]:
        meta.update({"elapsed_s": round(elapsed, 3) if elapsed is not None else None,
                     "stderr_tail": stderr[-500:], "exit_code": exit_code})
        return value

    try:
        # Network policy: `--network none` by default. When a benchmark needs
        # real egress, the container still gets no route to the host/LAN - it
        # runs on an internal network whose only exit is a filtering proxy
        # (public addresses only).
        if block_network:
            egress_ctx = contextlib.nullcontext(None)
        else:
            egress_ctx = egress_sidecar(
                f"egress_{name}", image=IMAGE_NAME,
                sidecar_args=["http-proxy", "--port", "8888"])
        with egress_ctx as sidecar:
            if sidecar is not None:
                proxy = f"http://{sidecar.name}:8888"
                extra_env = {
                    **(extra_env or {}),
                    "HTTP_PROXY": proxy, "HTTPS_PROXY": proxy,
                    "ALL_PROXY": proxy, "NO_PROXY": "",
                    "http_proxy": proxy, "https_proxy": proxy,
                    "all_proxy": proxy, "no_proxy": "",
                }
                meta["network_mode"] = "filtered-egress"
            cmd = _build_docker_cmd(
                tmpdir, block_network, memory, name, extra_env=extra_env,
                network=sidecar.network if sidecar else None)
            # Watchdog thread: subprocess.run blocks here, so a daemon thread
            # polls the bind-mounted workspace and kills the container if
            # graded code grows it past the cap (disk-fill guard).
            _ws_stop = threading.Event()
            _ws_exceeded = threading.Event()

            def _ws_watch() -> None:
                while not _ws_stop.wait(0.5):
                    if _workspace_size_bytes(tmpdir) > _WORKSPACE_MAX_BYTES:
                        _ws_exceeded.set()
                        _kill_container(name)
                        return

            _ws_thread = threading.Thread(target=_ws_watch, daemon=True)
            _ws_thread.start()
            try:
                result = subprocess.run(
                    cmd, capture_output=True, text=True,
                    timeout=timeout + 10,
                    encoding="utf-8", errors="replace",
                    input=nonce,  # per-sample secret for the result MAC
                )
            except subprocess.TimeoutExpired:
                # Kill before the egress context tears the network down: an
                # attached container would make `docker network rm` fail.
                _kill_container(name)
                raise
            finally:
                _ws_stop.set()
                _ws_thread.join(timeout=2)
            if _ws_exceeded.is_set():
                elapsed = time.monotonic() - t0
                logger.warning(
                    "Workspace size limit (%d bytes) exceeded — container %s killed",
                    _WORKSPACE_MAX_BYTES, name)
                return _with_meta(
                    [f"failed: workspace size limit ({_WORKSPACE_MAX_BYTES // (1024 * 1024)} MB) exceeded"],
                    elapsed=elapsed, stderr=result.stderr or "",
                    exit_code=result.returncode)
        elapsed = time.monotonic() - t0

        if os.path.exists(output_path):
            try:
                result_list = trusted_result(
                    output_path, nonce, config.get("func"), result.returncode)
            except ValueError as e:
                return _with_meta([f"failed: invalid container result: {e}"],
                                  elapsed=elapsed, stderr=result.stderr or "",
                                  exit_code=result.returncode)
            first = result_list[0] if isinstance(result_list, list) and result_list else None
            logger.debug("Docker finished: elapsed=%.2fs status=%s", elapsed,
                         first if isinstance(first, str) else "complex")
            return _with_meta(result_list, elapsed=elapsed, exit_code=result.returncode)

        stderr = result.stderr or ""
        if "timed out" in stderr.lower() or result.returncode == 124:
            return _with_meta(["timed out"], elapsed=elapsed, stderr=stderr,
                              exit_code=result.returncode)

        if result.returncode != 0:
            if _looks_like_engine_loss(stderr):
                # Infrastructure loss, not a wrong answer: safe_executor maps
                # this to SandboxUnavailableError (skip), never correct=False.
                raise DockerEngineLost(
                    f"Docker daemon unavailable mid-command "
                    f"(exit {result.returncode}): {stderr[:300]}")
            return _with_meta(
                [f"failed: Docker exited with code {result.returncode}: {stderr[:300]}"],
                elapsed=elapsed, stderr=stderr, exit_code=result.returncode)

        return _with_meta(["failed: Docker produced no output"], elapsed=elapsed,
                          stderr=stderr, exit_code=result.returncode)

    except subprocess.TimeoutExpired:
        elapsed = time.monotonic() - t0
        logger.warning("Docker container timed out after %.1fs", elapsed)
        _kill_container(name)
        return _with_meta(["timed out" + _engine_wedge_suffix()], elapsed=elapsed)
    except DockerEngineLost:
        raise
    except Exception as e:
        logger.warning("Docker execution failed: %s", e)
        return _with_meta([f"failed: {e}"])


# Sections of a Cargo.toml that pull crates from crates.io at build/test time.
_CARGO_NET_SECTIONS = ("[dependencies]", "[dev-dependencies]", "[build-dependencies]")
# Keys inside those sections that are NOT crate names (metadata a naive parser
# would mistake for a dependency). Conservative — anything else counts as a
# dependency and keeps the sample on the network.
_CARGO_NON_CRATE_KEYS = frozenset({
    "package", "version", "edition", "rust-version", "description", "authors",
    "license", "repository", "homepage", "documentation", "keywords",
    "categories", "exclude", "include", "default-features", "features",
    "workspace", "target", "build", "links", "autotests", "autobenches",
    "readme", "publish", "badges", "path", "git", "branch", "tag", "rev",
    "registry", "optional", "target-features", "inherits",
})


def _cargo_toml_has_external_crates(cargo_toml: str) -> bool:
    """True when a Cargo.toml's [*-dependencies] sections declare at least one
    crate that is not on disk — i.e. cargo must hit crates.io during the run."""
    for section in _CARGO_NET_SECTIONS:
        start = cargo_toml.find(section)
        if start == -1:
            continue
        rest = cargo_toml[start + len(section):]
        end = rest.find("\n[")
        body = rest if end == -1 else rest[:end]
        for raw_line in body.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            key = line.split("=")[0].strip().lower()
            if key and key not in _CARGO_NON_CRATE_KEYS and not key.startswith((".", "[")):
                return True
    return False


def aider_sample_needs_network(sample: Dict[str, Any]) -> bool:
    """True when the sample's bundled manifests require crates.io at grade time.

    Only Rust samples with external crates (gigasecond→time, grep→anyhow,
    simple-cipher→rand) are affected; every Go module is stdlib-only and
    JS/Java deps are preinstalled in the sandbox image. The predicate now
    selects the samples that get the filtered egress proxy (public addresses
    only - never the host or LAN); everything else runs --network none.
    """
    extra_files = sample.get("extra_files") if isinstance(sample, dict) else None
    if not isinstance(extra_files, dict):
        return False
    return any(
        _cargo_toml_has_external_crates(str(body))
        for rel_path, body in extra_files.items()
        if str(rel_path).lower().endswith("cargo.toml")
    )


def proxy_env(proxy_url: str, extra: Dict[str, str] | None = None) -> Dict[str, str]:
    """Environment that routes HTTP(S) clients through the filtering proxy.

    Covers requests/urllib (both cases), cargo, npm and git. Gradle ignores
    proxy env vars, so callers that run Gradle add the -D properties themselves.
    """
    env = {
        "HTTP_PROXY": proxy_url, "HTTPS_PROXY": proxy_url,
        "ALL_PROXY": proxy_url, "NO_PROXY": "",
        "http_proxy": proxy_url, "https_proxy": proxy_url,
        "all_proxy": proxy_url, "no_proxy": "",
        "CARGO_HTTP_PROXY": proxy_url,
        "npm_config_proxy": proxy_url, "npm_config_https_proxy": proxy_url,
    }
    env.update(extra or {})
    return env


def run_aider_in_container(
    sample: Dict[str, Any],
    edited_code: str,
    tmpdir: str,
    timeout: float = 300.0,
    meta_out: Dict[str, Any] | None = None,
    allow_network: bool = False,
) -> Dict[str, Any]:
    """Run Aider Polyglot test inside a Docker container.

    Grading runs with `--network none` unless the sample's own manifest needs
    crates.io (``allow_network``, decided by ``aider_sample_needs_network``).
    Even then the container gets no route to the host or LAN: it runs on an
    internal Docker network whose only exit is a filtering proxy that allows
    public addresses only (loopback/private/metadata are rejected).
    """
    config = {
        "func": "aider",
        "sample": sample,
        "edited_code": edited_code,
        "tmpdir": "/workspace",
    }

    if not ensure_image():
        raise RuntimeError("Docker image not available")

    config_path = os.path.join(tmpdir, "_docker_config.json")
    output_path = os.path.join(tmpdir, "_docker_result.json")

    with open(config_path, "w") as f:
        json.dump(config, f)

    nonce = new_result_nonce()
    name = _container_name_for_tmpdir(tmpdir)
    # 2 GB, not the 512 MB default: the C++ Catch2 single-header compile (and
    # some Rust/Java builds) needs well over 512 MB and was OOM-killed, which
    # failed correct solutions. Verified: a correct C++ sample is killed at
    # 512m and passes at 2g.
    t0 = time.monotonic()
    meta: Dict[str, Any] = meta_out if meta_out is not None else {}
    meta.update({"image": IMAGE_NAME, "func": "aider", "exit_code": None,
                 "elapsed_s": None, "stderr_tail": "",
                 "network_blocked": not allow_network,
                 "network_mode": "filtered-egress" if allow_network else "none"})

    def _with_meta(value: Dict[str, Any], *, elapsed: float | None = None,
                   stderr: str = "", exit_code: int | None = None) -> Dict[str, Any]:
        meta.update({"elapsed_s": round(elapsed, 3) if elapsed is not None else None,
                     "stderr_tail": stderr[-500:], "exit_code": exit_code})
        return value

    try:
        if allow_network:
            egress_ctx = egress_sidecar(
                f"aider_egress_{name}", image=IMAGE_NAME,
                sidecar_args=["http-proxy", "--port", "8888"])
        else:
            egress_ctx = contextlib.nullcontext(None)
        with egress_ctx as sidecar:
            extra_env = None
            if sidecar is not None:
                extra_env = proxy_env(f"http://{sidecar.name}:8888")
                # The image's CARGO_HOME/HOME are read-only for the unprivileged
                # sandbox user; cargo must write its registry cache somewhere.
                extra_env.update({"CARGO_HOME": "/tmp/cargo", "HOME": "/tmp"})
            cmd = _build_docker_cmd(
                tmpdir, block_network=not allow_network, memory="2g",
                container_name=name, extra_env=extra_env,
                network=sidecar.network if sidecar else None,
            )
            try:
                result = subprocess.run(
                    cmd, capture_output=True, text=True,
                    timeout=timeout + 30,
                    encoding="utf-8", errors="replace",
                    input=nonce,  # per-sample secret for the result MAC
                )
            except subprocess.TimeoutExpired:
                _kill_container(name)
                raise
        elapsed = time.monotonic() - t0

        if os.path.exists(output_path):
            try:
                result_data = trusted_result(
                    output_path, nonce, config.get("func"), result.returncode)
            except ValueError as e:
                return _with_meta({"success": False, "stdout": "", "stderr": "",
                                   "error": f"Invalid container result: {e}"},
                                  elapsed=elapsed, stderr=result.stderr or "",
                                  exit_code=result.returncode)
            logger.debug("Aider Docker finished: elapsed=%.2fs", elapsed)
            # Container may return a dict or a single-element list (backward compat)
            if isinstance(result_data, dict):
                return _with_meta(result_data, elapsed=elapsed, exit_code=result.returncode)
            if isinstance(result_data, list) and result_data and isinstance(result_data[0], dict):
                return _with_meta(result_data[0], elapsed=elapsed,
                                  exit_code=result.returncode)
            return _with_meta({"success": False, "stdout": "", "stderr": "",
                               "error": f"Unexpected result: {result_data}"},
                              elapsed=elapsed, exit_code=result.returncode)

        stderr = result.stderr or ""
        if result.returncode != 0:
            return _with_meta({"success": False, "stdout": "", "stderr": stderr[:2000],
                               "error": f"Docker exited with code {result.returncode}"},
                              elapsed=elapsed, stderr=stderr, exit_code=result.returncode)

        return _with_meta({"success": False, "stdout": "", "stderr": "",
                           "error": "Docker produced no output"},
                          elapsed=elapsed, stderr=stderr, exit_code=result.returncode)

    except subprocess.TimeoutExpired:
        _kill_container(name)
        return _with_meta({"success": False, "stdout": "", "stderr": "",
                           "error": f"Aider Docker timed out ({timeout}s){_engine_wedge_suffix()}"})
    except Exception as e:
        return _with_meta({"success": False, "stdout": "", "stderr": "", "error": str(e)})


def _kill_container(name: str):
    """Best-effort kill of a named container."""
    try:
        subprocess.run(
            ["docker", "kill", name],
            capture_output=True, timeout=5,
        )
    except Exception:
        pass


def cleanup():
    """Remove the Docker image. Called on project cleanup."""
    try:
        subprocess.run(
            ["docker", "rmi", "-f", IMAGE_NAME],
            capture_output=True, timeout=30,
        )
    except Exception:
        pass
