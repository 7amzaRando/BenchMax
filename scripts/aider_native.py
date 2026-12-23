"""Run Aider's OWN polyglot benchmark harness against the local model.

Why this exists
---------------
BenchMax has its own Aider Polyglot reimplementation, but that is a one-shot
prompt harness: it extracts a single fenced file and grades it. Aider's real
benchmark is an *editing agent* that edits solution files across a conversation
and retries with the raw test output. A score from the two harnesses is not
comparable.

This script runs upstream's `aider/benchmark/benchmark.py` unmodified inside a
container on an internal Docker network (a sidecar forwards only to the model
endpoint, so the harness cannot reach the host or LAN), then parses
the `.aider.results.json` files it writes and reports `pass_rate_1/2` exactly
the way upstream summarizes them.

Prerequisites (vendored under .aider-bench/, gitignored):
    python scripts/aider_native.py setup     # clone aider + polyglot-benchmark
    python scripts/aider_native.py build     # build benchmax-aider-bench image

Run:
    python scripts/aider_native.py run --model qwen/qwen3-8b
    python scripts/aider_native.py run --model qwen/qwen3-8b --languages python --num-tests 3
    python scripts/aider_native.py stats --run-dir .aider-bench/benchmarks/2026-...
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
AIDER_DIR = ROOT / ".aider-bench" / "aider"
POLYGLOT_DIR = ROOT / ".aider-bench" / "polyglot-benchmark"
RUNS_DIR = ROOT / ".aider-bench" / "benchmarks"

IMAGE = "benchmax-aider-bench"
DOCKERFILE = ROOT / "backend" / "docker" / "Dockerfile.aider-bench"
DEFAULT_BASE_URL = "http://127.0.0.1:1234/v1"
BENCHMARK_NAME = "Aider Polyglot (native)"

AIDER_REPO = "https://github.com/Aider-AI/aider.git"
POLYGLOT_REPO = "https://github.com/Aider-AI/polyglot-benchmark.git"
# Upstream commits pinned so the image content cannot drift with branch HEAD.
# To bump: `git ls-remote <repo> HEAD`, update the SHA, then re-run setup/build
# in a fresh .aider-bench/ checkout (existing clones are left untouched).
AIDER_COMMIT = "5dc9490bb35f9729ef2c95d00a19ccd30c26339c"
POLYGLOT_COMMIT = "7e0611e77b54e2dea774cdc0aa00cf9f7ed6144f"
# Written into the mounted runs dir and read by benchmark.py's
# --read-model-settings. aider merges `aider/extra_params` into every request.
MODEL_SETTINGS_FILENAME = "aider-model-settings.yml"
MODEL_SETTINGS_CONTAINER_PATH = f"/benchmarks/{MODEL_SETTINGS_FILENAME}"


def model_settings_yaml(max_tokens: int) -> str:
    return (
        "- name: aider/extra_params\n"
        "  extra_params:\n"
        f"    max_tokens: {int(max_tokens)}\n"
    )


# ── command construction (pure) ───────────────────────────────────

@dataclass
class RunConfig:
    model: str
    base_url: str = DEFAULT_BASE_URL
    edit_format: str = "whole"
    name: str = "aider-native"
    threads: int = 1
    tries: int = 2
    languages: str = ""
    num_tests: int = -1
    num_ctx: Optional[int] = None
    max_tokens: Optional[int] = 16384
    no_aider: bool = False
    no_unit_tests: bool = False
    memory: str = "12g"
    aider_dir: Path = AIDER_DIR
    polyglot_dir: Path = POLYGLOT_DIR
    runs_dir: Path = RUNS_DIR


def inner_benchmark_command(cfg: RunConfig) -> str:
    """The shell command executed *inside* the container."""
    parts = [
        "python", "benchmark.py", cfg.name,
        "--model", f"openai/{cfg.model}",
        "--edit-format", cfg.edit_format,
        "--exercises-dir", "/polyglot-benchmark",
        "--threads", str(cfg.threads),
        "--tries", str(cfg.tries),
        "--new",
    ]
    if cfg.languages:
        parts += ["--languages", cfg.languages]
    if cfg.num_tests and cfg.num_tests > 0:
        parts += ["--num-tests", str(cfg.num_tests)]
    if cfg.num_ctx:
        parts += ["--num-ctx", str(cfg.num_ctx)]
    if cfg.max_tokens:
        parts += ["--read-model-settings", MODEL_SETTINGS_CONTAINER_PATH]
    if cfg.no_aider:
        parts.append("--no-aider")
    if cfg.no_unit_tests:
        parts.append("--no-unit-tests")
    return "cd /aider/benchmark && " + " ".join(shlex.quote(p) for p in parts)


def container_base_url(url: str) -> str:
    """Rewrite a host loopback URL so it works inside the container.

    The model server runs on the host, so 127.0.0.1/localhost inside the
    container points at the container itself. The runner adds
    host.docker.internal:host-gateway, so map loopback onto that.
    """
    parts = urlsplit(url)
    if parts.hostname in ("127.0.0.1", "localhost", "::1"):
        netloc = parts.netloc.replace(parts.hostname, "host.docker.internal", 1)
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    return url


def docker_run_command(cfg: RunConfig, network: str,
                       base_url: str,
                       egress_env: Optional[Dict[str, str]] = None) -> List[str]:
    """Full `docker run` argv for the native harness.

    ``network`` is the internal network created by the egress sidecar,
    ``base_url`` already points at that sidecar, and ``egress_env`` routes
    dependency downloads (cargo/npm/gradle) through its public-only proxy -
    the harness never gets a route to the host or LAN.
    """
    env = {"OPENAI_API_KEY": "dummy", "AIDER_DOCKER": "1",
           "AIDER_BENCHMARK_DIR": "/benchmarks", **(egress_env or {})}
    cmd = [
        "docker", "run", "--rm",
        "--network", network,
        "--memory", cfg.memory, "--memory-swap", cfg.memory,
        "-v", f"{cfg.polyglot_dir.resolve()}:/polyglot-benchmark:ro",
        "-v", f"{cfg.runs_dir.resolve()}:/benchmarks",
        "-v", f"{cfg.aider_dir.resolve()}:/aider",
        "-e", f"OPENAI_API_BASE={base_url}",
    ]
    for key, value in env.items():
        cmd += ["-e", f"{key}={value}"]
    cmd += [IMAGE, "bash", "-c", inner_benchmark_command(cfg)]
    return cmd


# ── result parsing (pure) ─────────────────────────────────────────

def _load_results(run_dir: Path) -> List[Dict[str, Any]]:
    rows = []
    for fname in run_dir.glob("*/exercises/practice/*/.aider.results.json"):
        try:
            rows.append({"path": fname, "data": json.loads(fname.read_text(encoding="utf-8"))})
        except (json.JSONDecodeError, OSError):
            rows.append({"path": fname, "data": None})
    return rows


def summarize_results(run_dir: Path) -> Dict[str, Any]:
    """Mirror upstream benchmark.py::summarize_results.

    A solve on try N counts for every try >= N (upstream's
    `for i in range(len(tests_outcomes) - 1, tries)`), so pass_rate_1 is the
    strict "solved first try" number and pass_rate_2 the headline.
    """
    run_dir = Path(run_dir)
    rows = _load_results(run_dir)
    total_dirs = len([p for p in run_dir.glob("*/exercises/practice/*") if p.is_dir()])

    completed = 0
    malformed = 0
    exercises: List[Dict[str, Any]] = []
    tries = 0
    for row in rows:
        data = row["data"]
        if not isinstance(data, dict):
            malformed += 1
            continue
        outcomes = data.get("tests_outcomes") or []
        tries = max(tries, len(outcomes))
        completed += 1
        language = row["path"].relative_to(run_dir).parts[0]
        exercises.append({
            "task_id": f"{language}/{row['path'].parent.name}",
            "language": language,
            "outcomes": outcomes,
            "passed": bool(outcomes and outcomes[-1]),
            "error": data.get("exception"),
        })

    passed = [0] * tries
    for ex in exercises:
        if ex["passed"]:
            for i in range(len(ex["outcomes"]) - 1, tries):
                passed[i] += 1

    def rate(i: int) -> Optional[float]:
        if not completed:
            return None
        return round(100.0 * passed[i] / completed, 1)

    per_lang: Dict[str, Dict[str, int]] = {}
    for ex in exercises:
        lang = per_lang.setdefault(ex["language"], {"completed": 0, "passed": 0})
        lang["completed"] += 1
        if ex["passed"]:
            lang["passed"] += 1

    return {
        "run_dir": str(run_dir),
        "total": total_dirs,
        "completed": completed,
        "malformed": malformed,
        "tries": tries,
        "passed": passed,
        "pass_rate": [rate(i) for i in range(tries)],
        "per_language": per_lang,
        "exercises": exercises,
    }


def format_report(summary: Dict[str, Any]) -> str:
    lines = [
        f"run:        {summary['run_dir']}",
        f"exercises:  {summary['completed']}/{summary['total']} completed"
        + (f" ({summary['malformed']} unreadable)" if summary["malformed"] else ""),
    ]
    for i, rate in enumerate(summary["pass_rate"]):
        lines.append(f"pass_rate_{i + 1}: {rate if rate is not None else 'n/a'}%  "
                     f"({summary['passed'][i]} passed)")
    for lang, st in sorted(summary["per_language"].items()):
        lines.append(f"  {lang:<11} {st['passed']}/{st['completed']}")
    return "\n".join(lines)


# ── BenchMax DB import (opt-in) ───────────────────────────────────

def import_to_db(summary: Dict[str, Any], model_name: str,
                 params: Optional[Dict[str, Any]] = None) -> int:
    from backend.database import Run, Result, SessionLocal, init_db

    init_db()
    db = SessionLocal()
    try:
        run = Run(
            model_name=model_name,
            benchmark_name=BENCHMARK_NAME,
            status="COMPLETED" if summary["completed"] >= summary["total"] else "FAILED",
            current_index=summary["completed"],
            total_samples=summary["total"],
            parameters=json.dumps(params or {}, default=str),
        )
        db.add(run)
        db.flush()
        for ex in summary["exercises"]:
            db.add(Result(
                run_id=run.id,
                task_id=ex["task_id"],
                correct=ex["passed"],
                error_message=ex.get("error"),
                scoring_details=json.dumps({
                    "language": ex["language"],
                    "tests_outcomes": ex["outcomes"],
                    "native_harness": True,
                }),
            ))
        db.commit()
        return run.id
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


# ── subprocess helpers ───────────────────────────────────────────

def _run(cmd: List[str]) -> int:
    print("+ " + " ".join(shlex.quote(c) for c in cmd), flush=True)
    return subprocess.call(cmd)


def _clone_pinned(repo: str, commit: str, dest: Path) -> int:
    """Shallow-clone ``repo`` into ``dest`` and check out the pinned ``commit``.

    An existing checkout is left untouched (same skip-if-present behaviour as
    before); delete the directory to re-clone at a different pin.
    """
    if dest.exists():
        return 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    rc = _run(["git", "clone", "--config", "core.autocrlf=false", "--depth", "1",
               "--single-branch", repo, str(dest)])
    if rc != 0:
        return rc
    # The pin may be older than the shallow tip, so fetch exactly that commit.
    rc = _run(["git", "-C", str(dest), "fetch", "--depth", "1", "origin", commit])
    if rc != 0:
        return rc
    return _run(["git", "-C", str(dest), "checkout", "--detach", commit])


def cmd_setup(_args) -> int:
    AIDER_DIR.parent.mkdir(parents=True, exist_ok=True)
    rc = _clone_pinned(AIDER_REPO, AIDER_COMMIT, AIDER_DIR)
    if rc != 0:
        return rc
    rc = _clone_pinned(POLYGLOT_REPO, POLYGLOT_COMMIT, POLYGLOT_DIR)
    if rc != 0:
        return rc
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    return 0


def cmd_build(_args) -> int:
    return _run(["docker", "build", "-t", IMAGE, "-f", str(DOCKERFILE), str(ROOT)])


def cmd_run(args) -> int:
    for d, hint in ((AIDER_DIR, "setup"), (POLYGLOT_DIR, "setup")):
        if not d.exists():
            print(f"missing {d} - run: python scripts/aider_native.py {hint}", file=sys.stderr)
            return 2
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    if args.max_tokens:
        (RUNS_DIR / MODEL_SETTINGS_FILENAME).write_text(
            model_settings_yaml(args.max_tokens), encoding="utf-8")
    before = {d.name for d in RUNS_DIR.iterdir() if d.is_dir()}
    cfg = RunConfig(
        model=args.model, base_url=args.base_url, edit_format=args.edit_format,
        name=args.name, threads=args.threads, tries=args.tries,
        languages=args.languages, num_tests=args.num_tests, num_ctx=args.num_ctx,
        max_tokens=args.max_tokens,
        no_aider=args.no_aider, no_unit_tests=args.no_unit_tests,
        memory=args.memory,
    )
    # The harness runs on an internal Docker network; a sidecar forwards only
    # to the model endpoint, so model-authored code cannot reach the host/LAN.
    sys.path.insert(0, str(ROOT))
    from backend.sandbox.aider_native_runner import (  # noqa: E402
        model_endpoint, sidecar_base_url)
    from backend.sandbox.docker_executor import (  # noqa: E402
        egress_sidecar, proxy_env)
    target_host, target_port = model_endpoint(cfg.base_url)
    proxy_port = 8889 if target_port == 8888 else 8888
    with egress_sidecar(
            f"aider_cli_{os.getpid()}", image=IMAGE,
            sidecar_args=["http-proxy", "--port", str(proxy_port),
                          "--forward-listen", str(target_port),
                          "--forward-target-host", target_host,
                          "--forward-target-port", str(target_port)]) as side:
        proxy = f"http://{side.name}:{proxy_port}"
        egress_env = proxy_env(proxy, {
            "GRADLE_OPTS": (
                f"-Dhttp.proxyHost={side.name} -Dhttp.proxyPort={proxy_port} "
                f"-Dhttps.proxyHost={side.name} -Dhttps.proxyPort={proxy_port}"),
        })
        rc = _run(docker_run_command(
            cfg, network=side.network,
            base_url=sidecar_base_url(cfg.base_url, side.name),
            egress_env=egress_env))
    new_dirs = [d for d in RUNS_DIR.iterdir() if d.is_dir() and d.name not in before]
    run_dir = max(new_dirs, key=lambda d: d.name) if new_dirs else None
    if run_dir:
        summary = summarize_results(run_dir)
        print("\n" + format_report(summary), flush=True)
        (run_dir / "benchmax_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        if args.import_to_db and rc == 0:
            run_id = import_to_db(summary, args.model, {"native": True, "base_url": args.base_url})
            print(f"imported to BenchMax DB as run {run_id}")
    return rc


def cmd_stats(args) -> int:
    summary = summarize_results(Path(args.run_dir))
    print(format_report(summary))
    if args.json:
        print(json.dumps(summary, indent=2))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("setup", help="clone aider + polyglot-benchmark").set_defaults(func=cmd_setup)
    sub.add_parser("build", help="build the benchmax-aider-bench image").set_defaults(func=cmd_build)

    run = sub.add_parser("run", help="run upstream's harness")
    run.add_argument("--model", required=True, help="LM Studio model id")
    run.add_argument("--base-url", default=DEFAULT_BASE_URL)
    run.add_argument("--edit-format", default="whole")
    run.add_argument("--name", default="aider-native")
    run.add_argument("--threads", type=int, default=1)
    run.add_argument("--tries", type=int, default=2)
    run.add_argument("--languages", default="", help="comma list, e.g. python,rust")
    run.add_argument("--num-tests", type=int, default=-1)
    run.add_argument("--num-ctx", type=int, default=None)
    run.add_argument("--max-tokens", type=int, default=16384,
                     help="per-response output cap (0 disables; default 16384)")
    run.add_argument("--memory", default="12g")
    run.add_argument("--no-aider", action="store_true",
                     help="skip the model; grade the original solutions (harness smoke test)")
    run.add_argument("--no-unit-tests", action="store_true")
    run.add_argument("--import-to-db", action="store_true")
    run.set_defaults(func=cmd_run)

    stats = sub.add_parser("stats", help="summarize a finished run dir")
    stats.add_argument("--run-dir", required=True)
    stats.add_argument("--json", action="store_true")
    stats.set_defaults(func=cmd_stats)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
