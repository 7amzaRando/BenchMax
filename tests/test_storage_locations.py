"""Storage-location readout: correct paths for source and .exe installs.

The Settings panel must never advertise a folder the benchmark loader cannot
actually read, so these tests cover the seam between backend.paths and the
dataset resolver as well as the API surface itself.
"""
import warnings
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

# same scoped ignore as tests/test_version_update.py: the anyio deprecation
# alias fires at import time and this repo runs with filterwarnings=error
with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message=".*BlockingPortal.*", category=DeprecationWarning)
    warnings.filterwarnings("ignore", message=".*httpx2.*")
    from fastapi.testclient import TestClient

import backend.paths as paths
from backend.config import ROOT


def _locs(data):
    return {loc["key"]: loc for loc in data["locations"]}


def test_source_locations_are_repo_paths():
    data = paths.storage_locations()
    assert data["mode"] == "source"
    locs = _locs(data)
    assert locs["datasets"]["path"] == str(ROOT / "data")
    assert locs["bundled"]["path"] == str(ROOT / "data")
    assert locs["benchmarks"]["kind"] == "dir"
    assert locs["benchmarks"]["path"] == str(ROOT / "backend" / "benchmarks")
    assert locs["custom"]["path"] == str(ROOT / "records" / "custom_benchmarks")
    assert locs["database"]["path"] == str(ROOT / "records" / "benchmax.db")
    assert locs["app"]["path"] == str(ROOT)
    assert data["dataset_dirs"][0] == str(ROOT / "data")


def test_frozen_locations_use_appdata_bundle_and_exe(tmp_path, monkeypatch):
    root = tmp_path / "appdata"
    exe = tmp_path / "bin"
    meipass = tmp_path / "mei"
    for d in (root / "data", root / "records", exe / "data", meipass / "data"):
        d.mkdir(parents=True)
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys._MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr("sys.executable", str(exe / "BenchMax.exe"))
    monkeypatch.setattr(paths, "ROOT", root)
    monkeypatch.setattr(paths, "EXE_DIR", exe)

    data = paths.storage_locations()
    assert data["mode"] == "exe"
    assert data["config_root"] == str(root)
    locs = _locs(data)
    assert locs["bundled"]["path"] == str(meipass / "data")
    assert locs["datasets"]["path"] == str(root / "data")
    assert locs["benchmarks"] == {
        "key": "benchmarks", "label": "Built-in benchmarks", "path": None,
        "exists": False, "kind": "builtin",
        "note": "Compiled into BenchMax.exe — there are no loose benchmark files to open.",
        "file_count": None,
    }
    assert locs["app"]["path"] == str(exe / "BenchMax.exe")
    assert data["dataset_dirs"][:2] == [str(meipass / "data"), str(root / "data")]
    assert str(exe / "data") in data["dataset_dirs"]


def test_frozen_loader_reads_persistent_dataset_folder(tmp_path, monkeypatch):
    """Regression: the loader used to ignore ROOT/data in a onefile build while
    the dataset scanner reported files there as installed."""
    from backend.benchmarks.base import resolve_data_file

    root = tmp_path / "appdata"
    exe = tmp_path / "bin"
    meipass = tmp_path / "mei"
    for d in (root / "data", exe / "data", meipass / "data"):
        d.mkdir(parents=True)
    dataset = root / "data" / "toy_full.json"
    dataset.write_text("[]", encoding="utf-8")
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys._MEIPASS", str(meipass), raising=False)
    monkeypatch.setattr("sys.executable", str(exe / "BenchMax.exe"))
    monkeypatch.setattr(paths, "ROOT", root)
    monkeypatch.setattr(paths, "EXE_DIR", exe)

    assert resolve_data_file(__file__, "toy_full.json") == str(dataset)


def test_full_run_never_falls_back_to_mini(monkeypatch):
    """A missing full dataset must fail clearly, not silently run 5 mini
    samples under the full benchmark name (which finishes COMPLETED)."""
    from unittest.mock import MagicMock
    from backend.benchmarks.mmlu_pro import MMLUProBenchmark

    bench = MMLUProBenchmark(MagicMock(), MagicMock())
    monkeypatch.setattr(
        "backend.benchmarks.base.resolve_data_file",
        lambda _file, name: "mini.json" if "mini" in name else None)
    with pytest.raises(FileNotFoundError) as exc:
        bench._resolve_dataset("toy_full.json")
    assert "toy_full.json" in str(exc.value)


def test_storage_locations_endpoint():
    from backend.main import app
    client = TestClient(app, base_url="http://127.0.0.1")
    response = client.get("/api/storage/locations")
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] in ("source", "exe")
    assert {"datasets", "bundled", "benchmarks", "custom", "records", "database", "app"} == set(_locs(body))


def test_open_folder_rejects_unknown_key_and_remote_callers():
    import backend.api as api_mod

    class Req:
        client = SimpleNamespace(host="192.168.0.5")

    with pytest.raises(HTTPException) as exc:
        api_mod.api_storage_open(Req(), api_mod.StorageOpenBody(key="datasets"))
    assert exc.value.status_code == 403

    class LocalReq:
        client = SimpleNamespace(host="127.0.0.1")

    with pytest.raises(HTTPException) as exc:
        api_mod.api_storage_open(LocalReq(), api_mod.StorageOpenBody(key="../../Windows"))
    assert exc.value.status_code == 400


def test_open_folder_uses_allowlisted_directory(tmp_path, monkeypatch):
    import backend.api as api_mod

    root = tmp_path / "appdata"
    (root / "records").mkdir(parents=True)
    monkeypatch.setattr(paths, "ROOT", root)
    opened = []
    # The OS launch itself lives in backend.ops.shell; the router only wires it.
    monkeypatch.setattr(api_mod, "open_folder", lambda p: opened.append(str(p)))

    class Req:
        client = SimpleNamespace(host="127.0.0.1")

    result = api_mod.api_storage_open(Req(), api_mod.StorageOpenBody(key="records"))
    assert result == {"status": "ok", "path": str(root / "records")}
    assert opened == [str(root / "records")]


def test_dataset_search_dirs_superset_load_dirs(monkeypatch):
    assert set(paths.dataset_search_dirs()) == set(paths.dataset_load_dirs())


def test_json_file_count_is_recursive(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "a.json").write_text("[]")
    sub = tmp_path / "data" / "sub"
    sub.mkdir()
    (sub / "b.json").write_text("[]")
    (sub / "c.txt").write_text("x")
    assert paths._json_file_count(tmp_path / "data") == 2
