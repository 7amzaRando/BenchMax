"""Tests for prune_old_exports — the startup export-reaper.

The pruner deletes only files matching the generated-export naming pattern
(run_*, batch_*, all_history_*, selected_runs_*, leaderboard_*, comparison_*);
user files that happen to share the records/ directory must never be touched.
"""
import os
import time

import backend.ops.exports as exports


def _make(records, name, age_days):
    f = records / name
    f.write_text("x")
    old = time.time() - age_days * 86400
    os.utime(f, (old, old))
    return f


def test_prunes_only_generated_exports_and_keeps_newest(tmp_path, monkeypatch):
    monkeypatch.setattr(exports, "ROOT", tmp_path)
    records = tmp_path / "records"
    records.mkdir()

    # 60 generated exports, oldest highest age
    for i in range(60):
        _make(records, f"all_history_202601{i:02d}.csv", age_days=60 - i)
    # User files that must survive, even though they are old and match *.csv
    _make(records, "my_precious_notes.csv", age_days=90)
    _make(records, ".benchmax.db.bak-runs67-68", age_days=90)

    removed = exports.prune_old_exports(keep=50)
    assert removed == 10

    remaining = {p.name for p in records.iterdir()}
    assert "my_precious_notes.csv" in remaining
    assert ".benchmax.db.bak-runs67-68" in remaining

    generated = {n for n in remaining if n.startswith("all_history_")}
    assert len(generated) == 50
    assert "all_history_20260100.csv" not in remaining
    assert "all_history_20260109.csv" not in remaining
    assert "all_history_20260110.csv" in remaining


def test_prune_noop_when_under_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(exports, "ROOT", tmp_path)
    records = tmp_path / "records"
    records.mkdir()
    for i in range(3):
        _make(records, f"export_{i}.csv", age_days=1)

    assert exports.prune_old_exports(keep=50) == 0
    assert len(list(records.iterdir())) == 3


def test_prune_handles_missing_records_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(exports, "ROOT", tmp_path)
    assert exports.prune_old_exports(keep=50) == 0
