"""Service-layer tests for the Settings "Data maintenance" panel.

The production DB is never touched: every test redirects maintenance.ROOT and
maintenance.engine (plus exports.ROOT for the delegated export reaper) to a
tmp_path sandbox. subprocess.run is always mocked -- the real hf CLI is never
invoked.
"""
import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text as sa_text

import backend.ops.exports as exports
import backend.ops.maintenance as maintenance
import backend.ops.state as state


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Point every module path at a fresh sandbox; return (root, records)."""
    monkeypatch.setattr(maintenance, "ROOT", tmp_path)
    monkeypatch.setattr(exports, "ROOT", tmp_path)
    return tmp_path, tmp_path / "records"


def _engine(tmp_path, *, results=0, runs=0, telemetry=0):
    """Tiny standalone SQLite DB with the three counted tables."""
    path = tmp_path / "test_engine.sqlite"
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    with engine.begin() as conn:
        conn.execute(sa_text("CREATE TABLE runs (id INTEGER)"))
        conn.execute(sa_text("CREATE TABLE results (id INTEGER)"))
        conn.execute(sa_text("CREATE TABLE run_telemetry (id INTEGER)"))
        for table, count in (("runs", runs), ("results", results), ("run_telemetry", telemetry)):
            for i in range(count):
                conn.execute(sa_text(f"INSERT INTO {table} VALUES ({i})"))
    return engine, path


def _set_mtime(path, age_seconds):
    stamp = time.time() - age_seconds
    os.utime(path, (stamp, stamp))


def _fake_run(stdout="", stderr="", returncode=0):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------

def test_overview_absent_dirs_is_zeroed_and_read_only(env, monkeypatch):
    root, records = env
    engine, _path = _engine(root)
    monkeypatch.setattr(maintenance, "engine", engine)
    monkeypatch.setattr(maintenance, "HF_CACHE_DIR", root / "no_hf_cache")

    before = {p.name for p in root.iterdir()}
    data = maintenance.storage_overview()
    after = {p.name for p in root.iterdir()}

    assert before == after
    assert not records.exists()
    assert data["database"]["result_rows"] == 0
    assert data["database"]["reclaimable_bytes"] == 0
    assert data["backups"]["items"] == []
    assert data["backups"]["backups"] == []
    assert data["backups"]["total_bytes"] == 0
    assert data["exports"] == {"count": 0, "total_bytes": 0, "oldest": None,
                               "newest": None, "error": None}
    assert data["logs"] == {"count": 0, "total_bytes": 0, "error": None}
    assert data["looplab"]["file_count"] == 0
    assert data["looplab"]["human_labels"] == 0
    assert data["looplab"]["total_bytes"] == 0
    assert data["hf_cache"]["exists"] is False
    assert data["hf_cache"]["size_bytes"] == 0
    assert all(section.get("error") is None for key, section in data.items()
               if isinstance(section, dict))
    assert "T" in data["generated_at"]


def test_overview_counts_files_sizes_and_labels(env, monkeypatch):
    root, records = env
    records.mkdir()
    engine, db_file = _engine(root, results=3, runs=2, telemetry=1)
    monkeypatch.setattr(maintenance, "engine", engine)

    # Backups: known sizes and parseable dates.
    for name, size, age in (("benchmax.db.bak-2026-11-15-runs67-68", 100, 300),
                            ("benchmax.db.bak-2026-11-18-retry-merge", 300, 200),
                            ("benchmax.db.bak-2026-11-18-token-backfill", 200, 100)):
        path = records / name
        path.write_bytes(b"x" * size)
        _set_mtime(path, age)
    (records / "benchmax.db").write_bytes(b"live")

    # Generated exports (counted) + one user file (not counted).
    for name, size in (("all_history_20260101.csv", 10),
                       ("run_140_20260102.csv", 20),
                       ("export_batch_20260103.json", 30)):
        (records / name).write_bytes(b"y" * size)
    (records / "my_notes.csv").write_bytes(b"z" * 5)
    # Rotated logs.
    (records / "benchmax.log").write_bytes(b"l" * 7)
    (records / "benchmax.log.1").write_bytes(b"l" * 11)

    # Loop Lab traces, proxy captures, derived caches, one human label.
    lab = root / "looplab" / "data"
    day = lab / "recordings" / "20261127"
    day.mkdir(parents=True)
    (day / "db-142.jsonl").write_bytes(b"t" * 40)
    (day / "proxy-uuid.jsonl").write_bytes(b"p" * 60)
    (lab / "reports").mkdir()
    (lab / "reports" / "report.md").write_bytes(b"r" * 9)
    analysis = lab / "analysis.sqlite3"
    conn = sqlite3.connect(analysis)
    conn.execute("CREATE TABLE labels (recording_id TEXT, human_label TEXT, auto_label TEXT)")
    conn.execute("INSERT INTO labels VALUES ('db-142', 'clean', 'loop')")
    conn.execute("INSERT INTO labels VALUES ('db-143', NULL, 'clean')")
    conn.commit()
    conn.close()

    # HF cache with an incomplete download.
    hf = root / "hf_cache"
    (hf / "hub").mkdir(parents=True)
    (hf / "hub" / "blob").write_bytes(b"b" * 50)
    (hf / "hub" / "partial.incomplete").write_bytes(b"i" * 25)
    monkeypatch.setattr(maintenance, "HF_CACHE_DIR", hf)

    names_before = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
    data = maintenance.storage_overview()
    names_after = sorted(str(p.relative_to(root)) for p in root.rglob("*"))
    assert names_before == names_after  # overview never writes

    db = data["database"]
    assert db["path"] == str(db_file)
    assert db["size_bytes"] == db_file.stat().st_size
    assert (db["result_rows"], db["run_rows"], db["telemetry_rows"]) == (3, 2, 1)
    with engine.connect() as conn:
        pages = conn.execute(sa_text("PRAGMA page_count")).scalar()
        free = conn.execute(sa_text("PRAGMA freelist_count")).scalar()
        page_size = conn.execute(sa_text("PRAGMA page_size")).scalar()
    assert (db["page_count"], db["freelist_pages"], db["page_size"]) == (pages, free, page_size)
    assert db["reclaimable_bytes"] == free * page_size

    backups = data["backups"]
    assert backups["total_bytes"] == 600
    assert [b["name"] for b in backups["items"]] == [
        "benchmax.db.bak-2026-11-18-token-backfill",
        "benchmax.db.bak-2026-11-18-retry-merge",
        "benchmax.db.bak-2026-11-15-runs67-68",
    ]
    assert backups["items"][0]["created_at"].startswith("2026-11-18")

    exports_section = data["exports"]
    assert exports_section["count"] == 3
    assert exports_section["total_bytes"] == 60
    assert exports_section["oldest"] and exports_section["newest"]
    assert data["logs"] == {"count": 2, "total_bytes": 18, "error": None}

    lab_section = data["looplab"]
    assert lab_section["file_count"] == 4
    assert lab_section["size_bytes"] == 40 + 60 + 9 + analysis.stat().st_size
    assert lab_section["total_bytes"] == lab_section["size_bytes"]
    assert lab_section["db_traces"] == 1
    assert lab_section["proxy_recordings"] == 1
    assert lab_section["derived_caches"] == 1
    assert lab_section["human_labels"] == 1

    hf = data["hf_cache"]
    assert hf["exists"] is True
    assert hf["file_count"] == 2
    assert hf["size_bytes"] == 75
    assert hf["incomplete_count"] == 1
    assert hf["incomplete_bytes"] == 25


def test_overview_isolates_section_errors(env, monkeypatch):
    root, records = env
    records.mkdir()
    engine, _ = _engine(root)
    monkeypatch.setattr(maintenance, "engine", engine)
    monkeypatch.setattr(maintenance, "HF_CACHE_DIR", root / "absent")

    (root / "looplab" / "data").mkdir(parents=True)

    def boom(_path):
        raise OSError("unreadable labels db")

    monkeypatch.setattr(maintenance, "_count_human_labels", boom)
    data = maintenance.storage_overview()
    assert "unreadable labels db" in data["looplab"]["error"]
    assert data["backups"]["error"] is None
    assert data["database"]["error"] is None
    assert data["hf_cache"]["exists"] is False


# ---------------------------------------------------------------------------
# VACUUM
# ---------------------------------------------------------------------------

def test_vacuum_refuses_while_a_run_is_active(monkeypatch):
    monkeypatch.setattr(maintenance, "_run_is_active", lambda: True)
    with pytest.raises(RuntimeError, match="A run is active — VACUUM deferred"):
        maintenance.vacuum_database()


def test_vacuum_busy_check_reads_state(monkeypatch):
    monkeypatch.setitem(state._active_threads, 1, object())
    assert maintenance._run_is_active() is True
    state._active_threads.clear()
    assert maintenance._run_is_active() is False
    monkeypatch.setitem(state._model_queue_state, "status", "running")
    assert maintenance._run_is_active() is True


def test_vacuum_compacts_engine(env, monkeypatch):
    root, _records = env
    engine, db_file = _engine(root, results=5)
    monkeypatch.setattr(maintenance, "engine", engine)
    monkeypatch.setattr(maintenance, "_run_is_active", lambda: False)

    before = db_file.stat().st_size
    result = maintenance.vacuum_database()
    assert result["status"] == "ok"
    assert result["before_bytes"] == before
    assert result["after_bytes"] == db_file.stat().st_size
    assert result["freed_bytes"] == max(0, before - result["after_bytes"])
    assert result["duration_s"] >= 0
    with engine.connect() as conn:
        assert conn.execute(sa_text("SELECT COUNT(*) FROM results")).scalar() == 5


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------

def test_prune_exports_preview_then_confirm(env):
    root, records = env
    records.mkdir()
    names = ["all_history_20260101.csv", "run_140_20260102.csv",
             "export_batch_20260103.csv", "run_141_20260104.csv"]
    for i, name in enumerate(names):
        path = records / name
        path.write_bytes(b"x" * (10 + i))
        _set_mtime(path, age_seconds=100 - i)
    (records / "my_notes.csv").write_text("keep")
    (records / "benchmax.db.bak-2026-11-18").write_text("keep")

    # Newest-first sorting: names[3], names[2] are kept; names[1], names[0] go.
    doomed = [names[1], names[0]]
    preview = maintenance.prune_exports(keep=2)
    assert preview["dry_run"] is True
    assert preview["kept"] == 2
    assert preview["removed"] == doomed
    assert preview["freed_bytes"] == 21
    assert all((records / n).exists() for n in names)

    done = maintenance.prune_exports(keep=2, confirm=True)
    assert done["dry_run"] is False
    assert done["removed"] == doomed
    assert done["freed_bytes"] == 21
    assert not (records / names[0]).exists()
    assert not (records / names[1]).exists()
    assert (records / names[2]).exists()
    assert (records / "my_notes.csv").exists()
    assert (records / "benchmax.db.bak-2026-11-18").exists()


@pytest.mark.parametrize("keep", [0, -1, 1001, "3", 2.5])
def test_prune_exports_validates_keep(env, keep):
    _, records = env
    records.mkdir()
    with pytest.raises(ValueError, match="keep must be an integer"):
        maintenance.prune_exports(keep=keep)


# ---------------------------------------------------------------------------
# Backups
# ---------------------------------------------------------------------------

def test_prune_backups_preview_then_confirm_keeps_live_db(env):
    root, records = env
    records.mkdir()
    live = ["benchmax.db", "benchmax.db-wal", "benchmax.db-shm"]
    for name in live:
        (records / name).write_bytes(b"live" * 10)
    backups = ["benchmax.db.bak-2026-11-15-runs67-68",
               "benchmax.db.bak-2026-11-18-token-backfill",
               "benchmax.db.bak-2026-11-18-retry-merge"]
    for name, age in zip(backups, (300, 100, 200)):
        path = records / name
        path.write_bytes(b"b" * 100)
        _set_mtime(path, age)

    preview = maintenance.prune_backups(keep=1)
    assert preview["dry_run"] is True
    assert preview["kept"] == ["benchmax.db.bak-2026-11-18-token-backfill"]
    assert set(preview["removed"]) == {backups[0], backups[2]}
    assert preview["freed_bytes"] == 200
    assert all((records / n).exists() for n in backups)

    done = maintenance.prune_backups(keep=1, confirm=True)
    assert done["dry_run"] is False
    assert set(done["removed"]) == {backups[0], backups[2]}
    assert done["freed_bytes"] == 200
    assert (records / backups[1]).exists()
    for name in live:
        assert (records / name).exists()
    assert sorted(p.name for p in records.iterdir()) == sorted(
        live + [backups[1]])


def test_prune_backups_uses_mtime_when_no_date_in_name(env):
    _, records = env
    records.mkdir()
    old = records / "benchmax.db.bak-runs67-68"
    new = records / "benchmax.db.bak-unknown-2"
    old.write_text("old")
    new.write_text("new")
    _set_mtime(old, 200)
    _set_mtime(new, 10)

    result = maintenance.prune_backups(keep=1, confirm=True)
    assert result["kept"] == [new.name]
    assert result["removed"] == [old.name]


@pytest.mark.parametrize("keep", [0, -1, 1001, True])
def test_prune_backups_validates_keep(env, keep):
    _, records = env
    records.mkdir()
    with pytest.raises(ValueError, match="keep must be an integer"):
        maintenance.prune_backups(keep=keep)


# ---------------------------------------------------------------------------
# HF cache prune
# ---------------------------------------------------------------------------

def _fake_cli(root):
    exe = root / (".venv" / Path("Scripts") / "hf.exe" if os.name == "nt"
                  else Path(".venv/bin/hf"))
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text("stub")
    return exe


def test_hf_cache_prune_builds_exact_argv_and_parses_output(env, monkeypatch):
    root, _ = env
    cli = _fake_cli(root)
    cache_dir = root / "hf_cache"
    monkeypatch.setattr(maintenance, "HF_CACHE_DIR", cache_dir)
    calls = []

    def fake(argv, **kwargs):
        calls.append((argv, kwargs))
        return _fake_run(
            stdout=("Saved 346.2M\n"
                    "deleting revisions... revisions_deleted=1 incomplete_deleted=7 "
                    "freed=787.4M\n"),
            stderr="",
        )

    monkeypatch.setattr(maintenance.subprocess, "run", fake)
    result = maintenance.hf_cache_prune()
    assert result["argv"] == [str(cli), "cache", "prune",
                              "--cache-dir", str(cache_dir), "--dry-run"]
    assert result["cache_dir"] == str(cache_dir)
    assert result["dry_run"] is True
    assert result["returncode"] == 0
    assert result["saved"] == "346.2M"
    assert result["saved_bytes"] == int(346.2 * 1024 ** 2)
    assert result["freed"] == "787.4M"
    assert result["freed_bytes"] == int(787.4 * 1024 ** 2)
    assert result["revisions_deleted"] == 1
    assert result["incomplete_deleted"] == 7
    argv, kwargs = calls[-1]
    assert kwargs == {"capture_output": True, "text": True, "timeout": 120,
                      "shell": False, "cwd": str(root)}

    destructive = maintenance.hf_cache_prune(dry_run=False, confirm=True)
    assert destructive["argv"] == [str(cli), "cache", "prune",
                                   "--cache-dir", str(cache_dir), "--yes"]
    assert destructive["dry_run"] is False

    forced_dry = maintenance.hf_cache_prune(dry_run=False, confirm=False)
    assert forced_dry["argv"] == [str(cli), "cache", "prune",
                                  "--cache-dir", str(cache_dir), "--dry-run"]
    assert "confirm=True" in forced_dry["reason"]


def test_hf_cache_prune_missing_cli_is_unavailable(env, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("subprocess must not be called")

    monkeypatch.setattr(maintenance.subprocess, "run", forbidden)
    result = maintenance.hf_cache_prune()
    assert result["status"] == "unavailable"
    assert "not found" in result["reason"]


def test_hf_cache_prune_nothing_to_prune_and_truncates_output(env, monkeypatch):
    root, _ = env
    _fake_cli(root)
    monkeypatch.setattr(maintenance.subprocess, "run",
                        lambda *_a, **_k: _fake_run(stdout="x" * 5000 + "Nothing to prune."))
    result = maintenance.hf_cache_prune()
    assert result["nothing_to_prune"] is True
    assert len(result["output"]) == 2000
    assert result["status"] == "ok"


def test_hf_cache_prune_reports_subprocess_error(env, monkeypatch):
    root, _ = env
    _fake_cli(root)

    def timeout(*_args, **_kwargs):
        raise maintenance.subprocess.TimeoutExpired(["hf"], 120)

    monkeypatch.setattr(maintenance.subprocess, "run", timeout)
    result = maintenance.hf_cache_prune(dry_run=False, confirm=True)
    assert result["status"] == "error"
    assert "timed out" in result["error"]


def test_resolve_hf_cache_dir_precedence(monkeypatch, tmp_path):
    for key in ("HUGGINGFACE_HUB_CACHE", "HF_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(key, raising=False)
    assert maintenance._resolve_hf_cache_dir() == (
        Path.home() / ".cache" / "huggingface" / "hub")

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert maintenance._resolve_hf_cache_dir() == (
        tmp_path / "xdg" / "huggingface" / "hub")

    monkeypatch.setenv("HF_HOME", str(tmp_path / "hfhome"))
    assert maintenance._resolve_hf_cache_dir() == tmp_path / "hfhome" / "hub"

    monkeypatch.setenv("HUGGINGFACE_HUB_CACHE", str(tmp_path / "explicit"))
    assert maintenance._resolve_hf_cache_dir() == tmp_path / "explicit"


# ---------------------------------------------------------------------------
# Loop Lab cleanup
# ---------------------------------------------------------------------------

def _lab(root):
    day = root / "looplab" / "data" / "recordings" / "20261127"
    day.mkdir(parents=True)
    (day / "db-142.jsonl").write_text(
        '{"recording_id": "db-142", "db_result_id": 142, "kind": "db_import"}\n',
        encoding="utf-8",
    )
    return day


def test_looplab_cleanup_does_nothing_without_safe_match(env):
    root, _ = env
    day = _lab(root)
    anonymous = day / "0123456789abcdef.jsonl"
    anonymous.write_text("proxy")
    incomplete = day / "999999-incomplete.jsonl"
    incomplete.write_text("partial")

    result = maintenance.looplab_cleanup(dry_run=False, confirm=True)
    assert result["candidates"] == []
    assert result["removed"] == []
    assert result["freed_bytes"] == 0
    assert "No proxy filename" in result["reason"]
    assert anonymous.exists() and incomplete.exists()


def test_looplab_cleanup_preview_and_confirm_delete_only_candidates(env):
    root, _ = env
    day = _lab(root)
    duplicate = day / "142-qwen3.5.jsonl"
    duplicate.write_bytes(b"d" * 50)
    unmatched = day / "999-other.jsonl"
    unmatched.write_bytes(b"u" * 20)
    incomplete = day / "142-incomplete.jsonl"
    incomplete.write_bytes(b"i" * 30)
    (day / "db-142.jsonl").write_bytes(
        b'{"recording_id": "db-142", "db_result_id": 142, "kind": "db_import"}\n')
    (root / "looplab" / "data" / "analysis.sqlite3").write_bytes(b"db")

    preview = maintenance.looplab_cleanup()
    assert preview["dry_run"] is True
    assert [c["name"] for c in preview["candidates"]] == [duplicate.name]
    assert preview["candidates"][0]["size_bytes"] == 50
    assert preview["removed"] == []
    assert preview["freed_bytes"] == 50
    assert duplicate.exists()

    with_incomplete = maintenance.looplab_cleanup(keep_incomplete=False)
    assert {c["name"] for c in with_incomplete["candidates"]} == {
        duplicate.name, incomplete.name}

    done = maintenance.looplab_cleanup(dry_run=False, confirm=True)
    assert done["dry_run"] is False
    assert done["removed"] == [duplicate.name]
    assert done["freed_bytes"] == 50
    assert not duplicate.exists()
    assert unmatched.exists() and incomplete.exists()
    assert (root / "looplab" / "data" / "analysis.sqlite3").exists()
    assert (day / "db-142.jsonl").exists()


def test_looplab_cleanup_missing_directory_is_noop(env):
    root, _ = env
    result = maintenance.looplab_cleanup(confirm=True)
    assert result["candidates"] == []
    assert result["removed"] == []
    assert result["freed_bytes"] == 0
    assert "not found" in result["reason"]
    assert not (root / "looplab").exists()


def test_looplab_cleanup_ignores_non_leading_result_id(env):
    root, _ = env
    day = _lab(root)
    embedded = day / "qwen-142.jsonl"
    embedded.write_text("proxy")

    result = maintenance.looplab_cleanup()
    assert result["candidates"] == []
    assert embedded.exists()


def test_looplab_cleanup_rejects_mismatched_db_header(env):
    root, _ = env
    day = _lab(root)
    (day / "db-142.jsonl").write_text('{"db_result_id": 999}\n')
    duplicate = day / "142-qwen3.5.jsonl"
    duplicate.write_text("proxy")

    result = maintenance.looplab_cleanup()
    assert result["candidates"] == []
    assert duplicate.exists()


def test_looplab_cleanup_reads_id_from_truncated_header(env):
    root, _ = env
    day = _lab(root)
    # The header line exceeds the bounded read because of the base64 request
    # body; the id appears before it and must still be recovered.
    (day / "db-142.jsonl").write_text(
        '{"recording_id": "db-142", "db_result_id": 142, "request": {"body_b64": "'
        + "A" * 100_000 + '"}}')
    duplicate = day / "142-qwen3.5.jsonl"
    duplicate.write_text("proxy")

    result = maintenance.looplab_cleanup()
    assert [c["name"] for c in result["candidates"]] == [duplicate.name]


def test_looplab_cleanup_revalidates_identity_before_delete(env, monkeypatch):
    root, _ = env
    day = _lab(root)
    duplicate = day / "142-qwen3.5.jsonl"
    duplicate.write_text("proxy")

    calls = {"n": 0}

    def flaky(path):
        calls["n"] += 1
        return "142" if calls["n"] == 1 else "999"

    monkeypatch.setattr(maintenance, "_db_trace_result_id", flaky)
    result = maintenance.looplab_cleanup(confirm=True)
    # The preview-time identity looked valid, but the confirm pass re-read it
    # and refused to delete.
    assert result["candidates"]
    assert result["removed"] == []
    assert duplicate.exists()


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

def test_run_maintenance_dispatches_and_filters_kwargs(env, monkeypatch):
    root, records = env
    records.mkdir()
    engine, _ = _engine(root)
    monkeypatch.setattr(maintenance, "engine", engine)
    monkeypatch.setattr(maintenance, "_run_is_active", lambda: False)

    vacuum = maintenance.run_maintenance("vacuum", bogus="ignored")
    assert vacuum["status"] == "ok"
    preview = maintenance.run_maintenance("prune_backups", keep=1, bogus="ignored")
    assert preview["dry_run"] is True
    hf = maintenance.run_maintenance("hf_prune", dry_run=True, bogus="ignored")
    assert hf["status"] == "unavailable"
    lab = maintenance.run_maintenance("looplab_cleanup")
    assert lab["candidates"] == []

    with pytest.raises(ValueError, match="Unknown maintenance action"):
        maintenance.run_maintenance("drop_all")
