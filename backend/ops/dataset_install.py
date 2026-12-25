"""Dataset scan/install and HuggingFace token storage.

Split out of ``backend/ops/datasets.py`` (2026-12-16) together with
``backend/ops/providers.py``. ``datasets.py`` re-exports every name here so the
historical import surface (``from backend.ops.datasets import ...``) keeps
working.
"""

import asyncio
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

import pandas as pd

from backend.config import BENCH_NAMES, DATASETS
from backend.datasets_fetch.common import FetchCancelled, check_cancel
from backend.ops.errors import DatasetInstallError, InstallBusyError, InstallJobNotFoundError
from backend.ops.secrets import (
    _protect_secret, _read_secret, _harden_secret_file, _migrate_legacy_secret,
    write_secret_text,
)
from backend.paths import dataset_install_dir, dataset_search_dirs, records_dir


logger = logging.getLogger(__name__)

_dataset_scan_cache: pd.DataFrame | None = None
_dataset_scan_cache_time: float = 0.0
_DATASET_SCAN_CACHE_TTL = 30.0  # seconds

HF_TOKEN_FILE = records_dir() / ".hf_token"


def _dataset_files(rel_path) -> list:
    """Normalize a DATASETS path entry (str or list of str) into a list of paths."""
    if isinstance(rel_path, (list, tuple)):
        return list(rel_path)
    return [rel_path]


def _path_size(path: Path) -> int:
    """Total bytes for a file, or for every file under a directory."""
    try:
        if path.is_file():
            return path.stat().st_size
        if path.is_dir():
            total = 0
            for root, _dirs, fnames in os.walk(path):
                for fn in fnames:
                    try:
                        total += os.path.getsize(os.path.join(root, fn))
                    except OSError:
                        pass
            return total
    except OSError:
        pass
    return 0


def format_dataset_size(num_bytes: int) -> str:
    """Human-readable dataset size: '~1 MB' below a megabyte, then MB/GB."""
    if not num_bytes or num_bytes <= 0:
        return "—"
    mb = num_bytes / (1024 * 1024)
    if mb < 1:
        return "~1 MB"
    if mb < 10:
        return f"{mb:.1f} MB"
    if mb < 1024:
        return f"{mb:.0f} MB"
    return f"{mb / 1024:.2f} GB"


def _scan_datasets() -> pd.DataFrame:
    global _dataset_scan_cache, _dataset_scan_cache_time
    now = time.time()
    if _dataset_scan_cache is not None and (now - _dataset_scan_cache_time) < _DATASET_SCAN_CACHE_TTL:
        return _dataset_scan_cache

    import json as _json
    from backend.config import BENCHMARK_META
    rows = []
    for name, (rel_path, _) in DATASETS.items():
        files = _dataset_files(rel_path)
        sample_count = "—"
        total_bytes = 0
        found = True
        for f in files:
            resolved = _resolve_dataset_file(f)
            candidates = [resolved] if resolved is not None else []
            existing = resolved
            if existing is None:
                found = False
                break
            total_bytes += _path_size(existing)
            # Use static count from BENCHMARK_META when available (avoids reading 500 MB files).
            if sample_count == "—" and name in BENCHMARK_META:
                sample_count = f"{BENCHMARK_META[name]['samples']:,}"
            if sample_count == "—":
                for p in candidates:
                    if p.exists():
                        try:
                            # For small/medium files just count JSON length; for huge files this fallback is skipped above.
                            data = _json.loads(p.read_text(encoding="utf-8"))
                            sample_count = str(len(data)) if isinstance(data, list) else str(len(data.keys()))
                            # Normalise with commas
                            try:
                                sample_count = f"{int(sample_count):,}"
                            except Exception:
                                pass
                        except Exception:
                            logger.warning(f"Failed to read dataset file {p}", exc_info=True)
                            sample_count = "?"
                        break
        meta = BENCHMARK_META.get(name, {})
        rows.append({
            "Benchmark": name,
            "Installed": "✅" if found else "❌",
            "Samples": sample_count if found else "—",
            "Size": format_dataset_size(total_bytes) if found else "—",
            "Category": meta.get("category", "—"),
            "Docker": "🐳" if meta.get("docker") else ("◐" if meta.get("docker_partial") else ""),
            "Vision": "👁" if meta.get("vision") else "",
            "Short": meta.get("short", ""),
        })
    result = pd.DataFrame(rows)
    _dataset_scan_cache = result
    _dataset_scan_cache_time = now
    return result


_DEFAULT_FETCH_TIMEOUT = 3600  # seconds
# Above this size a JSON dataset is only structurally checked (truncation)
# instead of parsed fully: loading a 500 MB file just to validate it would
# spike memory during an active benchmark run.
_JSON_FULL_CHECK_MAX_BYTES = 64 * 1024 * 1024


def _fetch_timeout() -> int:
    """Download timeout for fetch scripts, overridable per deployment.

    The old hard 120 s killed LiveCodeBench (~587 MB), MMMU-Pro images, the
    19 BFCL files and GAIA mid-download. BENCHMAX_DATASET_FETCH_TIMEOUT is in
    seconds; invalid/non-positive values fall back to the generous default.
    """
    raw = os.environ.get("BENCHMAX_DATASET_FETCH_TIMEOUT", "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_FETCH_TIMEOUT
    return value if value > 0 else _DEFAULT_FETCH_TIMEOUT


def _candidate_paths(rel_file: str) -> list[Path]:
    """Every location a dataset rel-path may live, via backend.paths only.

    ``dataset_search_dirs()`` yields data directories (bundled, install,
    launch, exe-adjacent); a rel-path like ``data/x.json`` resolves inside
    each, and any other rel-path (``.aider-bench/...``) resolves against
    each search dir's parent. ROOT is the install dir's parent in both
    source and frozen layouts, so this covers the historical candidates
    without hardcoding ROOT/cwd/_MEIPASS here (BM-AUD-020c).
    """
    rel = str(rel_file).replace("\\", "/")
    candidates: list[Path] = []
    seen: set[str] = set()
    for search_dir in dataset_search_dirs():
        variants = [search_dir.parent / rel]
        if rel.startswith("data/"):
            variants.append(search_dir / rel[len("data/"):])
        for variant in variants:
            key = str(variant)
            if key not in seen:
                seen.add(key)
                candidates.append(variant)
    return candidates


def _resolve_dataset_file(rel_file: str) -> Path | None:
    """Locate one dataset file exactly like the scan/readiness logic does."""
    return next((p for p in _candidate_paths(rel_file) if p.exists()), None)


def _check_json_structure(path: Path) -> None:
    """Cheap truncation check for a huge JSON file (no full parse).

    Verifies it is non-empty, starts with an array/object and ends with the
    matching closer. A partial write almost always breaks one of these.
    """
    size = path.stat().st_size
    if size == 0:
        raise ValueError("empty file")
    with open(path, "rb") as f:
        head = f.read(4096).lstrip()
        f.seek(max(0, size - 4096))
        tail = f.read().rstrip()
    closers = {b"[": b"]", b"{": b"}"}
    first = head[:1]
    if first not in closers:
        raise ValueError("does not start with a JSON array/object")
    if not tail.endswith(closers[first]):
        raise ValueError("truncated (missing closing bracket)")


def _validate_json_file(path: Path) -> str | None:
    """Light post-install check on one concrete path; error message or None."""
    if path.suffix.lower() != ".json" or not path.is_file():
        return None
    try:
        if path.stat().st_size > _JSON_FULL_CHECK_MAX_BYTES:
            _check_json_structure(path)
        else:
            with open(path, encoding="utf-8") as f:
                json.load(f)
    except Exception as e:
        return f"{path.name} is not valid JSON ({type(e).__name__}: {e})"
    return None


def _validate_installed_dataset(rel_path) -> str | None:
    """Light post-install check; return an error message or None when OK.

    Every expected file must exist (same path resolution as the scan) and each
    JSON file must parse. Non-JSON entries are only required to exist, so this
    stays generic across the different dataset shapes.
    """
    for rel_file in _dataset_files(rel_path):
        path = _resolve_dataset_file(rel_file)
        if path is None:
            return f"expected file was not written: {rel_file}"
        problem = _validate_json_file(path)
        if problem:
            return f"{rel_file}: {problem}"
    return None


def _validate_staged(staging: Path, outputs) -> str | None:
    """Validate every declared output inside a staging tree before replace."""
    for rel in outputs:
        path = staging / rel
        if not path.exists():
            return f"expected file was not written: {rel}"
        problem = _validate_json_file(path)
        if problem:
            return f"{rel}: {problem}"
    return None


def _staging_root() -> Path:
    return dataset_install_dir() / ".staging"


def sweep_stale_staging() -> int:
    """Remove leftover staging dirs from interrupted installs (startup)."""
    root = _staging_root()
    if not root.is_dir():
        return 0
    removed = 0
    for child in root.iterdir():
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)
            removed += 1
    return removed


def _atomic_replace(staging: Path, final_root: Path, outputs, job_id: str) -> None:
    """Move staged outputs into place, restoring the old copy on any failure.

    Existing destinations are first moved aside under ``staging/.backup``
    (same volume, so the moves are renames); each staged output is then
    ``os.replace``-d in. On failure every moved-aside original is restored
    and any partially installed new output removed, leaving the previous
    dataset byte-identical.
    """
    backup_root = staging / ".backup"
    moved_aside: list[tuple[Path, Path]] = []  # (backup, destination)
    installed: list[Path] = []
    try:
        for rel in outputs:
            src = staging / rel
            if not src.exists():
                raise FileNotFoundError(f"staged output missing: {rel}")
            dst = final_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                backup = backup_root / rel
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(backup))
                moved_aside.append((backup, dst))
            os.replace(src, dst)
            installed.append(dst)
    except BaseException:
        for dst in reversed(installed):
            try:
                if dst.is_dir():
                    shutil.rmtree(dst, ignore_errors=True)
                elif dst.exists():
                    dst.unlink()
            except OSError:
                pass
        for backup, dst in reversed(moved_aside):
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(backup), str(dst))
            except OSError:
                logger.warning("failed to restore backed-up dataset %s", dst,
                               exc_info=True)
        raise
    _ = job_id  # backup location already carries the job-scoped staging dir


def _install_root() -> Path:
    """Final destination root mirroring the fetcher target_dir (ROOT)."""
    return dataset_install_dir().parent


def _effective_hf_token(hf_token: str) -> str:
    return hf_token or _load_hf_token() or os.environ.get("HF_TOKEN", "")


def _fetcher_for(bench_name: str):
    from backend.datasets_fetch import ensure_loaded, fetcher_availability

    fetcher = ensure_loaded().get(bench_name)
    if fetcher is None:
        raise DatasetInstallError(
            f"{bench_name} has no in-process dataset fetcher "
            "(it is bundled or was never installable).")
    availability = fetcher_availability(bench_name)
    if not availability["available"]:
        raise DatasetInstallError(availability["message"])
    return fetcher


def _install_one(bench_name: str, hf_token: str, progress, cancel: threading.Event,
                 job_id: str) -> str:
    """Fetch one dataset into staging, validate, atomically replace. Blocking."""
    fetcher = _fetcher_for(bench_name)
    timeout = _fetch_timeout()
    timed_out = threading.Event()
    item_cancel = threading.Event()

    def _link_cancel():
        while not item_cancel.is_set():
            if cancel.is_set():
                item_cancel.set()
                return
            item_cancel.wait(0.25)

    linker = threading.Thread(target=_link_cancel, daemon=True,
                              name=f"install-link-{bench_name}")
    linker.start()
    timer = threading.Timer(timeout, lambda: (timed_out.set(), item_cancel.set()))
    timer.daemon = True
    timer.start()

    slug = re.sub(r"[^A-Za-z0-9]+", "-", bench_name).strip("-").lower() or "dataset"
    staging = _staging_root() / f"{slug}-{job_id}"
    staging.mkdir(parents=True, exist_ok=True)
    try:
        check_cancel(item_cancel)
        try:
            fetcher.fetch(staging, hf_token, progress, item_cancel)
        except FetchCancelled:
            if timed_out.is_set():
                raise TimeoutError(
                    f"Installation timed out for {bench_name} after {timeout}s. "
                    "Re-run the install to finish it (set "
                    "BENCHMAX_DATASET_FETCH_TIMEOUT to raise the limit).") from None
            raise
        if timed_out.is_set():
            raise TimeoutError(
                f"Installation timed out for {bench_name} after {timeout}s. "
                "Re-run the install to finish it (set "
                "BENCHMAX_DATASET_FETCH_TIMEOUT to raise the limit).")
        check_cancel(item_cancel)
        problem = _validate_staged(staging, fetcher.outputs)
        if problem:
            raise RuntimeError(
                f"{bench_name} download finished but the dataset looks "
                f"invalid: {problem}")
        if cancel.is_set():
            raise FetchCancelled("dataset install cancelled")
        _atomic_replace(staging, _install_root(), fetcher.outputs, job_id)
    finally:
        timer.cancel()
        item_cancel.set()
        shutil.rmtree(staging, ignore_errors=True)
    global _dataset_scan_cache, _dataset_scan_cache_time
    _dataset_scan_cache = None
    _dataset_scan_cache_time = 0.0
    return f"{bench_name} installed successfully."


def _dataset_installed(bench_name: str) -> bool:
    entry = DATASETS.get(bench_name)
    if not entry:
        return True
    return all(_resolve_dataset_file(f) is not None
               for f in _dataset_files(entry[0]))


def _run_install_job(job_id: str, benchmarks: list[str], hf_token: str) -> None:
    from backend.ops.state import install_cancel_event, install_job_update

    cancel = install_cancel_event(job_id, create=True)
    install_job_update(job_id, status="running", started_at=time.time(),
                       progress=f"Installing {benchmarks[0]}..." if benchmarks else "")
    items: list[dict] = []
    status = "completed"
    try:
        for index, name in enumerate(benchmarks):
            if cancel.is_set():
                status = "cancelled"
                break
            install_job_update(
                job_id, progress=f"[{index + 1}/{len(benchmarks)}] Installing {name}...")

            def _progress(msg, _name=name, _i=index, _n=len(benchmarks)):
                install_job_update(
                    job_id, progress=f"[{_i + 1}/{_n}] {_name}: {msg}")

            try:
                message = _install_one(name, hf_token, _progress, cancel, job_id)
                items.append({"benchmark": name, "status": "installed",
                              "message": message})
            except FetchCancelled:
                items.append({"benchmark": name, "status": "cancelled",
                              "message": "cancelled"})
                status = "cancelled"
                break
            except Exception as e:
                items.append({"benchmark": name, "status": "failed",
                              "message": f"{type(e).__name__}: {e}"})
                if status == "completed":
                    status = "failed"
            install_job_update(job_id, items=list(items))
    except Exception as e:  # runner-level failure; surface it on the job
        logger.warning("install job %s failed outside a single item", job_id,
                       exc_info=True)
        status = "failed"
        items.append({"benchmark": "", "status": "failed",
                      "message": f"{type(e).__name__}: {e}"})
    if cancel.is_set() and status == "completed":
        status = "cancelled"
    summary = "; ".join(
        f"{i['benchmark']}: {i['status']}" for i in items if i["benchmark"]) \
        or ("All datasets already installed." if not benchmarks else status)
    install_job_update(job_id, status=status, items=list(items),
                       finished_at=time.time(), message=summary,
                       progress=summary)


def _start_job(benchmarks: list[str], hf_token: str, *, kind: str) -> dict:
    from backend.ops.state import (
        install_cancel_event, install_job_try_claim)

    job_id = uuid.uuid4().hex[:12]
    job = {
        "job_id": job_id, "kind": kind, "benchmarks": list(benchmarks),
        "status": "queued", "progress": "", "message": "", "items": [],
        "created_at": time.time(), "started_at": None, "finished_at": None,
    }
    install_cancel_event(job_id, create=True)
    if not install_job_try_claim(job):
        raise InstallBusyError(
            "A dataset install is already in progress; wait for it to finish "
            "or cancel it first.")
    token = _effective_hf_token(hf_token)
    thread = threading.Thread(
        target=_run_install_job, args=(job_id, list(benchmarks), token),
        daemon=True, name=f"dataset-install-{job_id}")
    thread.start()
    from backend.ops.state import install_job_get
    return install_job_get(job_id) or job


def start_install_job(bench_name: str, hf_token: str = "") -> dict:
    """Start an async install job for one benchmark. Returns the job dict."""
    entry = DATASETS.get(bench_name)
    if not entry:
        raise DatasetInstallError(f"No dataset entry for {bench_name}.")
    if not entry[1]:
        raise DatasetInstallError(
            f"{bench_name} does not require installation (bundled).")
    _fetcher_for(bench_name)  # registered + deps available, or a clear error
    return _start_job([bench_name], hf_token, kind="single")


def start_install_all_job(hf_token: str = "") -> dict:
    """Start an async install-all job over every missing dataset (sequential)."""
    from backend.datasets_fetch import ensure_loaded

    ensure_loaded()
    missing = [name for name in BENCH_NAMES
               if name in DATASETS and DATASETS[name][1]
               and not _dataset_installed(name)]
    return _start_job(missing, hf_token, kind="all")


def get_install_status() -> dict:
    """{active, jobs} snapshot for the install-status endpoint/polling."""
    from backend.ops.state import active_install_job, install_jobs_snapshot

    return {"active": active_install_job(), "jobs": install_jobs_snapshot()}


def cancel_install_job(job_id: str) -> dict:
    """Signal a job's cancel event. Returns the job snapshot (404 if unknown)."""
    from backend.ops.state import install_cancel_event, install_job_get, install_job_update

    job = install_job_get(job_id)
    if job is None:
        raise InstallJobNotFoundError(job_id)
    event = install_cancel_event(job_id)
    if event is not None:
        event.set()
    if job.get("status") in ("queued", "running"):
        install_job_update(job_id, progress="Cancelling...")
    return install_job_get(job_id) or job


async def install_dataset(bench_name: str, hf_token: str = "") -> str:
    """Compatibility wrapper: install one dataset synchronously, return status.

    Kept for internal/legacy callers; the REST API uses the async job
    surface (``start_install_job``) so installs report progress and can be
    cancelled. Runs the same staging/atomic-replace path in a thread.
    """
    entry = DATASETS.get(bench_name)
    if not entry:
        return f"No dataset entry for {bench_name}."
    if not entry[1]:
        return f"{bench_name} does not require installation (bundled)."
    cancel = threading.Event()
    try:
        return await asyncio.to_thread(
            _install_one, bench_name, _effective_hf_token(hf_token),
            lambda msg: None, cancel, uuid.uuid4().hex[:12])
    except DatasetInstallError as e:
        return str(e)
    except FetchCancelled:
        return f"Installation cancelled for {bench_name}."
    except Exception as e:
        return f"Installation failed for {bench_name}: {e}"


async def install_all_missing(hf_token: str = "") -> str:
    """Compatibility wrapper: install every missing dataset sequentially."""
    results = []
    for name in BENCH_NAMES:
        entry = DATASETS.get(name)
        if not entry or not entry[1] or _dataset_installed(name):
            continue
        status = await install_dataset(name, hf_token)
        results.append(f"{name}: {status}")
    global _dataset_scan_cache, _dataset_scan_cache_time
    _dataset_scan_cache = None
    _dataset_scan_cache_time = 0.0
    return "\n".join(results) if results else "All datasets already installed."

def _load_hf_token() -> str:
    if HF_TOKEN_FILE.exists():
        try:
            stored = HF_TOKEN_FILE.read_text(encoding="utf-8").strip()
            # Legacy plaintext gets re-protected on first read, not just next save.
            _migrate_legacy_secret(HF_TOKEN_FILE, stored)
            return _read_secret(stored)
        except Exception:
            logger.warning(f"Failed to read HF token file {HF_TOKEN_FILE}", exc_info=True)
    return ""


def mask_secret(secret: str) -> dict:
    """Return only a constant mask + a boolean — never a prefix or a length.

    Used at the API response boundary by the token endpoint so no secret
    characters leak to callers.
    """
    return {"token": "****", "set": bool(secret)}


def _save_hf_token(token: str) -> str:
    try:
        os.makedirs(HF_TOKEN_FILE.parent, exist_ok=True)
        stored, protected = _protect_secret(token.strip())
        write_secret_text(HF_TOKEN_FILE, stored)
        _harden_secret_file(HF_TOKEN_FILE, protected=protected)
        return "Token saved."
    except Exception as e:
        return f"Failed to save token: {e}"


# Public names for callers outside this module (api.py, CLI helpers). The
# underscore-prefixed names stay as aliases for back-compat with existing
# imports (backend/operations.py re-exports them, tests and scripts use them).
scan_datasets = _scan_datasets
load_hf_token = _load_hf_token
save_hf_token = _save_hf_token
