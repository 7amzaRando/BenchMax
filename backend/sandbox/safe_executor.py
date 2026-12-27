"""Safe code execution sandbox for benchmarks.

Docker-only: all LLM-generated code runs inside the benchmax-sandbox
container (--cap-drop ALL, --network none, no-new-privileges). There is
no host fallback — if Docker is unavailable or the daemon is not running,
the benchmark fails with a clear RuntimeError. The in-container executor
(import hooks, stdio shims, per-language runners) lives in
backend/sandbox/container_runner.py, which is baked into the image; this
module only maps a check to a container job, creates the parent-owned
tmpdir, and cleans it up afterwards.

Temp directories are always created in the PARENT process and cleaned up
in the parent's finally block, guaranteeing deletion even when the child
is killed via TerminateProcess.
"""

import base64
import json
import logging
import os
import pickle
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Dict, Any

from backend.config import SANDBOX_USE_DOCKER

logger = logging.getLogger(__name__)


class SandboxUnavailableError(RuntimeError):
    """Docker/sandbox infrastructure is unavailable.

    Only this error means a sample should be SKIPPED. Any other RuntimeError
    from the sandbox is a grading/execution failure and must count as an
    incorrect sample, never be excluded from the accuracy denominator.
    """

# Last sandbox execution's metadata, threaded through to the benchmark's
# scoring_details without changing every exported check_*() signature.
_sandbox_meta_local = threading.local()


def _sandbox_meta() -> Dict[str, Any]:
    meta = getattr(_sandbox_meta_local, "meta", None) or {}
    _sandbox_meta_local.meta = {}  # consume once
    return meta


# Docker executor (cross-platform)
try:
    from backend.sandbox.docker_executor import (
        run_in_container,
        run_aider_in_container,
        aider_sample_needs_network,
        ensure_image,
        _build_docker_cmd,
        _kill_container,
        _engine_wedge_suffix,
        # Cached probe: `docker info` can take tens of seconds on a wedged
        # host, and this is checked per sample (4 call sites).
        is_docker_available_cached as docker_daemon_running,
        trusted_result,
        new_result_nonce,
    )
    DOCKER_AVAILABLE = True
except ImportError:
    DOCKER_AVAILABLE = False
    logger.debug("Docker executor not available")


def _cleanup_dir(path: str):
    """Best-effort directory cleanup. Retries once after a short delay for locked files."""
    if not path or not os.path.isdir(path):
        return
    for attempt in range(2):
        try:
            shutil.rmtree(path)
            return
        except PermissionError:
            if attempt == 0:
                import time
                time.sleep(0.5)
            else:
                logger.warning("Could not delete temp dir %s (locked files)", path)
        except Exception as e:
            logger.debug("Unexpected error cleaning up temp dir %s: %s", path, e)
            return


def _run_child_in_sandbox(target_func, args, timeout, block_network):
    """Common pattern: create tmpdir in parent, run child, clean up in parent.

    Docker-only: all code execution runs in the benchmax-sandbox container.
    If Docker is unavailable or the daemon is not running, the benchmark fails
    with a clear error.
    """
    tmpdir = tempfile.mkdtemp(prefix=f"bm_{secrets.token_hex(4)}_")

    if not (SANDBOX_USE_DOCKER and DOCKER_AVAILABLE):
        _cleanup_dir(tmpdir)
        raise SandboxUnavailableError(
            "Docker is required for code execution but SANDBOX_USE_DOCKER is disabled "
            "or Docker is not installed. Enable Docker or set SANDBOX_USE_DOCKER=True in config.py."
        )

    if not docker_daemon_running():
        _cleanup_dir(tmpdir)
        raise SandboxUnavailableError(
            "Docker daemon is not running. Start Docker Desktop or the Docker Engine "
            "before running code-execution benchmarks (HumanEval, BigCodeBench, LiveCodeBench)."
        )

    # Map target_func to container executor name
    func_name = target_func.__name__
    func_to_executor = {
        "_unsafe_execute_humaneval": "humaneval",
        "_unsafe_execute_bigcodebench": "bigcodebench",
        "_unsafe_execute_livecodebench": "livecodebench",
        "_unsafe_execute_cruxeval": "cruxeval",
    }
    executor_name = func_to_executor.get(func_name)
    if not executor_name:
        _cleanup_dir(tmpdir)
        raise RuntimeError(f"No Docker executor mapped for function: {func_name}")

    config = {"func": executor_name, "tmpdir": "/workspace"}
    # Add function-specific args
    if executor_name == "humaneval":
        entry_point, prompt, completion, test_suite, exec_timeout = args
        config.update({
            "entry_point": entry_point, "prompt": prompt,
            "completion": completion, "test_suite": test_suite,
            "timeout": exec_timeout,
        })
    elif executor_name == "bigcodebench":
        code, test_code, exec_timeout = args
        config.update({"code": code, "test_code": test_code, "timeout": exec_timeout})
    elif executor_name == "livecodebench":
        code, input_output, exec_timeout = args
        config.update({"code": code, "input_output": input_output, "timeout": exec_timeout})
    elif executor_name == "cruxeval":
        code, crux_args, output, exec_timeout = args
        config.update({"code": code, "args": crux_args, "output": output, "timeout": exec_timeout})

    meta: Dict[str, Any] = {}
    _sandbox_meta_local.meta = {}  # never let a failed check leave stale metadata
    try:
        result = run_in_container(config, tmpdir, timeout, block_network, meta_out=meta)
        # Callers index/append a list; normalize any dict shape defensively.
        if isinstance(result, dict):
            result = [result]
        return result
    except Exception as e:
        msg = str(e)
        # Mid-run infrastructure loss (image/daemon/engine gone) still means
        # "never graded" → skip. Grading/result errors stay regular failures.
        if ("docker image not available" in msg.lower()
                or "daemon" in msg.lower()
                or "cannot start containers" in msg.lower()
                or "engine" in msg.lower()):
            raise SandboxUnavailableError(
                f"Docker execution failed for {executor_name}: {e}") from e
        raise RuntimeError(f"Docker execution failed for {executor_name}: {e}") from e
    finally:
        _sandbox_meta_local.meta = meta
        _cleanup_dir(tmpdir)


# Named executor keys for _run_child_in_sandbox. The functions are never
# executed on the host — only their __name__ selects the container job.
def _unsafe_execute_humaneval(*args):
    raise RuntimeError("Host execution removed — Docker-only (benchmax-sandbox).")


def _unsafe_execute_bigcodebench(*args):
    raise RuntimeError("Host execution removed — Docker-only (benchmax-sandbox).")


def _unsafe_execute_livecodebench(*args):
    raise RuntimeError("Host execution removed — Docker-only (benchmax-sandbox).")


def _unsafe_execute_cruxeval(*args):
    raise RuntimeError("Host execution removed — Docker-only (benchmax-sandbox).")


def check_correctness_humaneval(
    entry_point, prompt, completion, test_suite,
    timeout=10.0, block_network=True,
) -> Dict[str, Any]:
    result = _run_child_in_sandbox(
        _unsafe_execute_humaneval,
        (entry_point, prompt, completion, test_suite, timeout),
        timeout, block_network,
    )
    if not result:
        result.append("timed out")
    return {"passed": result[0] == "passed", "result": result[0],
            "sandbox": _sandbox_meta()}


def check_correctness_humaneval_plus(
    problem: Dict[str, Any],
    code: str,
    expected: Dict[str, Any],
    atol: float,
    fast_check: bool = True,
    suite_timeout: float = 62.0,
    min_time_limit: float = 4.0,
    gt_time_limit_factor: float = 4.0,
) -> Dict[str, Any]:
    """Grade one HumanEval+ sample with the vendored official EvalPlus scorer.

    Runs in ``benchmax-sandbox`` with a 4 GB memory cap — the official
    reliability guard sets RLIMIT_AS to 4 GB, so the default 512 MB container
    would make correct solutions fail spuriously. The expected outputs are
    pickled (not JSON-encoded) because official comparison requires exact
    type equality and JSON would turn tuples into lists.

    Returns ``{"base": (status, details), "plus": (...), "passed": bool,
    "error": str|None, "sandbox": meta}``. Raises RuntimeError if Docker or
    the rebuilt sandbox image is unavailable (benchmark marks the sample as
    skipped, never as a wrong answer).
    """
    if not (SANDBOX_USE_DOCKER and DOCKER_AVAILABLE):
        raise SandboxUnavailableError(
            "Docker is required for HumanEval+ grading but SANDBOX_USE_DOCKER is disabled "
            "or Docker is not installed."
        )
    if not docker_daemon_running():
        raise SandboxUnavailableError("Docker daemon is not running; HumanEval+ cannot be graded.")
    if not ensure_image():
        raise SandboxUnavailableError("benchmax-sandbox image is not available; rebuild with build.bat.")

    # Expected outputs are computed from trusted code on the host and may
    # contain tuples/dicts/floats — pickle preserves types exactly.
    expected_b64 = base64.b64encode(
        pickle.dumps(expected, protocol=4)
    ).decode("ascii")
    config = {
        "func": "humaneval_plus",
        "entry_point": problem["entry_point"],
        "code": code,
        "base_input": problem["base_input"],
        "plus_input": problem["plus_input"],
        "expected_b64": expected_b64,
        "atol": atol,
        "fast_check": bool(fast_check),
        "min_time_limit": float(min_time_limit),
        "gt_time_limit_factor": float(gt_time_limit_factor),
        "suite_timeout": float(suite_timeout),
    }

    tmpdir = tempfile.mkdtemp(prefix=f"bm_hevalplus_{secrets.token_hex(4)}_")
    name = _container_name_for_tmpdir(tmpdir)
    meta: Dict[str, Any] = {}
    _sandbox_meta_local.meta = {}  # never leak stale metadata from a failed check
    try:
        config_path = os.path.join(tmpdir, "_docker_config.json")
        output_path = os.path.join(tmpdir, "_docker_result.json")
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(config, f)

        nonce = new_result_nonce()
        cmd = _build_docker_cmd(
            tmpdir, block_network=True, memory="4g", container_name=name,
        )
        t0 = time.monotonic()
        meta.update({"image": "benchmax-sandbox", "func": "humaneval_plus",
                     "memory": "4g", "network_blocked": True,
                     "exit_code": None, "elapsed_s": None, "stderr_tail": ""})
        proc = subprocess.run(
            cmd, capture_output=True, text=True,
            timeout=float(suite_timeout) + 60.0,
            encoding="utf-8", errors="replace",
            input=nonce,  # per-sample secret for the result MAC
        )
        meta["elapsed_s"] = round(time.monotonic() - t0, 3)
        meta["exit_code"] = proc.returncode
        stderr = proc.stderr or ""
        meta["stderr_tail"] = stderr[-500:]

        if not os.path.exists(output_path):
            detail = stderr.strip()[:400]
            if "No module named" in detail or "Traceback" in detail:
                detail = (detail + " — rebuild the image with build.bat "
                          "(vendored EvalPlus files were added to it)")
            raise RuntimeError(f"HumanEval+ container produced no result: {detail or proc.returncode}")

        try:
            payload = trusted_result(
                output_path, nonce, "humaneval_plus", proc.returncode)
        except ValueError as e:
            raise RuntimeError(f"HumanEval+ container result rejected: {e}") from e
        if not isinstance(payload, list) or not payload:
            raise RuntimeError(f"HumanEval+ container returned an empty/invalid result: {payload!r}")
        entry = payload[0]
        if isinstance(entry, str):
            # Container-level failure string (timed out / could not start).
            return {"base": ("timed out" if entry == "timed out" else "failed", []),
                    "plus": ("timed out" if entry == "timed out" else "failed", []),
                    "passed": False, "error": entry[:500], "sandbox": meta}
        base = (entry.get("base") or {}).get("status", "failed"), [
            bool(x) for x in (entry.get("base") or {}).get("details", [])
        ]
        plus = (entry.get("plus") or {}).get("status", "failed"), [
            bool(x) for x in (entry.get("plus") or {}).get("details", [])
        ]
        return {"base": base, "plus": plus,
                "passed": base[0] == "pass" and plus[0] == "pass",
                "error": None, "sandbox": meta}
    except subprocess.TimeoutExpired:
        _kill_container(name)
        return {"base": ("timed out", []), "plus": ("timed out", []),
                "passed": False,
                "error": f"HumanEval+ container timed out{_engine_wedge_suffix()}",
                "sandbox": meta}
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"HumanEval+ Docker execution failed: {e}") from e
    finally:
        _sandbox_meta_local.meta = meta
        _cleanup_dir(tmpdir)


def _container_name_for_tmpdir(tmpdir: str) -> str:
    """Deterministic container name (mirrors docker_executor's helper)."""
    return f"benchmax_{os.path.basename(tmpdir)}"


def check_correctness_bigcodebench(
    code, test_code,
    timeout=10.0, block_network=True,
) -> Dict[str, Any]:
    result = _run_child_in_sandbox(
        _unsafe_execute_bigcodebench,
        (code, test_code, timeout),
        timeout, block_network,
    )
    if not result:
        result.append({"result": "timed out", "details": []})
    entry = result[0]
    # Docker may return a string result ("timed out" / "failed: ...")
    if isinstance(entry, str):
        return {"passed": False, "result": entry, "details": [], "sandbox": _sandbox_meta()}
    return {"passed": entry["result"] == "passed", "result": entry["result"],
            "details": entry["details"], "sandbox": _sandbox_meta()}


def check_correctness_livecodebench(
    code, input_output,
    timeout=10.0, block_network=True,
) -> Dict[str, Any]:
    try:
        n_tests = len(json.loads(input_output).get("inputs", []))
    except Exception:
        n_tests = 1
    # The inner SIGALRM arms per test case; the outer subprocess wall must
    # cover the whole sequential suite (dataset median is 43 cases) — otherwise
    # correct-but-unhurried solutions are killed wholesale at ~20s.
    outer_timeout = timeout * (n_tests + 1) + 15
    result = _run_child_in_sandbox(
        _unsafe_execute_livecodebench,
        (code, input_output, timeout),
        outer_timeout, block_network,
    )
    if not result:
        result.append("timed out")
    return {"passed": result[0] == "passed", "result": result[0],
            "sandbox": _sandbox_meta()}


def check_correctness_cruxeval(code, args, output, timeout=3.0) -> Dict[str, Any]:
    """CRUXEval input-generation check.

    ``args`` is the candidate argument-list string (e.g. ``'"ba", "nana"'``).
    The assertion runs inside the sandbox image — never on the host.

    Timeouts are belt-and-braces: an inner SIGALRM (~4s granularity, Linux
    containers) plus an outer subprocess kill at ``timeout + 5`` passed here
    (docker_executor adds another 10s of slack, ~``timeout + 15`` wall) with
    ``_kill_container`` fallback.
    """
    result = _run_child_in_sandbox(
        _unsafe_execute_cruxeval,
        (code, args, output, timeout),
        timeout + 5, True,
    )
    if not result:
        result.append("timed out")
    return {"passed": bool(result) and result[0] == "passed",
            "result": result[0] if result else "timed out",
            "sandbox": _sandbox_meta()}


def check_correctness_aider(sample, edited_code, timeout=300,
                            allow_network: bool = False) -> Dict[str, Any]:
    """Run an Aider Polyglot sample's tests in the sandbox container.

    Docker-only: all code execution runs in the benchmax-sandbox container.
    If Docker is unavailable or the daemon is not running, the benchmark fails
    with a clear error.

    ``allow_network`` is only for samples whose own manifest needs crates.io.
    It never grants a route to the host/LAN: the container runs on an internal
    Docker network behind a proxy that allows public addresses only. A caller
    that leaves it False on such a sample gets a clean ``network_dependency``
    skip instead of a cryptic cargo fetch failure.
    """
    if aider_sample_needs_network(sample) and not allow_network:
        logger.warning(
            "Aider %s: skipped - grading needs external crates but network "
            "was not allowed for this sample", sample.get("source_path", "?"),
        )
        return {
            "success": False, "stdout": "", "stderr": "",
            "error": ("Skipped: network_dependency - sample requires crates.io "
                      "but network was not allowed"),
            "skipped": True, "skip_reason": "network_dependency",
        }
    tmpdir = tempfile.mkdtemp(prefix=f"bm_aider_{secrets.token_hex(4)}_")

    if not (SANDBOX_USE_DOCKER and DOCKER_AVAILABLE):
        _cleanup_dir(tmpdir)
        raise SandboxUnavailableError(
            "Docker is required for Aider Polyglot but SANDBOX_USE_DOCKER is disabled "
            "or Docker is not installed. Enable Docker or set SANDBOX_USE_DOCKER=True in config.py."
        )

    if not docker_daemon_running():
        _cleanup_dir(tmpdir)
        raise SandboxUnavailableError(
            "Docker daemon is not running. Start Docker Desktop or the Docker Engine "
            "before running Aider Polyglot."
        )

    meta: Dict[str, Any] = {}
    try:
        result = run_aider_in_container(sample, edited_code, tmpdir, timeout,
                                        meta_out=meta, allow_network=allow_network)
        result["sandbox"] = dict(meta)
        return result
    except Exception as e:
        raise RuntimeError(f"Docker Aider execution failed: {e}") from e
    finally:
        _cleanup_dir(tmpdir)


def run_python_in_sandbox(code: str, timeout: float = 10.0) -> Dict[str, object]:
    """Run arbitrary Python in the benchmax-sandbox container and capture output.

    Unlike the check_correctness_* functions this does NOT raise when Docker is
    unavailable — it returns a dict with ok=False and a message, so agentic
    tools (e.g. GAIA's python tool) degrade gracefully instead of crashing the
    conversation loop. The sandbox is network-blocked with all capabilities
    dropped; the code is untrusted model output.
    """
    if not (SANDBOX_USE_DOCKER and DOCKER_AVAILABLE):
        return {"ok": False, "stdout": "",
                "stderr": "Docker sandbox unavailable (SANDBOX_USE_DOCKER=False or Docker not installed)",
                "exit_code": -1}
    if not docker_daemon_running():
        return {"ok": False, "stdout": "",
                "stderr": "Docker daemon not running — start Docker Desktop to use the python tool",
                "exit_code": -1}

    tmpdir = tempfile.mkdtemp(prefix=f"bm_py_{secrets.token_hex(4)}_")
    try:
        config = {"func": "python", "tmpdir": "/workspace",
                  "code": code, "timeout": float(timeout)}
        out = run_in_container(config, tmpdir, timeout, block_network=True)
        item = out[0] if isinstance(out, list) and out else {}
        if isinstance(item, str):
            # e.g. "timed out" / "failed: ..." strings from the container runner
            return {"ok": False, "stdout": "", "stderr": item, "exit_code": -1}
        if not isinstance(item, dict):
            return {"ok": False, "stdout": "",
                    "stderr": f"unexpected sandbox result: {item!r}",
                    "exit_code": -1}
        item.setdefault("stdout", "")
        item.setdefault("stderr", "")
        item.setdefault("exit_code", -1)
        item["ok"] = item.get("exit_code") == 0
        return item
    except Exception as e:
        return {"ok": False, "stdout": "", "stderr": f"sandbox error: {e}", "exit_code": -1}
    finally:
        _cleanup_dir(tmpdir)
