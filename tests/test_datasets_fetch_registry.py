"""Fetcher registry invariants (BM-AUD-020a/c) and wrapper-script checks."""
import importlib.util
import inspect
import subprocess
import sys
from pathlib import Path

import pytest

from backend.config import BENCHMARK_REGISTRY, DATASETS
from backend.datasets_fetch import (
    FETCHERS, Fetcher, ensure_loaded, fetcher_availability, register,
)

ROOT = Path(__file__).resolve().parents[1]
_BUNDLED_NOT_FETCHED = {"data/niahs_full.json"}  # shipped bundled; its fetch script only writes the corpus


@pytest.fixture(scope="module", autouse=True)
def _registry():
    return ensure_loaded()


def test_every_fetchable_dataset_has_a_fetcher():
    fetchable = {e.name for e in BENCHMARK_REGISTRY if e.fetch}
    assert fetchable <= set(FETCHERS), (
        f"missing fetchers: {sorted(fetchable - set(FETCHERS))}")


def test_fetcher_keys_match_fetchable_benchmarks():
    fetchable = {e.name for e in BENCHMARK_REGISTRY if e.fetch}
    assert set(FETCHERS) == fetchable


def test_fetcher_outputs_cover_dataset_files():
    for name, fetcher in FETCHERS.items():
        dataset_files = DATASETS[name][0]
        files = dataset_files if isinstance(dataset_files, list) else [dataset_files]
        for f in files:
            if f in _BUNDLED_NOT_FETCHED:
                continue
            assert f in fetcher.outputs, f"{name}: {f} not in fetcher outputs {fetcher.outputs}"
        assert fetcher.outputs, f"{name}: fetcher declares no outputs"
        # The legacy script path recorded on the fetcher must be the
        # config's fetch script for this benchmark.
        entry = next(e for e in BENCHMARK_REGISTRY if e.name == name)
        assert fetcher.script == entry.fetch


def test_fetchers_have_the_documented_signature():
    for name, fetcher in FETCHERS.items():
        params = list(inspect.signature(fetcher.fetch).parameters)
        assert params == ["target_dir", "hf_token", "progress", "cancel"], (
            f"{name}: fetch params {params}")


def test_registry_imports_no_optional_deps():
    """Importing the registry must stay import-light (frozen startup smoke)."""
    code = (
        "import sys\n"
        "from backend.datasets_fetch import ensure_loaded\n"
        "ensure_loaded()\n"
        "leaked = [m for m in ('datasets', 'pyarrow', 'numpy') if m in sys.modules]\n"
        "print(','.join(leaked))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=str(ROOT),
        capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "", f"optional deps leaked at import: {out.stdout}"


def test_missing_optional_dep_reports_unavailable(monkeypatch):
    fake = Fetcher(name="FakeMissingDep", fetch=lambda *a: None,
                   requires=("definitely_missing_pkg_xyz_123",),
                   outputs=("data/fake.json",))
    monkeypatch.setitem(FETCHERS, "FakeMissingDep", fake)
    info = fetcher_availability("FakeMissingDep")
    assert info["registered"] and not info["available"]
    assert info["missing"] == ["definitely_missing_pkg_xyz_123"]
    assert "definitely_missing_pkg_xyz_123" in info["message"]


def test_spec_bundles_every_fetcher_module():
    spec = (ROOT / "benchmax.spec").read_text(encoding="utf-8")
    from backend.datasets_fetch import _REGISTRY
    modules = sorted({row[1] for row in _REGISTRY})
    for module in modules:
        assert f"'backend.datasets_fetch.{module}'" in spec, module
    assert "'backend.datasets_fetch.common'" in spec


def test_fetch_scripts_are_thin_wrappers():
    """Each legacy script delegates to its registered fetcher (no logic)."""
    for fetcher in FETCHERS.values():
        script = ROOT / fetcher.script
        text = script.read_text(encoding="utf-8")
        assert "ensure_loaded()" in text, fetcher.script
        assert "fetcher.fetch(" in text, fetcher.script
        assert "load_dataset" not in text, fetcher.script


def test_wrapper_module_imports_without_network():
    path = ROOT / "scripts" / "fetch_humaneval.py"
    spec = importlib.util.spec_from_file_location("fetch_humaneval_wrapper", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert callable(module.main)
