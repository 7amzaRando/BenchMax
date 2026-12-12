"""Read-only storage overview and conservative maintenance helpers.

Service layer for the Settings "Data maintenance" panel. The REST/UI layers
only dispatch here; no path or command string ever comes from a request.

Rules that apply to every destructive helper in this module:

* previews are the default -- deletion needs an explicit ``confirm=True``;
* all paths derive from ``ROOT`` (or the fixed ``~/.cache/huggingface``
  location), so no caller-supplied value can traverse the filesystem;
* subprocesses are built from a fixed argv with ``shell=False``;
* the live database (and its ``-wal``/``-shm`` sidecars), labels, features,
  reports and derived SQLite caches are never deleted.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text as sa_text

from backend.config import ROOT
from backend.database import engine

logger = logging.getLogger(__name__)

BACKUP_PREFIX = "benchmax.db.bak-"
BACKUP_DATE_RE = re.compile(r"bak-(\d{4}-\d{2}-\d{2})")
DB_TRACE_RE = re.compile(r"^db-(\d+)\.jsonl$", re.IGNORECASE)
# A proxy recording is only comparable to a db trace when its filename LEADS
# with the result id (``142-qwen3.5.jsonl``). A number anywhere else (model
# names like ``qwen3.5``, timestamps) is not an identity claim.
PROXY_RESULT_PREFIX_RE = re.compile(r"^(\d+)[-_.]")
# db traces put db_result_id near the start of the header line, before the
# (possibly multi-MB) base64 request body; a bounded read still sees it.
DB_RESULT_ID_RE = re.compile(r'"db_result_id"\s*:\s*(\d+)')
LOG_GLOB = "benchmax.log*"
LIVE_DB_NAMES = frozenset({"benchmax.db", "benchmax.db-wal", "benchmax.db-shm"})


def _resolve_hf_cache_dir() -> Path:
    """Resolve the HuggingFace hub cache the same way huggingface_hub does.

    The overview and the prune command must agree on one directory: pruning a
    different cache than the one reported would silently delete invisible
    data. This mirrors huggingface_hub's ``HF_HUB_CACHE`` resolution
    (HUGGINGFACE_HUB_CACHE overrides, else ``$HF_HOME/hub``, else the XDG or
    default ``~/.cache/huggingface/hub``).
    """
    explicit = os.environ.get("HUGGINGFACE_HUB_CACHE")
    if explicit:
        return Path(explicit).expanduser()
    hf_home = os.environ.get("HF_HOME")
    if hf_home:
        return Path(hf_home).expanduser() / "hub"
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return Path(xdg).expanduser() / "huggingface" / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


# Resolved once at import so every section and the prune CLI share one path.
HF_CACHE_DIR = _resolve_hf_cache_dir()
MAX_KEEP = 1000
_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([kmgtp]?i?b?)$", re.IGNORECASE)
_SIZE_UNITS = {"": 1, "b": 1, "k": 1024, "kb": 1024, "kib": 1024,
               "m": 1024 ** 2, "mb": 1024 ** 2, "mib": 1024 ** 2,
               "g": 1024 ** 3, "gb": 1024 ** 3, "gib": 1024 ** 3,
               "t": 1024 ** 4, "tb": 1024 ** 4, "tib": 1024 ** 4,
               "p": 1024 ** 5, "pb": 1024 ** 5, "pib": 1024 ** 5}


def _records_dir() -> Path:
    return ROOT / "records"


def _database_path() -> Path:
    """The actual engine target (falls back to the configured records path)."""
    try:
        db = engine.url.database
        if db:
            return Path(db)
    except Exception:
        pass
    return _records_dir() / "benchmax.db"


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _walk_files(root: Path):
    """Yield ``(path, lstat)`` for every file under ``root``, skipping errors.

    ``lstat`` avoids double-counting the hardlink/symlink aliases a HF cache
    uses (``hub/<repo>/snapshots`` -> ``blobs``).
    """
    try:
        for dirpath, _dirnames, filenames in os.walk(root, followlinks=False, onerror=lambda _e: None):
            for name in filenames:
                p = Path(dirpath) / name
                try:
                    yield p, p.lstat()
                except OSError:
                    continue
    except OSError:
        return


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts).isoformat() if ts else None


def _section_error(section: dict, exc: Exception, label: str) -> dict:
    section["error"] = f"{type(exc).__name__}: {exc}"
    logger.debug("storage_overview: %s probe failed: %s", label, exc)
    return section


# ---------------------------------------------------------------------------
# Read-only overview
# ---------------------------------------------------------------------------

def _database_section() -> dict:
    section = {
        "path": str(_database_path()), "size_bytes": 0, "result_rows": 0,
        "run_rows": 0, "telemetry_rows": 0, "freelist_pages": 0,
        "page_count": 0, "page_size": 0, "reclaimable_bytes": 0,
        "error": None,
    }
    try:
        path = _database_path()
        section["path"] = str(path)
        section["size_bytes"] = _file_size(path)
        with engine.connect() as conn:
            def scalar(sql: str) -> int:
                return int(conn.execute(sa_text(sql)).scalar() or 0)

            section["page_count"] = scalar("PRAGMA page_count")
            section["freelist_pages"] = scalar("PRAGMA freelist_count")
            section["page_size"] = scalar("PRAGMA page_size")
            section["reclaimable_bytes"] = section["freelist_pages"] * section["page_size"]
            section["result_rows"] = scalar("SELECT COUNT(*) FROM results")
            section["run_rows"] = scalar("SELECT COUNT(*) FROM runs")
            section["telemetry_rows"] = scalar("SELECT COUNT(*) FROM run_telemetry")
    except Exception as exc:
        return _section_error(section, exc, "database")
    return section


def _backup_created_at(path: Path, stat) -> str | None:
    match = BACKUP_DATE_RE.search(path.name)
    if match:
        try:
            return datetime.strptime(match.group(1), "%Y-%m-%d").isoformat()
        except ValueError:
            pass
    return _iso(stat.st_mtime)


def _backups_section() -> dict:
    items: list[dict] = []
    section = {"items": items, "backups": items, "total_bytes": 0, "error": None}
    entries: list[tuple[str, float, dict]] = []
    try:
        records = _records_dir()
        if records.is_dir():
            for path in records.glob(BACKUP_PREFIX + "*"):
                try:
                    if not path.is_file():
                        continue
                    stat = path.stat()
                except OSError:
                    continue
                item = {
                    "name": path.name,
                    "size_bytes": stat.st_size,
                    "created_at": _backup_created_at(path, stat),
                }
                items.append(item)
                entries.append((item["created_at"] or "", stat.st_mtime, item))
                section["total_bytes"] += stat.st_size
            # Filename date first; mtime then name make same-day ties stable.
            entries.sort(key=lambda e: (e[0], e[1], e[2]["name"]), reverse=True)
            items[:] = [entry[2] for entry in entries]
    except Exception as exc:
        return _section_error(section, exc, "backups")
    return section


def _exports_section() -> dict:
    from backend.ops import exports  # lazy: keeps import of this module light

    section = {"count": 0, "total_bytes": 0, "oldest": None, "newest": None, "error": None}
    try:
        records = _records_dir()
        if records.is_dir():
            times: list[float] = []
            for path in records.iterdir():
                try:
                    if not path.is_file() or not exports._EXPORT_FILE_RE.match(path.name):
                        continue
                    if ".bak-" in path.name:  # belt and braces
                        continue
                    stat = path.stat()
                except OSError:
                    continue
                section["count"] += 1
                section["total_bytes"] += stat.st_size
                times.append(stat.st_mtime)
            if times:
                section["oldest"] = _iso(min(times))
                section["newest"] = _iso(max(times))
    except Exception as exc:
        return _section_error(section, exc, "exports")
    return section


def _logs_section() -> dict:
    section = {"count": 0, "total_bytes": 0, "error": None}
    try:
        records = _records_dir()
        if records.is_dir():
            for path in records.glob(LOG_GLOB):
                try:
                    if not path.is_file():
                        continue
                    section["total_bytes"] += path.stat().st_size
                    section["count"] += 1
                except OSError:
                    continue
    except Exception as exc:
        return _section_error(section, exc, "logs")
    return section


def _count_human_labels(db_path: Path) -> int:
    """Count hand-reviewed labels in analysis.sqlite3 via a read-only URI."""
    if not db_path.is_file():
        return 0
    uri = db_path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    try:
        table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='labels'"
        ).fetchone()
        if not table:
            return 0
        row = conn.execute(
            "SELECT COUNT(*) FROM labels "
            "WHERE human_label IS NOT NULL AND TRIM(human_label) != ''"
        ).fetchone()
        return int(row[0] or 0)
    finally:
        conn.close()


def _looplab_section() -> dict:
    root = ROOT / "looplab" / "data"
    section = {
        "path": str(root), "size_bytes": 0, "file_count": 0,
        "proxy_recordings": 0, "db_traces": 0, "derived_caches": 0,
        "human_labels": 0, "total_bytes": 0, "error": None,
    }
    try:
        if root.is_dir():
            for path, stat in _walk_files(root):
                section["size_bytes"] += stat.st_size
                section["file_count"] += 1
                try:
                    relative = path.relative_to(root)
                except ValueError:
                    continue
                if relative.parts and relative.parts[0] == "recordings":
                    if path.suffix.lower() == ".jsonl":
                        if DB_TRACE_RE.match(path.name):
                            section["db_traces"] += 1
                        else:
                            section["proxy_recordings"] += 1
                if path.suffix.lower() == ".sqlite3":
                    section["derived_caches"] += 1
            section["total_bytes"] = section["size_bytes"]
            section["human_labels"] = _count_human_labels(root / "analysis.sqlite3")
    except Exception as exc:
        return _section_error(section, exc, "looplab")
    return section


def _hf_cache_section() -> dict:
    section = {
        "path": str(HF_CACHE_DIR), "exists": False, "size_bytes": 0,
        "file_count": 0, "incomplete_bytes": 0, "incomplete_count": 0,
        "error": None,
    }
    try:
        section["exists"] = HF_CACHE_DIR.is_dir()
        if section["exists"]:
            for path, stat in _walk_files(HF_CACHE_DIR):
                section["size_bytes"] += stat.st_size
                section["file_count"] += 1
                if path.name.endswith(".incomplete"):
                    section["incomplete_bytes"] += stat.st_size
                    section["incomplete_count"] += 1
    except Exception as exc:
        return _section_error(section, exc, "hf_cache")
    return section


def storage_overview() -> dict:
    """Read-only footprint report. Never deletes, vacuums or writes anything.

    Each section is independently guarded: a missing or unreadable path yields
    zero/empty values plus an ``error`` string for that section only.
    """
    return {
        "database": _database_section(),
        "backups": _backups_section(),
        "exports": _exports_section(),
        "logs": _logs_section(),
        "looplab": _looplab_section(),
        "hf_cache": _hf_cache_section(),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

def _run_is_active() -> bool:
    """True while a benchmark or model-queue worker is live (read-only check)."""
    try:
        from backend.ops import state as st

        with st._active_threads_lock:
            if st._active_threads:
                return True
        if st.model_queue_is_live():
            return True
    except Exception as exc:
        logger.debug("VACUUM busy check failed (treating as idle): %s", exc)
    return False


def vacuum_database() -> dict:
    """Compact the SQLite file with VACUUM. Refuses while a run is active."""
    if _run_is_active():
        raise RuntimeError("A run is active — VACUUM deferred")
    path = _database_path()
    before = _file_size(path)
    started = time.monotonic()
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(sa_text("VACUUM"))
    after = _file_size(path)
    return {
        "status": "ok",
        "before_bytes": before,
        "after_bytes": after,
        "freed_bytes": max(0, before - after),
        "duration_s": round(time.monotonic() - started, 3),
    }


# ---------------------------------------------------------------------------
# Exports / backups
# ---------------------------------------------------------------------------

def _validate_keep(keep: int) -> None:
    if isinstance(keep, bool) or not isinstance(keep, int) or not 1 <= keep <= MAX_KEEP:
        raise ValueError(f"keep must be an integer between 1 and {MAX_KEEP}")


def _export_candidates() -> list[tuple[Path, os.stat_result]]:
    """Generated exports, newest first -- the same rule as prune_old_exports."""
    from backend.ops import exports

    records = _records_dir()
    if not records.is_dir():
        return []
    candidates: list[tuple[Path, os.stat_result]] = []
    try:
        for path in records.iterdir():
            name = path.name
            if ".bak-" in name:
                continue
            try:
                if not path.is_file() or not exports._EXPORT_FILE_RE.match(name):
                    continue
                stat = path.stat()
            except OSError:
                continue
            candidates.append((path, stat))
    except OSError:
        return []
    candidates.sort(key=lambda item: item[1].st_mtime, reverse=True)
    return candidates


def prune_exports(*, keep: int = 50, confirm: bool = False) -> dict:
    """Preview or perform the bounded export reaper (only generated exports)."""
    _validate_keep(keep)
    candidates = _export_candidates()
    kept = candidates[:keep]
    doomed = candidates[keep:]
    removed: list[str] = []
    freed = 0
    if confirm:
        if doomed:
            from backend.ops.exports import prune_old_exports

            try:
                prune_old_exports(keep=keep)
            except Exception as exc:
                logger.warning("prune_exports: delegate failed: %s", exc)
                return {"dry_run": False, "kept": len(kept), "removed": [],
                        "freed_bytes": 0, "error": str(exc)}
            for path, stat in doomed:
                if not path.exists():
                    removed.append(path.name)
                    freed += stat.st_size
    else:
        removed = [path.name for path, _stat in doomed]
        freed = sum(stat.st_size for _, stat in doomed)
    return {
        "dry_run": not confirm,
        "kept": len(kept),
        "removed": removed,
        "freed_bytes": freed,
    }


def _backup_candidates() -> list[tuple[Path, os.stat_result, float]]:
    """Backup snapshots, most recent (filename date, then mtime) first."""
    records = _records_dir()
    if not records.is_dir():
        return []
    candidates: list[tuple[Path, os.stat_result, float]] = []
    try:
        for path in records.glob(BACKUP_PREFIX + "*"):
            if path.name in LIVE_DB_NAMES or not path.name.startswith(BACKUP_PREFIX):
                continue
            try:
                if not path.is_file():
                    continue
                stat = path.stat()
            except OSError:
                continue
            match = BACKUP_DATE_RE.search(path.name)
            try:
                key = datetime.strptime(match.group(1), "%Y-%m-%d").timestamp() if match else stat.st_mtime
            except ValueError:
                key = stat.st_mtime
            candidates.append((path, stat, key))
    except OSError:
        return []
    candidates.sort(key=lambda item: (item[2], item[1].st_mtime), reverse=True)
    return candidates


def prune_backups(*, keep: int = 1, confirm: bool = False) -> dict:
    """Preview or delete old ``benchmax.db.bak-*`` snapshots only."""
    _validate_keep(keep)
    candidates = _backup_candidates()
    kept = [path.name for path, _stat, _key in candidates[:keep]]
    doomed = candidates[keep:]
    removed: list[str] = []
    freed = 0
    records = _records_dir()
    for path, stat, _key in doomed:
        if not confirm:
            removed.append(path.name)
            freed += stat.st_size
            continue
        # Re-check at deletion time: never touch the live DB or its sidecars,
        # never follow a path outside records/.
        if (path.name in LIVE_DB_NAMES or not path.name.startswith(BACKUP_PREFIX)
                or path.parent.resolve() != records.resolve()):
            continue
        try:
            path.unlink()
        except OSError as exc:
            logger.debug("prune_backups: failed to remove %s: %s", path.name, exc)
            continue
        removed.append(path.name)
        freed += stat.st_size
    return {"dry_run": not confirm, "kept": kept, "removed": removed, "freed_bytes": freed}


# ---------------------------------------------------------------------------
# HuggingFace cache
# ---------------------------------------------------------------------------

def _hf_cli() -> Path:
    if os.name == "nt":
        return ROOT / ".venv" / "Scripts" / "hf.exe"
    return ROOT / ".venv" / "bin" / "hf"


def _parse_size(text: str | None) -> tuple[str | None, int]:
    if not text:
        return None, 0
    match = _SIZE_RE.match(str(text).strip())
    if not match:
        return str(text), 0
    unit = match.group(2).lower()
    try:
        return match.group(0), int(float(match.group(1)) * _SIZE_UNITS.get(unit, 1))
    except (ValueError, OverflowError):
        return match.group(0), 0


def hf_cache_prune(*, dry_run: bool = True, confirm: bool = False) -> dict:
    """Run the vendored ``hf cache prune`` CLI (dry-run unless confirmed)."""
    cli = _hf_cli()
    if not cli.is_file():
        return {"status": "unavailable", "reason": f"HuggingFace CLI not found: {cli}",
                "path": str(cli)}

    effective_dry = bool(dry_run) or not confirm
    # Pin the cache explicitly: the CLI otherwise follows its own env lookup,
    # which may differ from the directory the overview reported.
    argv = [str(cli), "cache", "prune", "--cache-dir", str(HF_CACHE_DIR)]
    argv.append("--dry-run" if effective_dry else "--yes")
    result = {
        "status": "ok", "argv": argv, "dry_run": effective_dry,
        "cache_dir": str(HF_CACHE_DIR),
        "returncode": None, "saved": None, "saved_bytes": 0,
        "freed": None, "freed_bytes": 0, "revisions_deleted": 0,
        "incomplete_deleted": 0, "nothing_to_prune": False,
        "output": "", "error": None,
    }
    if effective_dry and not dry_run:
        result["reason"] = "confirm=True is required for a destructive prune; ran --dry-run instead"
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=120,
            shell=False, cwd=str(ROOT),
        )
    except subprocess.TimeoutExpired as exc:
        result.update(status="error", error=f"hf cache prune timed out: {exc}")
        return result
    except OSError as exc:
        result.update(status="error", error=f"hf cache prune could not start: {exc}")
        return result

    output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    result["output"] = output[-2000:]
    result["returncode"] = proc.returncode

    saved = re.search(r"Saved\s+(\d+(?:\.\d+)?\s*[A-Za-z]*)", output, re.IGNORECASE)
    if saved:
        result["saved"], result["saved_bytes"] = _parse_size(saved.group(1))
    freed = re.search(r"freed\s*=\s*([^\s,;]+)", output, re.IGNORECASE)
    if freed:
        result["freed"], result["freed_bytes"] = _parse_size(freed.group(1))
    revisions = re.search(r"revisions_deleted\s*=\s*(\d+)", output, re.IGNORECASE)
    if revisions:
        result["revisions_deleted"] = int(revisions.group(1))
    incomplete = re.search(r"incomplete_deleted\s*=\s*(\d+)", output, re.IGNORECASE)
    if incomplete:
        result["incomplete_deleted"] = int(incomplete.group(1))
    result["nothing_to_prune"] = bool(re.search(r"nothing to prune", output, re.IGNORECASE))

    if proc.returncode != 0 and not result["nothing_to_prune"]:
        result["status"] = "error"
        result["error"] = f"hf cache prune exited with code {proc.returncode}"
    return result


# ---------------------------------------------------------------------------
# Loop Lab
# ---------------------------------------------------------------------------

def _db_trace_result_id(path: Path) -> str | None:
    """Result id recorded in a db trace's header line (None = unreadable).

    The filename is only a hint: a renamed or stale ``db-<id>.jsonl`` must not
    authorize deleting a proxy recording, so identity is read from the header.
    Fail closed on any parse/read error.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            head = fh.readline(65536)
    except OSError:
        return None
    # The header can be truncated at 64 KiB (request body_b64), so extract the
    # id textually before attempting a full JSON parse.
    match = DB_RESULT_ID_RE.search(head)
    if match:
        return match.group(1)
    try:
        header = json.loads(head)
    except ValueError:
        return None
    if not isinstance(header, dict):
        return None
    recording_id = str(header.get("recording_id") or "")
    if recording_id.lower().startswith("db-"):
        return recording_id[3:]
    return None


def looplab_cleanup(*, dry_run: bool = True, confirm: bool = False,
                    keep_incomplete: bool = True) -> dict:
    """Preview or delete *provably* duplicated proxy recordings.

    A proxy recording is only a candidate when its filename LEADS with a
    result id (``142-...jsonl``), a ``db-<id>.jsonl`` trace exists in the same
    day directory, and that trace's own header confirms the id. Hex UUID proxy
    names (the normal case) cannot be matched, so they are deliberately left
    alone with an explanatory reason.
    """
    recordings = ROOT / "looplab" / "data" / "recordings"
    result = {"dry_run": not confirm, "candidates": [], "removed": [],
              "freed_bytes": 0, "reason": ""}
    if not recordings.is_dir():
        result["reason"] = f"Loop Lab recordings directory not found: {recordings}"
        return result

    try:
        db_traces_by_day: dict[str, dict[str, Path]] = {}
        proxies: list[Path] = []
        for path in recordings.rglob("*.jsonl"):
            try:
                if not path.is_file():
                    continue
            except OSError:
                continue
            match = DB_TRACE_RE.match(path.name)
            if match:
                db_traces_by_day.setdefault(path.parent.name, {})[match.group(1)] = path
            else:
                proxies.append(path)

        candidates: list[dict] = []
        skipped_incomplete = 0
        for path in proxies:
            name_lower = path.name.lower()
            if keep_incomplete and "incomplete" in name_lower:
                skipped_incomplete += 1
                continue
            match = PROXY_RESULT_PREFIX_RE.match(path.stem)
            if not match:
                continue
            token = match.group(1)
            db_trace = db_traces_by_day.get(path.parent.name, {}).get(token)
            if db_trace is None or _db_trace_result_id(db_trace) != token:
                continue
            try:
                size = path.stat().st_size
            except OSError:
                continue
            candidates.append({
                "name": path.name,
                "path": str(path),
                "day": path.parent.name,
                "result_id": token,
                "db_trace": db_trace.name,
                "size_bytes": size,
            })
        candidates.sort(key=lambda c: c["path"])
    except OSError as exc:
        result["reason"] = f"Could not scan Loop Lab recordings: {exc}"
        return result

    if not candidates:
        reason = ("No proxy filename leads with a result id whose db-<id> trace "
                  "header matches in the same day directory — nothing deleted.")
        if skipped_incomplete:
            reason += f" {skipped_incomplete} incomplete capture(s) skipped."
        result["reason"] = reason
        return result

    result["candidates"] = candidates
    prospective = sum(c["size_bytes"] for c in candidates)
    if not confirm:
        result["freed_bytes"] = prospective
        result["reason"] = (f"{len(candidates)} safe duplicate proxy recording(s) identified; "
                            "pass confirm=True to delete.")
        return result

    root_resolved = recordings.resolve()
    for candidate in candidates:
        path = Path(candidate["path"])
        # Re-validate at deletion time -- only .jsonl files directly under a
        # day directory of recordings/ can be removed here.
        if (path.parent.parent.resolve() != root_resolved or path.suffix.lower() != ".jsonl"
                or DB_TRACE_RE.match(path.name)
                or (keep_incomplete and "incomplete" in path.name.lower())):
            continue
        # The preview may be stale: re-check identity (filename prefix + db
        # trace header) and that the file is unchanged (size), not just its
        # location, before deleting anything.
        match = PROXY_RESULT_PREFIX_RE.match(path.stem)
        if not match or match.group(1) != candidate["result_id"]:
            continue
        db_trace = path.parent / candidate["db_trace"]
        if not db_trace.is_file() or _db_trace_result_id(db_trace) != candidate["result_id"]:
            continue
        try:
            if path.stat().st_size != candidate["size_bytes"]:
                continue
            path.unlink()
        except OSError as exc:
            logger.debug("looplab_cleanup: failed to remove %s: %s", path.name, exc)
            continue
        result["removed"].append(candidate["name"])
        result["freed_bytes"] += candidate["size_bytes"]

    result["reason"] = f"Deleted {len(result['removed'])} duplicate proxy recording(s)."
    return result


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

_DISPATCH: dict[str, tuple] = {
    "vacuum": (vacuum_database, frozenset()),
    "prune_exports": (prune_exports, frozenset({"keep", "confirm"})),
    "prune_backups": (prune_backups, frozenset({"keep", "confirm"})),
    "hf_prune": (hf_cache_prune, frozenset({"dry_run", "confirm"})),
    "looplab_cleanup": (looplab_cleanup, frozenset({"dry_run", "confirm", "keep_incomplete"})),
}


def run_maintenance(action: str, **kwargs) -> dict:
    """Single entry point for the maintenance API endpoint."""
    if action not in _DISPATCH:
        raise ValueError(f"Unknown maintenance action: {action!r}")
    function, allowed = _DISPATCH[action]
    return function(**{k: v for k, v in kwargs.items() if k in allowed})
