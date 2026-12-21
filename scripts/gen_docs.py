#!/usr/bin/env python
"""Render registry-derived facts into the docs (single source of truth).

Benchmark counts, sample totals, the benchmark tables and the Docker split are
derived from ``backend/config.py::BENCHMARK_REGISTRY`` (plus the API/CLI/MCP
surfaces counted from their own modules) and written between marker comments:

    <!-- BEGIN GENERATED:key -->...<!-- END GENERATED:key -->

Edit the registry (or the code), never the generated text. Usage:

    python scripts/gen_docs.py           # rewrite every block
    python scripts/gen_docs.py --check   # exit 1 on drift (CI / pytest)

Missing files are skipped, so a clean checkout (where PROJECT_STATE.md and
SESSION_CONTEXT.md are intentionally absent) checks the tracked docs only.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.config import BENCHMARK_REGISTRY  # noqa: E402

# Markdown files use HTML comments; code files use C-style block comments so a
# marker line never turns into rendered text or comments out the generated code.
MARKER_RE = re.compile(
    r"(?P<begin><!--|/\*) BEGIN GENERATED:(?P<key>[\w-]+) (?P<begin_close>-->|\*/)"
    r"(?P<body>.*?)"
    r"(?P<end><!--|/\*) END GENERATED:(?P=key) (?P<end_close>-->|\*/)",
    re.S,
)


def _marker_text(match: re.Match, body: str) -> str:
    key = match.group("key")
    return (f"{match.group('begin')} BEGIN GENERATED:{key} {match.group('begin_close')}"
            f"{body}"
            f"{match.group('end')} END GENERATED:{key} {match.group('end_close')}")

# Files scanned for markers. Local-only docs are included when present.
TARGET_FILES = (
    "README.md",
    "docs/BENCHMARKS.md",
    "docs/API.md",
    "docs/PROJECT_MAP.md",
    "PROJECT_STATE.md",
    "SESSION_CONTEXT.md",
    "site/src/lib/generated-counts.ts",
)


def _registry():
    return list(BENCHMARK_REGISTRY)


def _category_totals() -> Dict[str, Dict[str, int]]:
    out: Dict[str, Dict[str, int]] = {}
    for entry in _registry():
        row = out.setdefault(entry.category, {"benchmarks": 0, "samples": 0})
        row["benchmarks"] += 1
        row["samples"] += entry.samples
    return dict(sorted(out.items(), key=lambda kv: (-kv[1]["samples"], kv[0])))


def _api_counts() -> Dict[str, int]:
    src = (ROOT / "backend" / "api.py").read_text(encoding="utf-8")
    paths = re.findall(r'@router\.(?:get|post|delete|patch|put)\("([^"]+)"', src)
    return {"handlers": len(paths), "unique": len(set(paths))}


def _cli_count() -> int:
    import argparse

    import cli

    parser = cli.build_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return len(action.choices)
    return 0


def _mcp_count() -> int:
    src = (ROOT / "mcp_server.py").read_text(encoding="utf-8")
    return len(re.findall(r"@(?:mcp|app)\.tool", src))


def _mixed_names() -> List[str]:
    return [e.name for e in _registry() if e.docker_partial]


def _block(key: str) -> str:
    registry = _registry()
    total = len(registry)
    samples = sum(e.samples for e in registry)
    categories = len({e.category for e in registry})
    docker_required = sum(1 for e in registry if e.docker)
    host_local = total - docker_required
    api = _api_counts()

    if key == "bench-count":
        return str(total)
    if key == "api-handlers":
        return str(api["handlers"])
    if key == "api-handlers-total":
        return str(api["handlers"] + 2)
    if key == "api-paths":
        return str(api["unique"])
    if key == "api-paths-total":
        return str(api["unique"] + 2)
    if key == "site-bench-count":
        # Code block, not prose: markers inside a TS string literal would
        # render literally on the website. Newlines are part of the body so
        # the marker lines stay on their own lines.
        return f"\nexport const BENCHMARK_COUNT = {total}\n"
    if key == "sample-total":
        return f"{samples:,}"
    if key == "category-count":
        return str(categories)
    if key == "benchmarks-count":
        return f"{total} built-in benchmarks"
    if key == "docker-required":
        return str(docker_required)
    if key == "host-local":
        return str(host_local)
    if key == "cli-count":
        return str(_cli_count())
    if key == "mcp-count":
        return str(_mcp_count())
    if key == "readme-suite":
        lines = [
            f"{total} benchmarks · {samples:,} samples · {categories} categories.",
            "",
            "| Category | Benchmarks | Samples |",
            "|---|---:|---:|",
        ]
        for cat, row in _category_totals().items():
            lines.append(f"| {cat} | {row['benchmarks']} | {row['samples']:,} |")
        lines.append(f"| **Total** | **{total}** | **{samples:,}** |")
        return "\n".join(lines)
    if key == "benchmarks-table":
        lines = [
            "| Benchmark | Category | Samples | Scoring Method |",
            "|-----------|----------|---------|----------------|",
        ]
        for e in registry:
            lines.append(
                f"| **{e.name}** | {e.category} | {e.samples:,} | {e.scoring} |")
        return "\n".join(lines)
    if key == "project-map-suite":
        lines = [
            "| # | Benchmark | Scoring | Samples | Docker? |",
            "|---|---|---|---|---|",
        ]
        for i, e in enumerate(registry, 1):
            docker = ("✅ required" if e.docker
                      else ("mixed*" if e.docker_partial else "host"))
            lines.append(f"| {i} | {e.name} | {e.scoring} | {e.samples:,} | {docker} |")
        lines.append("")
        mixed = " and ".join(_mixed_names())
        lines.append(
            f"\\* {mixed} use Docker for a slice when available, otherwise "
            "skip-with-warning. Everything else runs host-local.")
        return "\n".join(lines)
    if key == "project-map-scale":
        return (
            f"{total} built-in benchmarks (+ user-authored custom JSON benchmarks) · "
            f"{api['handlers']} REST handlers in `api.py` ({api['handlers'] + 2} incl. "
            f"health/shutdown) · {api['unique']} unique paths in `api.py` "
            f"({api['unique'] + 2} incl. health/shutdown) · {_cli_count()} CLI commands · "
            f"{_mcp_count()} MCP tools · 6 frontend tabs")
    if key == "api-counts":
        return (
            f"{api['handlers'] + 2} route handlers under `/api/` - {api['handlers']} in "
            f"`backend/api.py` plus `GET /api/health` and `POST /api/shutdown` in "
            f"`backend/main.py` ({api['unique'] + 2} unique paths). Interactive docs "
            "(Swagger UI) at **http://localhost:8000/docs** when the server is running. "
            "MCP lives at `POST /mcp` (Streamable HTTP, outside the `/api` router).")
    raise KeyError(f"unknown generated block: {key}")


def render_text(text: str) -> str:
    """Replace every marker block in ``text`` with its generated body."""

    def _sub(match: re.Match) -> str:
        return _marker_text(match, _block(match.group("key")))

    return MARKER_RE.sub(_sub, text)


def check() -> List[str]:
    """Return one human-readable mismatch per stale or unknown block."""
    problems: List[str] = []
    for rel in TARGET_FILES:
        path = ROOT / rel
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        for match in MARKER_RE.finditer(text):
            key = match.group("key")
            try:
                expected = _block(key)
            except KeyError:
                problems.append(f"{rel}: unknown generated block {key!r}")
                continue
            actual = match.group("body")
            if actual != expected:
                problems.append(
                    f"{rel}: generated block {key!r} is stale "
                    f"(run: python scripts/gen_docs.py)")
    return problems


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true",
                        help="verify without writing; exit 1 on drift")
    args = parser.parse_args(argv)
    if args.check:
        problems = check()
        for problem in problems:
            print(problem)
        print("generated docs are current" if not problems else f"{len(problems)} stale block(s)")
        return 0 if not problems else 1
    changed = 0
    for rel in TARGET_FILES:
        path = ROOT / rel
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        rendered = render_text(text)
        if rendered != text:
            path.write_text(rendered, encoding="utf-8")
            changed += 1
            print(f"updated {rel}")
    print(f"{changed} file(s) updated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
