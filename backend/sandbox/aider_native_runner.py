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
import urllib.request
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

# Explicit sampling policy for the native harness. Aider's default for an
# unknown model is temperature=0; send the target settings on every request
# instead of relying on whatever LM Studio happens to have preset.
DEFAULT_TEMPERATURE = 1.0
DEFAULT_TOP_P = 0.95
DEFAULT_TOP_K = 40
DEFAULT_MIN_P = 0.0
DEFAULT_PRESENCE_PENALTY = 0.0
DEFAULT_FREQUENCY_PENALTY = 0.0
DEFAULT_REPEAT_PENALTY = 1.0

# Chat-history budget override (deviation from upstream's hard 8192 cap in
# aider/models.py: min(max(max_input_tokens/16, 1024), 8192)). With a local
# reasoning model, done_messages crosses 8192 after ~2 turns (each turn adds
# the test output and whole-file replies), so the summarizer fired an episode
# per turn at 8k-token head prompts. 32768 keeps upstream's head/tail logic
# but triggers ~4x less often; applied identically to every model and
# recorded per sample (sample_meta.aider_native.max_chat_history_tokens).
# Override per run with params["aider_max_chat_history_tokens"]; 0/None in
# params falls back to this default, never to the upstream formula, so the
# integrated benchmark always runs the same budget for every model.
DEFAULT_AIDER_MAX_CHAT_HISTORY_TOKENS = 32768

# Runs inside the container as a tiny importable module. Counts the actual API
# requests made by Aider: coding turns vs. chat-history summarizer requests
# (including retries and background summarize threads). Also captures reasoning
# tokens from each completion's usage object and trims runaway shell output
# (a compiler template cascade fits inside the registered 128K+ context and
# would otherwise stall local prefill for minutes).
_AIDER_NATIVE_INSTRUMENT = r'''
import threading

_calls = {"coding": 0, "summarizer": 0}
_in_summarizer = threading.local()
_summarizer_threads = []
_state = {"installed": False, "reasoning": {"n": 0}}
_reflections = {"lint": 0, "malformed": 0, "other": 0}
_reflection_other_samples = []
COMMAND_OUTPUT_LIMIT = 32000
COMMAND_OUTPUT_HEAD = 20000


def classify_reflection(text):
    # Upstream Aider lint reflections can be preceded by whitespace/newlines;
    # normalize before prefix check so lint is not mislabeled as "other".
    head = str(text).lstrip()[:500]
    if head.startswith("# Fix any errors"):
        return "lint"
    markers = (
        "No filename provided", "SEARCH/REPLACE", "Bad/missing filename",
        "Expected `=======", "Expected `>>>>>>>", "did not conform",
    )
    if any(m in head for m in markers):
        return "malformed"
    return "other"


def trim_command_output(output):
    if not isinstance(output, str) or len(output) <= COMMAND_OUTPUT_LIMIT:
        return output
    tail = COMMAND_OUTPUT_LIMIT - COMMAND_OUTPUT_HEAD
    omitted = len(output) - COMMAND_OUTPUT_HEAD - tail
    return (
        output[:COMMAND_OUTPUT_HEAD]
        + f"\n[... output truncated: {omitted} chars omitted ...]\n"
        + output[-tail:]
    )


def install(aider_models, base_coder, ChatSummary, aider_commands=None,
            history_budget=None):
    if _state["installed"]:
        return
    _state["installed"] = True

    if history_budget:
        orig_coder_init = base_coder.Coder.__init__

        def budgeted_coder_init(self, *args, **kwargs):
            orig_coder_init(self, *args, **kwargs)
            try:
                self.summarizer.max_tokens = int(history_budget)
            except Exception:
                pass

        base_coder.Coder.__init__ = budgeted_coder_init

    # Count reflections by cause: run_one() loops on reflected_message, and
    # each reflection costs a full extra coding completion. send_message is a
    # generator; classify after it is exhausted, before run_one reads it.
    if hasattr(base_coder.Coder, "send_message"):
        orig_send_message = base_coder.Coder.send_message

        def counted_send_message(self, *args, **kwargs):
            yield from orig_send_message(self, *args, **kwargs)
            reflected = getattr(self, "reflected_message", None)
            if reflected:
                kind = classify_reflection(reflected)
                _reflections[kind] += 1
                if kind == "other" and len(_reflection_other_samples) < 3:
                    _reflection_other_samples.append(str(reflected)[:120])

        base_coder.Coder.send_message = counted_send_message

    if aider_commands is not None:
        orig_run_cmd = aider_commands.run_cmd

        def capped_run_cmd(*args, **kwargs):
            exit_status, output = orig_run_cmd(*args, **kwargs)
            return exit_status, trim_command_output(output)

        aider_commands.run_cmd = capped_run_cmd

    orig_send = aider_models.Model.send_completion

    def counted_send(self, *args, **kwargs):
        if getattr(_in_summarizer, "active", False):
            _calls["summarizer"] += 1
        else:
            _calls["coding"] += 1
        return orig_send(self, *args, **kwargs)

    aider_models.Model.send_completion = counted_send

    orig_summarize_all = ChatSummary.summarize_all

    def counted_summarize_all(self, messages):
        prev = getattr(_in_summarizer, "active", False)
        _in_summarizer.active = True
        try:
            return orig_summarize_all(self, messages)
        finally:
            _in_summarizer.active = prev

    ChatSummary.summarize_all = counted_summarize_all

    # Aider starts history summarization in a background thread at the end of
    # a turn; track those threads so the driver can join them before snapshot.
    if hasattr(base_coder.Coder, "summarize_start"):
        orig_summarize_start = base_coder.Coder.summarize_start

        def tracked_summarize_start(self, *args, **kwargs):
            result = orig_summarize_start(self, *args, **kwargs)
            thread = getattr(self, "summarizer_thread", None)
            if thread is not None:
                _summarizer_threads.append(thread)
            return result

        base_coder.Coder.summarize_start = tracked_summarize_start

    orig_calc = base_coder.Coder.calculate_and_show_tokens_and_cost
    reasoning = _state["reasoning"]

    def calc_with_reasoning(self, messages, completion=None):
        try:
            usage = getattr(completion, "usage", None)
            details = getattr(usage, "completion_tokens_details", None)
            rt = None
            if details is not None:
                rt = details.get("reasoning_tokens") if isinstance(details, dict) else getattr(details, "reasoning_tokens", None)
            if rt:
                reasoning["n"] += int(rt)
        except Exception:
            pass
        return orig_calc(self, messages, completion)

    base_coder.Coder.calculate_and_show_tokens_and_cost = calc_with_reasoning


def wait_for_summaries():
    for thread in list(_summarizer_threads):
        if thread.is_alive() and thread is not threading.current_thread():
            thread.join()


def snapshot():
    return {
        "coding_calls": _calls["coding"],
        "summarizer_calls": _calls["summarizer"],
        "total_calls": _calls["coding"] + _calls["summarizer"],
        "reasoning_tokens": _state["reasoning"]["n"],
        "reflections_lint": _reflections["lint"],
        "reflections_malformed": _reflections["malformed"],
        "reflections_other": _reflections["other"],
        "reflection_other_samples": list(_reflection_other_samples),
        # Upstream Aider Polyglot benchmark runs auto_lint=True by default;
        # record so lint behavior is reproducible and A/B-testable per run.
        "lint_enabled": True,
    }
'''

# Runs inside the container. Imports upstream's benchmark module and executes
# one exercise through its real run_test_real(), so grading is byte-for-byte
# upstream behaviour.
_DRIVER = r'''
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, "/work")
sys.path.insert(0, "/aider/benchmark")
os.chdir("/aider/benchmark")
import benchmark  # noqa: E402
from aider import models as aider_models  # noqa: E402
from aider import commands as aider_commands  # noqa: E402
from aider.coders import base_coder  # noqa: E402
from aider.history import ChatSummary  # noqa: E402
import _aider_native_instrument as instrument  # noqa: E402

testdir = Path(sys.argv[1])
model = sys.argv[2]
edit_format = sys.argv[3]
tries = int(sys.argv[4])
settings = sys.argv[5] or None
num_ctx = int(sys.argv[6]) or None
request_timeout = float(sys.argv[7]) if len(sys.argv) > 7 and sys.argv[7] else None
metadata = sys.argv[8] if len(sys.argv) > 8 else ""
history_budget = int(sys.argv[9]) if len(sys.argv) > 9 and sys.argv[9] else None
auto_lint_arg = sys.argv[10] if len(sys.argv) > 10 and sys.argv[10] else "true"
auto_lint = auto_lint_arg.lower() == "true"

# Upstream Coder.create accepts auto_lint via kwargs; BenchMax passes the
# per-run value through argv, so inject it into Coder.create kwargs. We use
# explicit assignment (not setdefault) so BenchMax's value always wins even if
# upstream happens to pass auto_lint in the kwargs.
_orig_create = base_coder.Coder.create


@classmethod
def _patched_create(cls, main_model=None, edit_format=None, io=None, from_coder=None,
                    summarize_from_coder=True, **kwargs):
    kwargs["auto_lint"] = auto_lint
    return _orig_create(main_model, edit_format, io, from_coder, summarize_from_coder,
                        **kwargs)


base_coder.Coder.create = _patched_create

# run_test_real() bypasses benchmark.main(), which is the only place that
# registers a --read-model-settings YAML. Without this the aider/extra_params
# entry (max_tokens, sampling, thinking) is never loaded into MODEL_SETTINGS,
# so Model() merges nothing and none of the values reach the API request.
if settings and not aider_models.register_models([settings]):
    raise RuntimeError(f"model settings not loaded from {settings}")

# Unknown local model metadata: without max_input_tokens Aider assumes
# max_chat_history_tokens = 1024 (the minimum), so almost every turn triggers
# history-summarizer requests. Register the real loaded context before Model().
if metadata and not aider_models.register_litellm_models([metadata]):
    raise RuntimeError(f"model metadata not loaded from {metadata}")

# Aider's module-level request_timeout defaults to 600s; the BenchMax Run tab's
# Stream timeout is passed in as the per-request cap instead (upstream CLI
# exposes the same override as --timeout).
if request_timeout:
    aider_models.request_timeout = request_timeout

# Reasoning-token capture, coding/summarizer call accounting, and a cap on
# runaway test/lint output added to the chat.
instrument.install(aider_models, base_coder, ChatSummary, aider_commands,
                   history_budget=history_budget)

res = benchmark.run_test_real(
    Path("/polyglot-benchmark"), testdir, model, edit_format, tries,
    False, False, False, "native", None, None, None,
    num_ctx=num_ctx, read_model_settings=settings,
)

instrument.wait_for_summaries()
stats = instrument.snapshot()

# run_test_real already wrote .aider.results.json - merge the reasoning total
# and call counts in so the host-side runner can split thinking and account
# for coding vs. summarizer requests.
try:
    fname = testdir / ".aider.results.json"
    data = json.loads(fname.read_text())
    for key, value in stats.items():
        data[key] = value
    fname.write_text(json.dumps(data, indent=4))
    if isinstance(res, dict):
        for key, value in stats.items():
            res[key] = value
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


def parse_loaded_context(payload: Any, model_name: str) -> Optional[int]:
    """Extract LM Studio's loaded_context_length for model_name (or None)."""
    entries = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(entries, list):
        return None
    wanted = {model_name, aider_model_name(model_name)}
    if model_name.startswith("openai/"):
        wanted.add(model_name[len("openai/"):])
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("id") not in wanted:
            continue
        ctx = entry.get("loaded_context_length")
        if isinstance(ctx, (int, float)) and ctx > 0:
            return int(ctx)
    return None


def fetch_loaded_context(base_url: str, model_name: str,
                         timeout: float = 5.0) -> Optional[int]:
    """Ask LM Studio for the context length the model is actually loaded with."""
    parts = urlsplit(base_url)
    path = parts.path
    if path.endswith("/v1"):
        path = path[:-3]
    path = path.rstrip("/") + "/api/v0/models"
    url = urlunsplit((parts.scheme or "http", parts.netloc, path, "", ""))
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None
    return parse_loaded_context(payload, model_name)


def max_chat_history_tokens(max_input_tokens: int) -> int:
    """Aider's max_chat_history_tokens formula (1/16 context, 1k..8k)."""
    if not max_input_tokens:
        return 1024
    return int(min(max(max_input_tokens / 16, 1024), 8192))


def effective_sampling(temperature: Optional[float] = None,
                       top_p: Optional[float] = None,
                       top_k: Optional[int] = None,
                       min_p: Optional[float] = None,
                       presence_penalty: Optional[float] = None,
                       frequency_penalty: Optional[float] = None,
                       repeat_penalty: Optional[float] = None) -> Dict[str, Any]:
    """Explicit sampling params written to Aider's extra_params.

    Per-model vendor-best values are threaded from run params (top_p, top_k,
    min_p, presence_penalty, frequency_penalty, repeat_penalty) so one
    harness serves every model; absent values fall back to the defaults.
    """
    return {
        "temperature": float(DEFAULT_TEMPERATURE if temperature is None else temperature),
        "top_p": float(DEFAULT_TOP_P if top_p is None else top_p),
        "top_k": int(DEFAULT_TOP_K if top_k is None else top_k),
        "min_p": float(DEFAULT_MIN_P if min_p is None else min_p),
        "presence_penalty": float(
            DEFAULT_PRESENCE_PENALTY if presence_penalty is None else presence_penalty),
        "frequency_penalty": float(
            DEFAULT_FREQUENCY_PENALTY if frequency_penalty is None else frequency_penalty),
        "repeat_penalty": float(
            DEFAULT_REPEAT_PENALTY if repeat_penalty is None else repeat_penalty),
    }


def sampling_from_params(params: Dict[str, Any]) -> Dict[str, Any]:
    """Build the effective sampling dict from a run's params."""
    def as_float(key, default=None):
        try:
            value = params.get(key)
            return default if value is None else float(value)
        except (TypeError, ValueError):
            return default

    def as_int(key, default=None):
        try:
            value = params.get(key)
            return default if value is None else int(value)
        except (TypeError, ValueError):
            return default

    return effective_sampling(
        temperature=as_float("temperature"),
        top_p=as_float("top_p"),
        top_k=as_int("top_k"),
        min_p=as_float("min_p"),
        presence_penalty=as_float("presence_penalty"),
        frequency_penalty=as_float("frequency_penalty"),
        repeat_penalty=as_float("repeat_penalty"),
    )


def _write_model_metadata(path: Path, model_name: str,
                          max_input_tokens: int) -> None:
    """Write Aider's JSON5 model-metadata file for an unknown local model.

    ``register_litellm_models`` reads this into
    ``ModelInfoManager.local_model_metadata``, which is what sets
    ``Model.info["max_input_tokens"]`` and therefore
    ``Model.max_chat_history_tokens``.
    """
    payload = {
        aider_model_name(model_name): {
            "max_input_tokens": int(max_input_tokens),
        }
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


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
                          temperature: Optional[float],
                          sampling: Optional[Dict[str, Any]] = None) -> None:
    values: Dict[str, Any] = {}
    if max_tokens:
        values["max_tokens"] = int(max_tokens)
    values.update(sampling if sampling is not None
                  else effective_sampling(temperature))
    lines = ["- name: aider/extra_params", "  extra_params:"]
    lines += [f"    {k}: {v}" for k, v in values.items()]
    lines += [
        "    chat_template_kwargs:",
        "      enable_thinking: true",
    ]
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
        sampling = sampling_from_params(params)
        settings = tmpdir / "_model_settings.yml"
        _write_model_settings(settings, max_tokens, temperature, sampling)

        # Chat-history budget: per-run override or the harness default (see
        # DEFAULT_AIDER_MAX_CHAT_HISTORY_TOKENS). Passed to the driver, which
        # sets ChatSummary.max_tokens on each Coder instance.
        try:
            history_budget = int(params.get("aider_max_chat_history_tokens")
                                 or DEFAULT_AIDER_MAX_CHAT_HISTORY_TOKENS)
        except (TypeError, ValueError):
            history_budget = DEFAULT_AIDER_MAX_CHAT_HISTORY_TOKENS
        if history_budget <= 0:
            history_budget = DEFAULT_AIDER_MAX_CHAT_HISTORY_TOKENS

        # Aider computes max_chat_history_tokens from the model's metadata.
        # Unknown local models have none, so Aider floors it at 1024 tokens
        # and starts summarizer calls almost immediately. Register the context
        # length the model is actually loaded with so Aider gets the real
        # max_input_tokens (falling back to the run's context_length when the
        # LM Studio metadata endpoint is unavailable).
        loaded_context = fetch_loaded_context(base_url, model_name)
        if not loaded_context:
            try:
                loaded_context = int(params.get("context_length") or 0)
            except (TypeError, ValueError):
                loaded_context = 0
        metadata_arg = ""
        if loaded_context > 0:
            metadata_path = tmpdir / "_model_metadata.json"
            _write_model_metadata(metadata_path, model_name, loaded_context)
            metadata_arg = "/work/_model_metadata.json"

        (tmpdir / "_aider_native_instrument.py").write_text(
            _AIDER_NATIVE_INSTRUMENT, encoding="utf-8")
        driver = tmpdir / "_driver.py"
        driver.write_text(_DRIVER, encoding="utf-8")

        edit_format = params.get("edit_format") or "whole"
        tries = int(params.get("aider_tries") or 2)
        num_ctx = int(params.get("context_length") or 0)
        memory = str(params.get("container_memory") or DEFAULT_MEMORY)

        # Upstream Aider Polyglot benchmark auto_lint default (True). Overridable
        # per run via params["aider_auto_lint"]; None -> True (upstream default).
        auto_lint_raw = params.get("aider_auto_lint")
        if auto_lint_raw is None:
            auto_lint = True
        else:
            auto_lint = bool(auto_lint_raw)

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
            metadata_arg,
            str(history_budget),
            "true" if auto_lint else "false",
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
        coding_calls = int(data.get("coding_calls") or 0)
        summarizer_calls = int(data.get("summarizer_calls") or 0)
        return {
            "tests_outcomes": outcomes,
            "correct": correct,
            "error": error,
            "duration": duration,
            "prompt_tokens": int(data.get("prompt_tokens") or 0),
            "completion_tokens": completion,
            "reasoning_tokens": reasoning,
            "coding_calls": coding_calls,
            "summarizer_calls": summarizer_calls,
            "total_calls": coding_calls + summarizer_calls,
            "reflections_lint": int(data.get("reflections_lint") or 0),
            "reflections_malformed": int(data.get("reflections_malformed") or 0),
            "reflections_other": int(data.get("reflections_other") or 0),
            "reflection_other_samples": data.get("reflection_other_samples") or [],
            "aider_auto_lint": auto_lint,
            "model_max_input_tokens": int(loaded_context or 0),
            "max_chat_history_tokens": history_budget,
            "sampling": sampling,
            "cost": float(data.get("cost") or 0.0),
            "tps": (completion / duration) if duration > 0 and completion else 0.0,
            "final_code": _final_code(testdir),
            "stderr_tail": stderr[-500:],
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
