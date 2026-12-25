"""Per-exercise driver for the upstream Aider Polyglot harness.

Used by ``backend/benchmarks/aider_native.py``. Each sample is one Exercism
exercise: we copy it into a scratch workspace, then run upstream's own
``benchmark.py::run_test_real`` inside the ``benchmax-aider-bench`` container
against LM Studio. That reuses Aider's real coder, edit formats, solution-file
selection (``.meta/config.json``), retry-with-test-output loop and per-language
test commands, so the score matches a standalone Aider Polyglot run.

The container runs on an internal Docker network: a sidecar attached to both
that network and the default bridge forwards only to the configured model
endpoint, so the harness (and any model-authored code) cannot reach the host
or LAN. See docs/AIDER_NATIVE.md.
"""

from __future__ import annotations

import json
import logging
import secrets
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit, urlunsplit

from backend.config import ROOT
from backend.sandbox.safe_executor import SandboxUnavailableError

logger = logging.getLogger(__name__)

AIDER_NATIVE_IMAGE = "benchmax-aider-bench"
CHECKOUT_ROOT = ROOT / ".aider-bench"
POLYGLOT_DIR = CHECKOUT_ROOT / "polyglot-benchmark"
AIDER_DIR = CHECKOUT_ROOT / "aider"

LANGUAGES = ("cpp", "go", "java", "javascript", "python", "rust")
DEFAULT_MAX_TOKENS = 16384
DEFAULT_MEMORY = "12g"
DEFAULT_TIMEOUT = 1200.0
DEFAULT_BASE_URL = "http://127.0.0.1:1234/v1"

# Runs inside the container. Imports upstream's benchmark module and executes
# one exercise through its real run_test_real(), so grading is byte-for-byte
# upstream behaviour.
_DRIVER = r'''
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, "/aider/benchmark")
os.chdir("/aider/benchmark")
import benchmark  # noqa: E402
from aider import models as aider_models  # noqa: E402
from aider.coders import base_coder  # noqa: E402

testdir = Path(sys.argv[1])
model = sys.argv[2]
edit_format = sys.argv[3]
tries = int(sys.argv[4])
settings = sys.argv[5] or None
num_ctx = int(sys.argv[6]) or None
request_timeout = float(sys.argv[7]) if len(sys.argv) > 7 and sys.argv[7] else None

# run_test_real() bypasses benchmark.main(), which is the only place that
# registers a --read-model-settings YAML. Without this the aider/extra_params
# entry (max_tokens, temperature) is never loaded into MODEL_SETTINGS, so
# Model() merges nothing and neither value reaches the API request.
if settings and not aider_models.register_models([settings]):
    raise RuntimeError(f"model settings not loaded from {settings}")

# Aider's module-level request_timeout defaults to 600s; the BenchMax Run tab's
# Stream timeout is passed in as the per-request cap instead (upstream CLI
# exposes the same override as --timeout).
if request_timeout:
    aider_models.request_timeout = request_timeout

# Reasoning-token capture: upstream only aggregates completion_tokens, and
# LM Studio counts reasoning INSIDE completion_tokens. Every completion passes
# through calculate_and_show_tokens_and_cost with its usage object, so wrap it
# and sum completion_tokens_details.reasoning_tokens across the whole session
# (Aider retries create fresh Coder instances - the class-level patch persists).
_reasoning_total = {"n": 0}
_orig_calc = base_coder.Coder.calculate_and_show_tokens_and_cost


def _calc_with_reasoning(self, messages, completion=None):
    try:
        usage = getattr(completion, "usage", None)
        details = getattr(usage, "completion_tokens_details", None)
        rt = None
        if details is not None:
            rt = details.get("reasoning_tokens") if isinstance(details, dict) else getattr(details, "reasoning_tokens", None)
        if rt:
            _reasoning_total["n"] += int(rt)
    except Exception:
        pass
    return _orig_calc(self, messages, completion)


base_coder.Coder.calculate_and_show_tokens_and_cost = _calc_with_reasoning

res = benchmark.run_test_real(
    Path("/polyglot-benchmark"), testdir, model, edit_format, tries,
    False, False, False, "native", None, None, None,
    num_ctx=num_ctx, read_model_settings=settings,
)

# run_test_real already wrote .aider.results.json - merge the reasoning total
# in so the host-side runner can split thinking from answer tokens.
try:
    fname = testdir / ".aider.results.json"
    data = json.loads(fname.read_text())
    data["reasoning_tokens"] = _reasoning_total["n"]
    fname.write_text(json.dumps(data, indent=4))
    if isinstance(res, dict):
        res["reasoning_tokens"] = _reasoning_total["n"]
except Exception:
    pass
sys.stdout.write("NATIVE_RESULT " + json.dumps(res or {}) + "\n")
'''


def container_base_url(url: str) -> str:
    """Map a host loopback URL onto the host gateway used inside Docker.

    Kept for callers/tests that render a URL for a bridge container; the
    native runner itself now reaches the model through a sidecar on an
    internal network (see ``model_endpoint`` / ``sidecar_base_url``).
    """
    parts = urlsplit(url)
    if parts.hostname in ("127.0.0.1", "localhost", "::1"):
        netloc = parts.netloc.replace(parts.hostname, "host.docker.internal", 1)
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    return url


def model_endpoint(url: str) -> tuple[str, int]:
    """(host, port) the sidecar must forward to for this model URL.

    Loopback servers live on the host, which the sidecar reaches as
    host.docker.internal; any other host is used verbatim.
    """
    parts = urlsplit(url)
    host = parts.hostname or "127.0.0.1"
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if host in ("127.0.0.1", "localhost", "::1"):
        host = "host.docker.internal"
    return host, port


def sidecar_base_url(url: str, sidecar_name: str) -> str:
    """The same model URL, pointed at the internal-network sidecar."""
    parts = urlsplit(url)
    _, port = model_endpoint(url)
    return urlunsplit((parts.scheme, f"{sidecar_name}:{port}", parts.path,
                       parts.query, parts.fragment))


def aider_model_name(model_name: str) -> str:
    """Aider/litellm model string for LM Studio's OpenAI-compatible endpoint."""
    return model_name if model_name.startswith("openai/") else f"openai/{model_name}"


def image_available() -> bool:
    try:
        r = subprocess.run(["docker", "image", "inspect", AIDER_NATIVE_IMAGE],
                           capture_output=True, timeout=30)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def list_exercises(quick_test: bool = False) -> List[Dict[str, Any]]:
    """Enumerate the vendored polyglot exercises as benchmark samples."""
    if not POLYGLOT_DIR.is_dir():
        raise RuntimeError(
            f"Aider Polyglot (Native) exercises are not installed at {POLYGLOT_DIR}. "
            "Run: python scripts/aider_native.py setup"
        )
    samples: List[Dict[str, Any]] = []
    for lang in LANGUAGES:
        practice = POLYGLOT_DIR / lang / "exercises" / "practice"
        if not practice.is_dir():
            continue
        exercises = sorted(d for d in practice.iterdir() if d.is_dir())
        if quick_test:
            exercises = exercises[:1]
        for ex in exercises:
            samples.append({"task_id": f"{lang}/{ex.name}",
                            "language": lang, "exercise": ex.name})
    return samples


def _write_model_settings(path: Path, max_tokens: Optional[int],
                          temperature: Optional[float]) -> None:
    values = {}
    if max_tokens:
        values["max_tokens"] = int(max_tokens)
    if temperature is not None:
        values["temperature"] = float(temperature)
    if values:
        lines = ["- name: aider/extra_params", "  extra_params:"]
        lines += [f"    {k}: {v}" for k, v in values.items()]
    else:
        lines = ["- name: aider/extra_params", "  extra_params: {}"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _read_results(testdir: Path) -> Dict[str, Any]:
    fname = testdir / ".aider.results.json"
    if not fname.exists():
        return {}
    try:
        return json.loads(fname.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _final_code(testdir: Path) -> str:
    """Concatenated final solution files (for the history diff view)."""
    try:
        cfg = json.loads((testdir / ".meta" / "config.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    parts = []
    for rel in cfg.get("files", {}).get("solution", []):
        p = testdir / rel
        if p.is_file():
            parts.append(f"# {rel}\n{p.read_text(encoding='utf-8', errors='replace')}")
    return "\n\n".join(parts)


def run_exercise(sample: Dict[str, Any], params: Dict[str, Any],
                 model_name: str, base_url: str = DEFAULT_BASE_URL,
                 timeout: Optional[float] = None) -> Dict[str, Any]:
    """Run one exercise through upstream's harness and return a result dict."""
    from backend.sandbox.docker_executor import (
        egress_sidecar, is_docker_available_cached, proxy_env)

    if not is_docker_available_cached():
        raise SandboxUnavailableError(
            "Docker daemon is not running; Aider Polyglot (Native) cannot run.")
    if not image_available():
        raise SandboxUnavailableError(
            "The benchmax-aider-bench image is not available. Build it with: "
            "python scripts/aider_native.py build")

    lang, ex = sample["language"], sample["exercise"]
    src = POLYGLOT_DIR / lang / "exercises" / "practice" / ex
    if not src.is_dir():
        raise FileNotFoundError(f"Exercise not found: {src}")

    tmpdir = Path(tempfile.mkdtemp(prefix=f"bm_aider_native_{secrets.token_hex(4)}_"))
    name = f"benchmax_aider_native_{tmpdir.name}"
    t0 = time.monotonic()
    try:
        testdir = tmpdir / lang / "exercises" / "practice" / ex
        shutil.copytree(src, testdir)

        max_tokens = (params.get("max_completion_tokens")
                      or params.get("max_tokens") or DEFAULT_MAX_TOKENS)
        temperature = params.get("temperature")
        settings = tmpdir / "_model_settings.yml"
        _write_model_settings(settings, max_tokens, temperature)
        driver = tmpdir / "_driver.py"
        driver.write_text(_DRIVER, encoding="utf-8")

        edit_format = params.get("edit_format") or "whole"
        tries = int(params.get("aider_tries") or 2)
        num_ctx = int(params.get("context_length") or 0)
        memory = str(params.get("container_memory") or DEFAULT_MEMORY)

        # The Run tab's max-silence timeout maps to Aider's per-API-request
        # timeout (default 600s). Scale the outer container cap so it cannot
        # kill an exercise before the configured request timeout can elapse.
        request_timeout = None
        if params.get("stream_timeout") is not None:
            try:
                request_timeout = min(max(float(params["stream_timeout"]), 30.0), 3600.0)
            except (TypeError, ValueError):
                request_timeout = None
        if timeout is None:
            if request_timeout is None:
                timeout = DEFAULT_TIMEOUT
            else:
                # One exercise can make up to `tries` completions (plus the
                # final test run), so the outer cap must cover every try
                # rather than just the single-request timeout.
                timeout = max(DEFAULT_TIMEOUT, request_timeout * max(2, tries + 1))

        args = [
            "/work/_driver.py",
            f"/work/{lang}/exercises/practice/{ex}",
            aider_model_name(model_name), edit_format, str(tries),
            "/work/_model_settings.yml", str(num_ctx),
            str(request_timeout) if request_timeout is not None else "",
        ]
        inner = "cd /aider/benchmark && python " + " ".join(shlex.quote(a) for a in args)
        target_host, target_port = model_endpoint(base_url)
        # No bridge network and no host-gateway entry on the harness itself:
        # it runs on an internal network whose only exits are the sidecar's
        # public-only proxy (dependency downloads) and its forwarder to the
        # one configured model endpoint.
        proxy_port = 8889 if target_port == 8888 else 8888
        with egress_sidecar(
                f"aider_{name}", image=AIDER_NATIVE_IMAGE,
                sidecar_args=["http-proxy", "--port", str(proxy_port),
                              "--forward-listen", str(target_port),
                              "--forward-target-host", target_host,
                              "--forward-target-port", str(target_port)]) as side:
            proxy = f"http://{side.name}:{proxy_port}"
            # Gradle ignores proxy env vars; pass them as JVM properties.
            egress_env = proxy_env(proxy, {
                # The model endpoint is the sidecar itself (a private Docker
                # name the egress proxy would reject) — bypass the proxy for it.
                "NO_PROXY": side.name, "no_proxy": side.name,
                "GRADLE_OPTS": (
                    f"-Dhttp.proxyHost={side.name} -Dhttp.proxyPort={proxy_port} "
                    f"-Dhttps.proxyHost={side.name} -Dhttps.proxyPort={proxy_port}"),
            })
            cmd = [
                "docker", "run", "--rm", "--name", name,
                # Upstream's docker.sh runs the harness as root. The bind-mounted
                # Windows files are root-owned, and upstream's shutil.copy() chmods
                # them, which EPERM-fails for a non-root user.
                "--user", "0:0",
                # Drop capabilities / block privilege escalation even as root:
                # the harness only needs file I/O and the sidecar.
                "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges",
                "--network", side.network,
                "--memory", memory, "--memory-swap", memory,
                "-v", f"{tmpdir}:/work",
                "-v", f"{POLYGLOT_DIR}:/polyglot-benchmark:ro",
                "-v", f"{AIDER_DIR}:/aider:ro",
                "-e", f"OPENAI_API_BASE={sidecar_base_url(base_url, side.name)}",
                "-e", "OPENAI_API_KEY=dummy",
                "-e", "AIDER_DOCKER=1",
            ]
            for key, value in egress_env.items():
                cmd += ["-e", f"{key}={value}"]
            cmd += [AIDER_NATIVE_IMAGE, "bash", "-c", inner]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True,
                                      timeout=timeout, encoding="utf-8", errors="replace")
                stderr = proc.stderr or ""
            except subprocess.TimeoutExpired:
                subprocess.run(["docker", "kill", name], capture_output=True, timeout=15)
                stderr = f"timed out after {timeout:.0f}s"

        elapsed = time.monotonic() - t0
        data = _read_results(testdir)
        outcomes = data.get("tests_outcomes") or []
        correct = bool(outcomes and outcomes[-1])
        error = data.get("exception")
        if error:
            lines = [ln for ln in str(error).strip().splitlines() if ln.strip()]
            error = " | ".join(lines[-6:])[:1500]
        elif not correct:
            error = ("Tests failed" if outcomes else
                     "No test outcome (harness error): " +
                     (stderr.strip().splitlines()[-1][:500] if stderr.strip() else "unknown"))
        else:
            error = None

        duration = float(data.get("duration") or elapsed)
        completion = int(data.get("completion_tokens") or 0)
        reasoning = min(int(data.get("reasoning_tokens") or 0), completion)
        return {
            "tests_outcomes": outcomes,
            "correct": correct,
            "error": error,
            "duration": duration,
            "prompt_tokens": int(data.get("prompt_tokens") or 0),
            "completion_tokens": completion,
            "reasoning_tokens": reasoning,
            "cost": float(data.get("cost") or 0.0),
            "tps": (completion / duration) if duration > 0 and completion else 0.0,
            "final_code": _final_code(testdir),
            "stderr_tail": stderr[-500:],
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
