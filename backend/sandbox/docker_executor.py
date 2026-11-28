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

import json
import logging
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

IMAGE_NAME = "benchmax-sandbox"
DOCKERFILE_DIR = str(Path(__file__).parents[2] / "backend" / "docker")
CONTAINER_RUNNER = "/opt/benchmax/container_runner.py"


def _docker_available() -> bool:
    """Check if Docker CLI is available and daemon is running.

    ``docker info`` can hang past 10s when the host is busy (LM Studio +
    Docker Desktop + a large image), so a single 10s shot produces false
    negatives. 20s timeout + one retry before declaring the daemon down.
    """
    for _attempt in range(2):
        try:
            result = subprocess.run(
                ["docker", "info"],
                capture_output=True, timeout=20,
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
            ["docker", "run", "--rm", IMAGE_NAME, "echo", "ok"],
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


def _build_docker_cmd(
    tmpdir: str,
    block_network: bool = True,
    memory: str = "512m",
    container_name: str = "",
    pids_limit: str = "256",
    extra_volumes: List[str] | None = None,
    extra_hosts: List[str] | None = None,
) -> List[str]:
    """Build a docker run command with standard security hardening."""
    cmd = [
        "docker", "run", "--rm",
        "-v", f"{tmpdir}:/workspace",
        "-w", "/workspace",
        "--network", "none" if block_network else "bridge",
        "--memory", memory,
        "--memory-swap", memory,
        "--cpus", "2",
        "--pids-limit", pids_limit,
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--read-only", "--tmpfs", "/tmp:rw,nosuid,size=64m",
        "--init",
    ]
    for vol in (extra_volumes or []):
        cmd.extend(["-v", vol])
    for host in (extra_hosts or []):
        cmd.extend(["--add-host", host])
    if container_name:
        cmd.extend(["--name", container_name])
    cmd.extend([
        IMAGE_NAME,
        "python", CONTAINER_RUNNER,
        "/workspace/_docker_config.json", "/workspace/_docker_result.json",
    ])
    return cmd


def _container_name_for_tmpdir(tmpdir: str) -> str:
    """Generate a deterministic container name from tmpdir path."""
    return f"benchmax_{os.path.basename(tmpdir)}"


def run_in_container(
    config: Dict[str, Any],
    tmpdir: str,
    timeout: float = 30.0,
    block_network: bool = True,
    extra_volumes: List[str] | None = None,
    meta_out: Dict[str, Any] | None = None,
) -> List[Any]:
    """Run a code execution config inside a Docker container.

    Args:
        config: Dict with 'func' key (humaneval/bigcodebench/livecodebench/aider/cruxeval/scicode)
                plus function-specific args.
        tmpdir: Host directory to mount at /workspace inside container.
        timeout: Max seconds to wait for container.
        block_network: If True, disables container network access.
        extra_volumes: Optional list of extra volume mounts ("host:container[:ro]"),
                       e.g. the SciCode H5 directory mounted read-only at /data.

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

    name = _container_name_for_tmpdir(tmpdir)
    memory = "1g" if not block_network else "512m"
    cmd = _build_docker_cmd(tmpdir, block_network, memory, name, extra_volumes=extra_volumes)

    t0 = time.monotonic()
    meta: Dict[str, Any] = meta_out if meta_out is not None else {}
    meta.update({"image": IMAGE_NAME, "func": config.get("func"),
                 "network_blocked": bool(block_network),
                 "exit_code": None, "elapsed_s": None, "stderr_tail": ""})

    def _with_meta(value: List[Any], *, elapsed: float | None = None,
                   stderr: str = "", exit_code: int | None = None) -> List[Any]:
        meta.update({"elapsed_s": round(elapsed, 3) if elapsed is not None else None,
                     "stderr_tail": stderr[-500:], "exit_code": exit_code})
        return value

    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True,
            timeout=timeout + 10,
            encoding="utf-8", errors="replace",
        )
        elapsed = time.monotonic() - t0

        if os.path.exists(output_path):
            with open(output_path, "r") as f:
                result_list = json.load(f)
            first = result_list[0] if isinstance(result_list, list) and result_list else None
            logger.debug("Docker finished: elapsed=%.2fs status=%s", elapsed,
                         first if isinstance(first, str) else "complex")
            return _with_meta(result_list, elapsed=elapsed, exit_code=result.returncode)

        stderr = result.stderr or ""
        if "timed out" in stderr.lower() or result.returncode == 124:
            return _with_meta(["timed out"], elapsed=elapsed, stderr=stderr,
                              exit_code=result.returncode)

        if result.returncode != 0:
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
    """True when the sample's bundled manifests require the network at grade time.

    Only Rust samples with external crates (gigasecond→time, grep→anyhow,
    simple-cipher→rand) need crates.io; every Go module in the dataset is
    stdlib-only and JS/Java deps are preinstalled in the sandbox image. All
    other samples grade fully offline — no egress, no proxy, no exceptions.
    """
    extra_files = sample.get("extra_files") if isinstance(sample, dict) else None
    if not isinstance(extra_files, dict):
        return False
    return any(
        _cargo_toml_has_external_crates(str(body))
        for rel_path, body in extra_files.items()
        if str(rel_path).lower().endswith("cargo.toml")
    )


def run_aider_in_container(
    sample: Dict[str, Any],
    edited_code: str,
    tmpdir: str,
    timeout: float = 300.0,
    meta_out: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Run Aider Polyglot test inside a Docker container.

    Grading runs with NO network unless the sample's own bundled manifest requires
    crates.io at test time (3 of 225 Rust samples — see `aider_sample_needs_network`).
    Network-enabled samples additionally pin host.docker.internal to loopback so
    model-graded code cannot reach the host's LM Studio or other services through it.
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

    name = _container_name_for_tmpdir(tmpdir)
    # Offline by default: only the 3 Rust samples that must fetch crates from
    # crates.io get bridge networking (with host.docker.internal pinned to
    # loopback); everything else runs with --network none like every other
    # sandboxed benchmark.
    needs_network = aider_sample_needs_network(sample)
    cmd = _build_docker_cmd(
        tmpdir,
        block_network=not needs_network,
        memory="1g" if needs_network else "512m",
        container_name=name,
        extra_hosts=["host.docker.internal:127.0.0.1"] if needs_network else None,
    )

    t0 = time.monotonic()
    meta: Dict[str, Any] = meta_out if meta_out is not None else {}
    meta.update({"image": IMAGE_NAME, "func": "aider", "exit_code": None,
                 "elapsed_s": None, "stderr_tail": ""})

    def _with_meta(value: Dict[str, Any], *, elapsed: float | None = None,
                   stderr: str = "", exit_code: int | None = None) -> Dict[str, Any]:
        meta.update({"elapsed_s": round(elapsed, 3) if elapsed is not None else None,
                     "stderr_tail": stderr[-500:], "exit_code": exit_code})
        return value

    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True,
            timeout=timeout + 30,
            encoding="utf-8", errors="replace",
        )
        elapsed = time.monotonic() - t0

        if os.path.exists(output_path):
            with open(output_path, "r") as f:
                result_data = json.load(f)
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
