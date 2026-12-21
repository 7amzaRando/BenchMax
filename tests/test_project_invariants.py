"""Project-wide audit invariants — the mechanical anti-skip net, extended
beyond the benchmark/scoring layer (COC rules 25-34).

Cross-layer consistency checks that catch the class of bug a unit test can
never see: config says X but the code maps Y, the UI calls an endpoint that
doesn't exist, a dataset that was renamed benchmarks the wrong file.
"""
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _read(p):
    return (ROOT / p).read_text(encoding="utf-8")


def _config():
    import ast

    from backend import config as config_mod

    tree = ast.parse(_read("backend/config.py"))
    out = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    try:
                        out[t.id] = ast.literal_eval(node.value)
                    except Exception:
                        pass
    # BENCHMARKS/BENCHMARK_META/DATASETS are derived views of
    # BENCHMARK_REGISTRY, not literal assignments, so read them live.
    for key in ("BENCHMARKS", "BENCHMARK_META", "DATASETS"):
        if key not in out and hasattr(config_mod, key):
            out[key] = getattr(config_mod, key)
    return out


def test_benchmark_registry_entries_are_complete():
    """The single declarative registry: every entry carries everything the
    derived views need, and names are unique."""
    from backend.config import BENCHMARK_REGISTRY

    names = [entry.name for entry in BENCHMARK_REGISTRY]
    assert len(names) == len(set(names)), "duplicate names in BENCHMARK_REGISTRY"
    for entry in BENCHMARK_REGISTRY:
        assert entry.label and entry.category and entry.short, entry.name
        assert entry.samples > 0, entry.name
        assert entry.module.startswith("backend.benchmarks."), entry.name
        assert entry.class_name, entry.name
        if not entry.runtime_generated:
            assert entry.dataset, f"{entry.name}: no dataset declared"


# ---------------------------------------------------------------- A: registry

def test_every_config_benchmark_has_a_class():
    from backend.ops.bench import BENCHMARK_CLASSES

    cfg = _config()
    names = [name for _, name in cfg["BENCHMARKS"]]
    assert len(names) == len(set(names)), "duplicate benchmark entries in BENCHMARKS"
    missing = [n for n in names if n not in BENCHMARK_CLASSES]
    assert not missing, f"BENCHMARKS with no BENCHMARK_CLASSES entry: {missing}"


def test_benchmark_count_and_sample_total():
    from backend.config import BENCHMARK_META

    cfg = _config()
    assert len(cfg["BENCHMARKS"]) == 39
    assert sum(v["samples"] for v in BENCHMARK_META.values()) == 43521


def test_every_mapped_class_is_in_config():
    from backend.ops.bench import BENCHMARK_CLASSES

    cfg = _config()
    names = {name for _, name in cfg["BENCHMARKS"]}
    orphans = [k for k in BENCHMARK_CLASSES if k not in names]
    assert not orphans, f"BENCHMARK_CLASSES with no config entry: {orphans}"


def test_instantiated_classes_exist():
    import importlib

    from backend.ops.bench import BENCHMARK_CLASSES

    for name, (mod, cls) in BENCHMARK_CLASSES.items():
        module = importlib.import_module(mod)
        assert hasattr(module, cls), f"{name}: {mod}.{cls} vanished"


def test_datasets_config_covers_every_benchmark_and_files_exist():
    cfg = _config()
    datasets = cfg["DATASETS"]
    names = [name for _, name in cfg["BENCHMARKS"]]
    missing_entries = [n for n in names if n not in datasets]
    assert not missing_entries, f"benchmarks with no DATASETS config: {missing_entries}"
    for name, (paths, fetch) in datasets.items():
        fulls = paths if isinstance(paths, list) else [paths]
        missing = [p for p in fulls if not (ROOT / p).exists()]
        if missing:
            assert fetch, (
                f"{name}: {missing} missing and no fetch script configured"
            )
    for name, (_, fetch) in datasets.items():
        if fetch:
            assert (ROOT / fetch).exists(), f"{name}: fetch script not found: {fetch}"


def _sid(sample):
    return sample.get("task_id") or sample.get("key") or sample.get("id")


def _load_full(p):
    """Parse a dataset JSON if it's small enough to parse cheaply."""
    if not p.exists() or p.stat().st_size > 60_000_000:
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def test_mini_datasets_are_subsets_of_full():
    cfg = _config()
    for name, (paths, _) in cfg["DATASETS"].items():
        fulls = paths if isinstance(paths, list) else [paths]
        full = next((p for p in fulls if p.endswith("_full.json")), None)
        mini = next((p.replace("_full.json", "_mini.json") for p in fulls if p.endswith("_full.json")), None)
        fj = _load_full(ROOT / full) if full else None
        if fj is None:
            continue  # too big or absent — covered by the existence test
        mp = ROOT / mini
        if not mp.exists():
            continue
        mj = json.loads(mp.read_text(encoding="utf-8"))
        full_ids = {_sid(s) for s in fj}
        assert all(_sid(s) in full_ids for s in mj), (
            f"{name}: mini task_ids not in full dataset"
        )


def test_full_dataset_ids_are_unique():
    cfg = _config()
    for name, (paths, _) in cfg["DATASETS"].items():
        fulls = paths if isinstance(paths, list) else [paths]
        full = next((p for p in fulls if p.endswith("_full.json")), None)
        fj = _load_full(ROOT / full) if full else None
        if fj is None:
            continue
        ids = [_sid(s) for s in fj]
        assert len(ids) == len(set(ids)), f"{name}: duplicate ids in full dataset"


def test_runtime_generated_flags_exist_for_ruler_and_niahs():
    cfg = _config()
    assert callable(cfg.get("is_runtime_generated")) or "is_runtime_generated" in _read("backend/config.py")


# ---------------------------------------------------------------- B: parity

def _norm_path(p: str) -> str:
    p = p.split("?")[0].split("#")[0]
    p = re.sub(r"\{[^}]*\}", "{}", p)           # {run_id}, {task_id:path}
    p = re.sub(r"\$\{[^}]*\}", "{}", p)         # ${encodeURIComponent(x)}
    p = re.sub(r"([A-Za-z0-9_-])\{\}", r"\1", p)  # "poll{}" = path + inline query concat
    p = re.sub(r"/+", "/", p)
    return p.rstrip("/") or "/"


def _backend_routes():
    src = _read("backend/api.py")
    routes = {"/api/health", "/api/shutdown"}   # main.py
    for m in re.finditer(r'@router\.(get|post|delete|patch|put)\("([^"]+)"', src):
        routes.add(_norm_path("/api/" + m.group(2)))
    return routes


def _client_refs():
    refs = set()
    backend = _backend_routes()
    for p in (ROOT / "frontend" / "src").rglob("*"):
        if p.suffix not in (".ts", ".tsx") or ".test." in p.name:
            continue
        src = p.read_text(encoding="utf-8")
        for m in re.finditer(r"fetchJson(?:<[^>]*>)?\(\s*[\"'`]([^\"'`]+)[\"'`]", src):
            p2 = m.group(1)
            refs.add(_norm_path(p2 if p2.startswith("/api/") else "/api" + p2))
        for m in re.finditer(r"[\"'`](/api/[^\"'`\s?]+)", src):
            refs.add(_norm_path(m.group(1)))
        # BASE-relative string literals (the api.ts helpers prepend "/api"):
        # keep every literal whose resolution matches a real backend route.
        for m in re.finditer(r"[\"'`](/[^\"'`]*)[\"'`]", src):
            p2 = _norm_path("/api" + m.group(1))
            if p2 in backend:
                refs.add(p2)
        for m in re.finditer(r"\$\{BASE\}(/[^\"'`\s?]*)", src):
            refs.add(_norm_path("/api" + m.group(1)))
    for f in ("cli.py", "mcp_server.py"):
        src = _read(f)
        for m in re.finditer(r"[\"'`](/api/[^\"'`\s?]+)", src):
            refs.add(_norm_path(m.group(1)))
    return refs


# Dynamic f-string URL: control_run validates action ∈ {pause, resume, halt}.
DYNAMIC_ALLOWED = {"/api/run/{}/{}"}


def test_every_client_reference_has_a_backend_route():
    backend = _backend_routes()
    src = _read("mcp_server.py")
    assert 'action not in ("pause", "resume", "halt")' in src, (
        "mcp_server.control_run validator vanished — /api/run/{id}/{action} is no longer constrained"
    )
    dead = sorted(c for c in _client_refs() if c not in backend and c not in DYNAMIC_ALLOWED)
    assert not dead, f"client calls with no backend route: {dead}"


def test_every_backend_route_is_called():
    backend = _backend_routes()
    client = _client_refs()
    uncalled = sorted(b for b in backend if b not in client)
    assert not uncalled, (
        "backend routes nothing calls (add client integration or whitelist with a reason): "
        f"{uncalled}"
    )


def test_client_route_probe_is_registered_on_app():
    """Behavioural pair for the source-text route roster: real route objects."""
    from backend.main import app
    # This FastAPI version keeps included routers opaque in app.routes, so use
    # the generated OpenAPI schema — the contract clients actually see.
    paths = set(app.openapi()["paths"])
    for path in ("/api/run/start", "/api/poll", "/api/poll/stream",
                 "/api/model-queue/active", "/api/run/{run_id}/retry-failed",
                 "/api/docker/build"):
        assert path in paths, f"client-facing route absent from the live app: {path}"


# ------------------------------------------------------- C: hygiene & safety

def test_no_bare_except_in_backend():
    offenders = []
    for p in (ROOT / "backend").rglob("*.py"):
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if re.match(r"\s*except\s*:\s*(#.*)?$", line):
                offenders.append(f"{p}:{n}: {line.strip()[:100]}")
    assert not offenders, "bare except found:\n" + "\n".join(offenders)


def test_no_statement_position_print_in_backend():
    offenders = []
    for p in (ROOT / "backend").rglob("*.py"):
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if re.match(r"\s*print\(", line):
                offenders.append(f"{p}:{n}: {line.strip()[:100]}")
    assert not offenders, "print() used in backend (use logging):\n" + "\n".join(offenders)


def test_fetch_scripts_never_install_packages_at_runtime():
    """Fetch scripts must fail with a clear error, never mutate the venv.

    A runtime ``pip install`` can upgrade or unpin packages the app depends
    on and fails silently offline. The fixed pattern is fetch_gaia.py's
    SystemExit message, which points at the venv command instead.
    """
    offenders = []
    for p in (ROOT / "scripts").glob("fetch_*.py"):
        for n, line in enumerate(
                p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if "pip" in line and "install" in line and ".venv" not in line:
                offenders.append(f"{p.name}:{n}: {line.strip()[:100]}")
    assert not offenders, (
        "runtime pip install in fetch script:\n" + "\n".join(offenders))


def test_lan_auth_open_prefixes_do_not_widen():
    src = _read("backend/main.py")
    m = re.search(r"_OPEN_PREFIXES\s*=\s*\(([^)]*)\)", src)
    assert m, "LAN auth allowlist removed from main.py"
    prefixes = [p.strip().strip('"\'') for p in m.group(1).split(",") if p.strip()]
    assert set(prefixes) <= {"/api/health", "/api/auth/"}, (
        f"LAN auth open prefix widened to {prefixes}"
    )


def test_database_wal_mode_enabled():
    src = _read("backend/database.py")
    assert "PRAGMA journal_mode=WAL" in src, "WAL mode setup gone from database.py"


def test_database_metadata_has_required_tables_and_cascade():
    from backend.database import Base

    assert {"runs", "results", "run_telemetry"} <= set(Base.metadata.tables)
    table = Base.metadata.tables["results"]
    fks = [fk for fk in table.foreign_keys] if hasattr(table, "foreign_keys") else list(table.c.run_id.foreign_keys)
    assert any(fk.column.table.name == "runs" for fk in fks), "results.run_id lost its FK to runs"


SECRET_PATTERNS = {
    "openai sk-": re.compile(r"sk-(?!ant)[A-Za-z0-9_-]{16,}"),
    "anthropic sk-ant-": re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}"),
    "github ghp_": re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    "github fine-grained": re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    "slack": re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    "aws AKIA": re.compile(r"AKIA[0-9A-Z]{16}"),
    "gcp AIza": re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    "hf_ token": re.compile(r"hf_[A-Za-z0-9]{20,}"),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}
SECRET_SCAN_DIRS = ("backend", "frontend/src", "scripts", "cli.py", "mcp_server.py", "site")


def test_no_secret_literals_in_source():
    offenders = []
    for root in SECRET_SCAN_DIRS:
        rp = ROOT / root
        files = [rp] if rp.is_file() else rp.rglob("*")
        for p in files:
            if not p.is_file() or p.suffix not in (".py", ".ts", ".tsx", ".js", ".jsx", ".json", ".yml", ".yaml", ".toml", ".md"):
                continue
            if any(part in ("node_modules", ".next", ".venv") for part in p.parts):
                continue
            text = p.read_text(encoding="utf-8", errors="ignore")
            for label, pat in SECRET_PATTERNS.items():
                if pat.search(text):
                    offenders.append(f"{p.relative_to(ROOT)}: {label}")
    assert not offenders, "possible secrets committed:\n" + "\n".join(offenders)


# -------------------------------------------------------------- D: docs/meta

def test_shipped_version_sources_agree():
    """Version strings that ship must agree without any local-only docs.

    PROJECT_STATE.md and CHANGELOG.md are deliberately kept out of git (local
    release notes), so a clean checkout cannot check them. The three shipped
    sources can be, and a release that forgets one of them is the actual bug
    this class of test exists to catch.
    """
    from backend import version as backend_version

    pkg = json.loads(_read("frontend/package.json"))["version"]
    assert backend_version.__version__ == pkg, (
        f"backend/version.py {backend_version.__version__} != frontend/package.json {pkg}"
    )
    m = re.search(r"APP_VERSION\s*=\s*'([^']+)'", _read("frontend/src/lib/version.ts"))
    assert m, "frontend/src/lib/version.ts lost APP_VERSION"
    assert m.group(1) == pkg, f"APP_VERSION {m.group(1)} != frontend/package.json {pkg}"


def test_generated_doc_blocks_are_current():
    """Registry-derived doc facts must match the code (run scripts/gen_docs.py)."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "gen_docs", ROOT / "scripts" / "gen_docs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    problems = module.check()
    assert not problems, "\n".join(problems)


def test_site_benchmark_catalogue_matches_registry():
    """The marketing site's catalogue must not drift from the backend registry."""
    from backend.config import BENCHMARK_REGISTRY

    src = _read("site/src/lib/benchmarks-data.ts")
    blocks = re.findall(r"\n  \{\n(.*?)\n  \},", src, re.S)
    # The site keeps historical display names; only these aliases are allowed.
    aliases = {"AIME 2026": "AIME"}
    registry = {e.name: e for e in BENCHMARK_REGISTRY}
    seen = set()
    for block in blocks:
        name = re.search(r"^\s{4}name: '([^']+)'", block, re.M).group(1)
        canonical = aliases.get(name, name)
        assert canonical in registry, f"site benchmark not in registry: {name}"
        entry = registry[canonical]
        samples = int(re.search(r"^\s{4}samples: (\d+)", block, re.M).group(1))
        assert samples == entry.samples, f"{name}: site {samples} != registry {entry.samples}"
        docker = re.search(r"^\s{4}docker: (true|false)", block, re.M).group(1) == "true"
        assert docker == entry.docker, f"{name}: docker flag differs"
        assert ("dockerPartial" in block) == bool(entry.docker_partial), name
        seen.add(canonical)
    assert seen == set(registry), f"site catalogue missing: {sorted(set(registry) - seen)}"


def test_project_map_html_is_generated_from_markdown():
    """The standalone map page must be a build artifact of PROJECT_MAP.md."""
    html_path = ROOT / "docs" / "PROJECT_MAP.html"
    md_path = ROOT / "docs" / "PROJECT_MAP.md"
    if not html_path.exists():
        pytest.skip("PROJECT_MAP.html not generated in this checkout")
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "gen_project_map_html", ROOT / "scripts" / "gen_project_map_html.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert html_path.read_text(encoding="utf-8") == module.render(
        md_path.read_text(encoding="utf-8")), (
        "PROJECT_MAP.html is stale - run: python scripts/gen_project_map_html.py")


def test_changelog_unreleased_bullets_stay_short():
    """COC rule 17: one line per item, ~140 chars, for new entries.

    Only the [Unreleased] section is enforced - shipped sections are history.
    CHANGELOG.md is local-only, so this skips on a clean checkout.
    """
    path = ROOT / "CHANGELOG.md"
    if not path.exists():
        pytest.skip("CHANGELOG.md is local-only (not tracked)")
    offenders = []
    in_section = False
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith("## "):
            in_section = line.startswith("## [Unreleased]")
            continue
        if in_section and line.startswith("- ") and len(line) > 140:
            offenders.append(f"CHANGELOG.md:{n}: {len(line)} chars")
    assert not offenders, "changelog bullets over 140 chars:\n" + "\n".join(offenders)


def test_project_state_and_changelog_agree_on_latest_version():
    # Local-only files: present in the maintainer's tree, absent in CI.
    if not (ROOT / "PROJECT_STATE.md").exists() or not (ROOT / "CHANGELOG.md").exists():
        pytest.skip("PROJECT_STATE.md / CHANGELOG.md are local-only (not tracked)")
    ps = _read("PROJECT_STATE.md")
    m = re.search(r"Latest release:\*\*\s*v?([0-9]+\.[0-9]+\.[0-9]+)", ps)
    assert m, "PROJECT_STATE.md lost its 'Latest release' marker"
    latest = m.group(1)
    changelog = _read("CHANGELOG.md")
    assert re.search(rf"^## v{re.escape(latest)}\b", changelog, re.MULTILINE), (
        f"CHANGELOG.md has no section for the latest release v{latest}"
    )
    assert "## [Unreleased]" in changelog, "CHANGELOG lost its [Unreleased] section"

# ------------------------------------------- E: API response contracts


def test_model_queue_state_never_leaks_credentials():
    """GET /api/model-queue/active is polled by the UI, CLI and LAN users — it
    must never carry provider credentials."""
    from backend.ops import modelqueue

    src = Path(modelqueue.__file__).read_text(encoding="utf-8")
    # The public reader pops credential keys defensively...
    assert 'state.pop("api_key"' in src
    assert 'state.pop("api_url"' in src
    # ...and the fresh-state builder never stores them.
    state = modelqueue._fresh_model_queue_state("q", [("model-x", ["HumanEval"])])
    assert "api_key" not in state
    assert "api_url" not in state
    # The shared module-level state (returned verbatim pre-fix) stays clean.
    from backend.ops.state import _model_queue_state
    assert "api_key" not in _model_queue_state
    assert "api_url" not in _model_queue_state


def test_model_queue_active_response_has_no_credentials():
    """Behavioural pair: poison the shared state and probe the real public API."""
    import asyncio
    from httpx import AsyncClient, ASGITransport
    from backend.main import app
    from backend.ops.state import _model_queue_state

    saved = dict(_model_queue_state)
    _model_queue_state.update({
        "queue_id": "q1", "models": ["m"], "status": "active",
        "api_key": "supersecret", "api_url": "http://secret.invalid/v1",
    })
    try:
        async def go():
            async with AsyncClient(transport=ASGITransport(app=app),
                                   base_url="http://127.0.0.1") as c:
                return (await c.get("/api/model-queue/active")).json()

        body = asyncio.run(go())
        assert body.get("queue_id") == "q1"
        assert "api_key" not in body and "api_url" not in body
        assert "supersecret" not in json.dumps(body)
    finally:
        _model_queue_state.clear()
        _model_queue_state.update(saved)


def test_sample_meta_route_is_not_shadowed_by_task_path_route():
    """GET /runs/{id}/samples/{sample_id}/meta must match before the generic
    {task_id:path} route (Starlette matches in registration order)."""
    from starlette.routing import Match
    from backend.api import router

    scope = {"type": "http", "method": "GET",
             "path": "/runs/1/samples/5/meta", "root_path": ""}
    matching = [r.path for r in router.routes if r.matches(scope)[0] == Match.FULL]
    assert matching[0] == "/runs/{run_id}/samples/{sample_id}/meta", matching


def test_api_v1_is_a_frozen_snapshot():
    """New /api endpoints must not leak into the /api/v1 compatibility prefix."""
    from starlette.routing import Route
    from backend.api import api_v1_router, router

    assert api_v1_router.routes is not router.routes
    assert [r.path for r in api_v1_router.routes] == [r.path for r in router.routes]
    router.routes.append(Route("/__snapshot_probe__", lambda request: None))
    try:
        assert all(r.path != "/__snapshot_probe__" for r in api_v1_router.routes)
    finally:
        router.routes.pop()

