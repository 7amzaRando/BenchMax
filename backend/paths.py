"""Frozen-aware filesystem locations used by BenchMax.

Single source of truth for "where are my files?" — the Settings readout, the
benchmark data loader and the dataset scanner all derive their paths here, so
the UI never advertises a folder the loader cannot actually read.

Source install: ROOT is the repository, bundled and installed datasets both
live in ROOT/data, and benchmark definitions are loose .py files.

Standalone .exe (PyInstaller onefile): ROOT is %LOCALAPPDATA%\\BenchMax, the
bundled mini datasets are extracted to a per-launch _MEIPASS temp folder,
built-in benchmarks are compiled into the executable, and full datasets are
looked up in ROOT/data, the launch folder and next to the .exe.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from backend.config import EXE_DIR, ROOT


def is_frozen() -> bool:
    """True when running from the PyInstaller-built standalone executable."""
    return bool(getattr(sys, "frozen", False))


def bundled_data_dir() -> Path:
    """Folder holding bundled mini datasets (and the long-context corpus)."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", str(ROOT))) / "data"
    return ROOT / "data"


def dataset_install_dir() -> Path:
    """Persistent folder for full/user-installed datasets."""
    return ROOT / "data"


def _unique(paths) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        key = str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def dataset_load_dirs() -> list[Path]:
    """Directories the benchmark loader searches, highest priority first."""
    dirs = [bundled_data_dir()]
    if is_frozen():
        # In a onefile build the bundled (mini) datasets live in _MEIPASS.
        # Full datasets are persistent: ROOT/data is where the installer and
        # the dataset scan expect them, with the exe folder / launch folder as
        # manual-install fallbacks.
        dirs.append(dataset_install_dir())
        dirs.append(Path.cwd() / "data")
        if EXE_DIR:
            dirs.extend([EXE_DIR / "data", EXE_DIR.parent / "data"])
    return _unique(dirs)


def dataset_search_dirs() -> list[Path]:
    """Every directory that can hold datasets (loader, installer and scan).

    Must stay identical to :func:`dataset_load_dirs`: a folder the scanner
    reports as installed has to be readable by the benchmark loader too.
    """
    return list(dataset_load_dirs())


def app_path() -> Path:
    """The app itself: the .exe when frozen, the repo root from source."""
    return Path(sys.executable) if is_frozen() else ROOT


def builtin_benchmarks_dir() -> Path | None:
    """Loose benchmark definitions, or None when compiled into the .exe."""
    if is_frozen():
        return None
    p = Path(__file__).resolve().parent / "benchmarks"
    return p if p.is_dir() else None


def custom_benchmarks_dir() -> Path:
    return ROOT / "records" / "custom_benchmarks"


def records_dir() -> Path:
    return ROOT / "records"


def database_file() -> Path:
    return ROOT / "records" / "benchmax.db"


def _json_file_count(path: Path) -> int | None:
    if not path.is_dir():
        return None
    try:
        count = 0
        for root, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            count += sum(1 for name in files if name.lower().endswith(".json"))
        return count
    except OSError:
        return None


def _location(key: str, label: str, path: Path | None, kind: str,
              note: str = "", count_json: bool = False) -> dict:
    return {
        "key": key,
        "label": label,
        "path": str(path) if path is not None else None,
        "exists": bool(path and (path.is_dir() if kind == "dir" else path.is_file())),
        "kind": kind,
        "note": note,
        "file_count": _json_file_count(path) if count_json and path else None,
    }


def storage_locations() -> dict:
    """Resolved storage locations for the Settings "Show storage locations" panel."""
    frozen = is_frozen()
    bundled = bundled_data_dir()
    benchmarks = builtin_benchmarks_dir()
    exe_note = (
        "Unpacked from the .exe on each launch — temporary. Put full datasets in "
        "the Datasets folder below, next to BenchMax.exe, or in the launch folder."
        if frozen else
        "Quick-test datasets ship with the repository; full datasets go in Datasets."
    )
    return {
        "mode": "exe" if frozen else "source",
        "app_path": str(app_path()),
        "config_root": str(ROOT),
        "dataset_dirs": [str(p) for p in dataset_search_dirs()],
        "locations": [
            _location(
                "datasets", "Datasets (full / installed)", dataset_install_dir(), "dir",
                "Downloaded full datasets belong here." if not frozen else
                "Full datasets belong here; also searched next to the .exe and in the launch folder.",
                count_json=True,
            ),
            _location("bundled", "Bundled quick-test datasets", bundled, "dir", exe_note, count_json=True),
            _location(
                "benchmarks", "Built-in benchmarks", benchmarks,
                "dir" if benchmarks else "builtin",
                "Benchmark definitions shipping with the source checkout." if benchmarks else
                "Compiled into BenchMax.exe — there are no loose benchmark files to open.",
            ),
            _location("custom", "Custom benchmarks", custom_benchmarks_dir(), "dir",
                      "Your own JSON benchmark definitions."),
            _location("records", "Records & settings", records_dir(), "dir",
                      "Settings, tokens, logs, webhooks and generated exports."),
            _location("database", "Results database", database_file(), "file",
                      "Stop the server before copying this file (and its -wal/-shm sidecars)."),
            _location(
                "app", "BenchMax executable" if frozen else "BenchMax folder",
                app_path(), "file" if frozen else "dir",
                "The standalone executable you launched." if frozen else
                "The repository root — run.bat and the backend live here.",
            ),
        ],
    }


def openable_dir(key: str) -> Path | None:
    """Resolve a storage key to an existing directory, or None.

    Used by the open-folder endpoint: the client sends a key, never a path, so
    an arbitrary folder can never be opened through this route.
    """
    for loc in storage_locations()["locations"]:
        if loc["key"] == key and loc["kind"] == "dir" and loc["exists"] and loc["path"]:
            return Path(loc["path"])
    return None
