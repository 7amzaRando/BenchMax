"""Trusted result writer for the Docker sandbox.

Runs as the container entrypoint (``python /opt/benchmax/container_supervisor.py
<config> <result>``). It:

1. reads a per-sample nonce from stdin, then closes stdin and marks itself
   non-dumpable so the candidate process cannot read the nonce from memory,
   ``/proc/<pid>/environ``, argv or the mounted filesystem;
2. spawns the real executor in a CHILD process (``container_runner.py --exec``)
   with the config on the child's stdin and a dedicated verdict pipe;
3. authenticates the child's verdict with HMAC-SHA256(nonce) and writes the
   envelope ``{"v": 2, "body": <b64 payload>, "mac": <hex>}`` atomically.

The candidate code runs in the child. It shares the writable /workspace, so it
can still overwrite the result file or kill this supervisor (a DoS: the sample
then fails), but it cannot produce a valid MAC and therefore cannot forge a
pass. Stdlib only: this file is copied into the image and run by the image's
Python.
"""
import base64
import hashlib
import hmac
import json
import os
import subprocess
import sys

RUNNER = "/opt/benchmax/container_runner.py"
_MAX_VERDICT_BYTES = 2 * 1024 * 1024
_ENVELOPE_VERSION = 2


def _harden_process() -> None:
    """Mark this process non-dumpable (Linux PR_SET_DUMPABLE=0)."""
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE
    except Exception:
        pass  # best effort; the MAC is the real boundary


def _read_child_verdict(pipe_read_fd: int) -> dict:
    try:
        with os.fdopen(pipe_read_fd, "rb") as rf:
            raw = rf.read(_MAX_VERDICT_BYTES + 1)
    except OSError:
        return {}
    if len(raw) > _MAX_VERDICT_BYTES:
        return {}
    try:
        verdict = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {}
    return verdict if isinstance(verdict, dict) else {}


def main() -> None:
    config_path = sys.argv[1] if len(sys.argv) > 1 else "/workspace/_docker_config.json"
    result_path = sys.argv[2] if len(sys.argv) > 2 else "/workspace/_docker_result.json"

    nonce = sys.stdin.buffer.read(256).strip()
    try:
        sys.stdin.close()
    except Exception:
        pass
    _harden_process()

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = json.load(f)
    except Exception as exc:
        config = {}
        payload_result = [f"failed: supervisor could not read config: {exc}"]
        child_exit = None
    else:
        payload_result = None
        child_exit = None

    if payload_result is None:
        read_fd, write_fd = os.pipe()
        try:
            child = subprocess.Popen(
                [sys.executable, RUNNER, "--exec", str(write_fd)],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=None,
                pass_fds=(write_fd,),
            )
        finally:
            os.close(write_fd)
        try:
            child.stdin.write(json.dumps(config).encode("utf-8"))
            child.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        verdict = _read_child_verdict(read_fd)
        child_exit = child.wait()
        payload_result = verdict.get("result")
        if not isinstance(payload_result, list):
            payload_result = ["failed: supervisor received no verdict "
                              f"(child exit {child_exit})"]

    payload = {
        "v": _ENVELOPE_VERSION,
        "func": config.get("func"),
        "child_exit": child_exit,
        "result": payload_result,
    }
    body = json.dumps(payload, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    envelope = {
        "v": _ENVELOPE_VERSION,
        "body": base64.b64encode(body).decode("ascii"),
        "mac": hmac.new(nonce, body, hashlib.sha256).hexdigest(),
    }
    tmp_path = f"{result_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(envelope, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, result_path)
    os._exit(0)


if __name__ == "__main__":
    main()
