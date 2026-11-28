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

import logging
import os
import json
import secrets
import shutil
import tempfile
import threading
from typing import Dict, Any

from backend.config import SANDBOX_USE_DOCKER

logger = logging.getLogger(__name__)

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
        _docker_available as docker_daemon_running,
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


def _run_child_in_sandbox(target_func, args, timeout, block_network,
                          extra_volumes=None):
    """Common pattern: create tmpdir in parent, run child, clean up in parent.

    Docker-only: all code execution runs in the benchmax-sandbox container.
    If Docker is unavailable or the daemon is not running, the benchmark fails
    with a clear error.
    """
    tmpdir = tempfile.mkdtemp(prefix=f"bm_{secrets.token_hex(4)}_")

    if not (SANDBOX_USE_DOCKER and DOCKER_AVAILABLE):
        _cleanup_dir(tmpdir)
        raise RuntimeError(
            "Docker is required for code execution but SANDBOX_USE_DOCKER is disabled "
            "or Docker is not installed. Enable Docker or set SANDBOX_USE_DOCKER=True in config.py."
        )

    if not docker_daemon_running():
        _cleanup_dir(tmpdir)
        raise RuntimeError(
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
        "_unsafe_execute_scicode": "scicode",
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
    elif executor_name == "scicode":
        problem_id, dependencies, steps, step_timeout = args
        config.update({
            "problem_id": problem_id,
            "dependencies": dependencies,
            "steps": steps,
            # The host H5 directory is mounted read-only at /data by _run_child_in_sandbox
            "h5_path": "/data/scicode_test_data.h5",
            "step_timeout": step_timeout,
        })

    meta: Dict[str, Any] = {}
    _sandbox_meta_local.meta = {}  # never let a failed check leave stale metadata
    try:
        result = run_in_container(config, tmpdir, timeout, block_network,
                                  extra_volumes=extra_volumes, meta_out=meta)
        return result
    except Exception as e:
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


def _unsafe_execute_scicode(*args):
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


def check_correctness_scicode(problem_id, dependencies, steps, h5_path,
                              step_timeout=60.0) -> Dict[str, Any]:
    """Grade every sub-step of one SciCode problem in the sandbox image.

    ``steps`` is a list of ``{step_id, code, test_cases}`` dicts where ``code``
    is the code accumulated THROUGH that step (step k carries steps 1..k).
    Steps with empty ``test_cases`` are reported as skipped. The H5 file's
    directory is mounted read-only at /data inside the container.
    """
    h5_dir = os.path.dirname(os.path.abspath(h5_path))
    if not os.path.isfile(h5_path):
        raise RuntimeError(
            f"SciCode numeric test data not found at {h5_path}. "
            "Run 'scripts/fetch_scicode.py' to download it, or place test_data.h5 there."
        )
    if os.path.basename(os.path.abspath(h5_path)) != "scicode_test_data.h5":
        # The container path is hardcoded to /data/scicode_test_data.h5
        # (container_runner.py) — a differently-named H5 would mount fine and
        # then fail obscurely with an h5py file-not-found inside the container.
        raise RuntimeError(
            f"SciCode H5 must be named 'scicode_test_data.h5' (mounted at "
            f"/data/scicode_test_data.h5 in the sandbox); got {h5_path!r}."
        )
    outer_timeout = step_timeout * (len(steps) + 2) + 60
    result = _run_child_in_sandbox(
        _unsafe_execute_scicode,
        (problem_id, dependencies, steps, step_timeout),
        outer_timeout, True,
        extra_volumes=[f"{h5_dir}:/data:ro"],
    )
    if not result:
        return {"steps": [{"step_id": s.get("step_id"), "passed": False, "error": "timed out"} for s in steps],
                "sandbox": _sandbox_meta()}
    payload = result[0] if isinstance(result[0], dict) else {}
    return {"steps": payload.get("steps", [{"step_id": s.get("step_id"), "passed": False,
                                            "error": str(result[0])} for s in steps]),
            "sandbox": _sandbox_meta()}


def check_correctness_aider(sample, edited_code, timeout=300) -> Dict[str, Any]:
    """Run an Aider Polyglot sample's tests in the sandbox container.

    Docker-only: all code execution runs in the benchmax-sandbox container.
    If Docker is unavailable or the daemon is not running, the benchmark fails
    with a clear error.
    """
    tmpdir = tempfile.mkdtemp(prefix=f"bm_aider_{secrets.token_hex(4)}_")

    if not (SANDBOX_USE_DOCKER and DOCKER_AVAILABLE):
        _cleanup_dir(tmpdir)
        raise RuntimeError(
            "Docker is required for Aider Polyglot but SANDBOX_USE_DOCKER is disabled "
            "or Docker is not installed. Enable Docker or set SANDBOX_USE_DOCKER=True in config.py."
        )

    if not docker_daemon_running():
        _cleanup_dir(tmpdir)
        raise RuntimeError(
            "Docker daemon is not running. Start Docker Desktop or the Docker Engine "
            "before running Aider Polyglot."
        )

    meta: Dict[str, Any] = {}
    try:
        result = run_aider_in_container(sample, edited_code, tmpdir, timeout, meta_out=meta)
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
