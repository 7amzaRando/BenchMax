#!/usr/bin/env python3
"""Detect drift between the REST API contract and its hand-maintained clients.

BenchMax has no generated client: ``cli.py``, ``mcp_server.py`` and the React
frontend each spell API paths by hand. When a new backend route is added (or a
client path is mistyped) nothing fails until that endpoint is used. This tool
compares the paths in ``app.openapi()`` against path strings extracted from the
client sources and exits non-zero when either side has unexplained drift.

Normalization is deliberately conservative: ``{param}``, ``${param}`` and
``{param:path}`` all become ``{}``; query strings are dropped; the frontend's
``/api`` base prefix is added to its relative paths; the ``/api/v1`` mirror is
folded onto the canonical path. Only literal path strings are considered, so
comment prose and arbitrary strings are ignored.

Run with:  python scripts/check_api_client_drift.py
"""

from __future__ import annotations

import argparse
import io
import re
import sys
import tokenize
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Paths intentionally outside the client contract, with the reason for each.
# Prefix entries (ending in "/") also cover their descendants.
ALLOWLIST: dict[str, str] = {
    "/api/health": "liveness probe, not a resource contract",
    "/api/shutdown": "admin-only local action; remote clients must not call it",
    "/api/diag/": "diagnostics gated by ENABLE_DIAG=False, not a public route",
    "/mcp": "Streamable-HTTP MCP mount, outside the REST router",
    "/": "SPA catch-all fallback, not an API route",
    "/api/run/{}/{}": (
        "MCP control_run() fills the last placeholder with pause|resume|halt at "
        "runtime; all three concrete routes exist"
    ),
}

# Replacements applied to TypeScript source before literal extraction. Quoting
# inside an interpolation (e.g. `${x === 'MD' ? 'CSV' : x}`) would otherwise
# terminate the surrounding template literal early.
_TS_BASE = re.compile(r"\$\{BASE\}")
_TS_QUERY_VAR = re.compile(r"\$\{(?:q|query|qs)\}")
_TS_INTERP = re.compile(r"\$\{[^}]*\}")
_TS_STRING = re.compile(r"(?P<q>['\"`])(?P<body>(?:\$\{BASE\})?/[^\s'\"`]*)(?P=q)")
_PARAM = re.compile(r"\$\{[^}]*\}|(?<!\{)\{[^{}]*\}(?!\})")
_VALID_PATH = re.compile(r"/api/[A-Za-z0-9_.\-/{}\[\]]+")


@lru_cache(maxsize=1)
def _default_app() -> Any:
    """Import the FastAPI app lazily so importing this module for tests is cheap."""
    from backend.main import app

    return app


def _canonicalize(raw: str) -> str | None:
    """Turn one extracted path string into its normalized ``/api/...`` form."""
    raw = raw.strip()
    raw = _TS_BASE.sub("", raw)
    raw = _TS_QUERY_VAR.sub("", raw)
    raw = _PARAM.sub("{}", raw)
    raw = raw.split("?", 1)[0].rstrip("/")
    if not raw.startswith("/") or raw in {"/", "/api"}:
        return None  # base constant / SPA fallback, not an endpoint
    if raw.startswith("/api/v1/"):
        raw = "/api" + raw[len("/api/v1") :]
    if not raw.startswith("/api/"):
        raw = "/api" + raw
    if not _VALID_PATH.fullmatch(raw):
        return None
    return raw


def normalize_backend_path(path: str) -> str:
    """Normalize an OpenAPI path the same way client literals are normalized."""
    result = re.sub(r"\{[^}]*\}", "{}", path).split("?", 1)[0].rstrip("/")
    if result.startswith("/api/v1/"):
        result = "/api" + result[len("/api/v1") :]
    return result


def extract_python_paths(source: str) -> set[str]:
    """Extract API path literals from a Python client (including f-strings)."""
    found: set[str] = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type != tokenize.STRING:
            continue
        text = token.string
        i = 0
        while i < len(text) and text[i] in "rRuUbBfF":
            i += 1
        quote = text[i : i + 3] if text[i : i + 3] in ('"""', "'''") else text[i : i + 1]
        body = text[i + len(quote) : len(text) - len(quote)]
        if "/api/" not in body:
            continue
        canonical = _canonicalize(body)
        if canonical:
            found.add(canonical)
    return found


def extract_ts_paths(source: str) -> set[str]:
    """Extract API path literals from TypeScript/TSX (quotes or backticks)."""
    prepared = _TS_QUERY_VAR.sub("", _TS_BASE.sub("", source))
    prepared = _TS_INTERP.sub("{}", prepared)
    found: set[str] = set()
    for match in _TS_STRING.finditer(prepared):
        canonical = _canonicalize(match.group("body"))
        if canonical:
            found.add(canonical)
    return found


def _is_allowed(path: str) -> bool:
    return path in ALLOWLIST or any(
        path.startswith(prefix)
        for prefix in ALLOWLIST
        if prefix.endswith("/") and len(prefix) > 1
    )


@dataclass(frozen=True)
class DriftReport:
    backend_paths: frozenset[str]
    client_paths: frozenset[str]
    unreferenced_backend: tuple[str, ...]
    orphan_client: tuple[str, ...]

    @property
    def has_drift(self) -> bool:
        return bool(self.unreferenced_backend or self.orphan_client)

    def render(self) -> str:
        lines = [
            "API client drift report",
            f"  Backend routes (OpenAPI): {len(self.backend_paths)}",
            f"  Client path references:   {len(self.client_paths)}",
            "",
            f"  Backend routes with no client reference: {len(self.unreferenced_backend)}",
        ]
        lines += [f"    - {p}" for p in self.unreferenced_backend]
        lines.append(f"  Client references with no backend route: {len(self.orphan_client)}")
        lines += [f"    - {p}" for p in self.orphan_client]
        if self.has_drift:
            lines.append(
                "  RESULT: unexplained drift detected "
                f"({len(self.unreferenced_backend)} backend-only, "
                f"{len(self.orphan_client)} client-only)"
            )
        else:
            lines.append("  RESULT: OK - no unexplained drift")
        return "\n".join(lines)


def analyze(
    app_obj: Any | None = None,
    sources: Mapping[str, str] | None = None,
    root: Path = REPO_ROOT,
) -> DriftReport:
    """Compare the API contract with client path literals.

    ``sources`` optionally maps relative file paths (e.g. ``"cli.py"`` or
    ``"frontend/src/lib/api.ts"``) to source text, overriding what is read from
    disk. This makes the check testable without mutating the working tree.
    """
    sources = sources or {}
    app_obj = app_obj if app_obj is not None else _default_app()
    backend = {
        normalize_backend_path(path)
        for path in app_obj.openapi().get("paths", {})
        if re.sub(r"\{[^}]*\}", "{}", path).startswith("/")
    }

    def read(rel: str) -> str:
        if rel in sources:
            return sources[rel]
        return (root / rel).read_text(encoding="utf-8")

    client = extract_python_paths(read("cli.py")) | extract_python_paths(
        read("mcp_server.py")
    )

    if any(key.startswith("frontend/") for key in sources):
        frontend_files = [
            Path(key) for key in sources if key.startswith("frontend/") and key.endswith((".ts", ".tsx"))
        ]
    else:
        frontend_files = [
            path.relative_to(root)
            for path in (root / "frontend" / "src").rglob("*")
            if path.suffix in {".ts", ".tsx"}
            and not {"test", "__tests__"} & set(path.relative_to(root).parts)
        ]
    for rel in frontend_files:
        client |= extract_ts_paths(read(str(rel).replace("\\", "/")))

    backend -= {p for p in backend if _is_allowed(p)}
    client -= {p for p in client if _is_allowed(p)}

    return DriftReport(
        backend_paths=frozenset(backend),
        client_paths=frozenset(client),
        unreferenced_backend=tuple(sorted(backend - client)),
        orphan_client=tuple(sorted(client - backend)),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT,
        help="project root (default: repository containing this script)",
    )
    args = parser.parse_args(argv)
    report = analyze(root=args.root)
    print(report.render())
    return 1 if report.has_drift else 0


if __name__ == "__main__":
    sys.exit(main())
