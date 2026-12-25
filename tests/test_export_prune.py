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


# ---------------------------------------------------------------------------
# Atomic writes + streaming result exports
# ---------------------------------------------------------------------------

def test_part_file_never_matches_export_pattern():
    assert exports._EXPORT_FILE_RE.match("run_1_20260101_000000.csv")
    # A crash mid-write must leave nothing the pruner/overview treats as valid.
    assert not exports._EXPORT_FILE_RE.match("run_1_20260101_000000.csv.part")
    assert not exports._EXPORT_FILE_RE.match("all_history_20260101_000000.md.part")


def test_atomic_write_publishes_only_on_success(tmp_path):
    path = tmp_path / "run_1.csv"
    with exports._atomic_write(path) as tmp:
        assert tmp.name == "run_1.csv.part"
        tmp.write_text("a,b\n1,2\n", encoding="utf-8")
    assert path.read_text(encoding="utf-8") == "a,b\n1,2\n"
    assert not (tmp_path / "run_1.csv.part").exists()


def test_atomic_write_removes_part_on_failure(tmp_path):
    import pytest

    path = tmp_path / "run_1.csv"
    with pytest.raises(OSError, match="disk full"):
        with exports._atomic_write(path) as tmp:
            tmp.write_text("half", encoding="utf-8")
            raise OSError("disk full")
    assert not path.exists()
    assert not (tmp_path / "run_1.csv.part").exists()


def _seed_export_run(aggregate_only=False):
    from backend.database import Result, Run, get_db

    with get_db() as db:
        run = Run(model_name="m", benchmark_name="MMLU-Pro", status="COMPLETED",
                  current_index=3, total_samples=3,
                  parameters='{"temperature": 0.2, "quick_test": true}')
        db.add(run)
        db.commit()
        db.refresh(run)
        rows = [
            Result(run_id=run.id, task_id="t/0", prompt="q", raw_response="B",
                   correct=True, elapsed_time=1.0, tps=10.0, ttft=0.2,
                   thinking_tokens=4, response_tokens=6, prompt_tokens=10,
                   scoring_details='{"category": "math", "z_extra": 1}',
                   sample_meta_json='{"usage": {"completion_tokens": 6}, '
                                    '"request_messages": [{"role": "user", "content": "q"}]}'),
            Result(run_id=run.id, task_id="t/1", prompt="q2", raw_response="A",
                   correct=False, scoring_details='{"a_extra": true}'),
            Result(run_id=run.id, task_id="personal_bms_score", prompt="agg",
                   raw_response="100", correct=True),
        ]
        if aggregate_only:
            rows = rows[2:]
        db.add_all(rows)
        db.commit()
        return run.id


def test_streamed_csv_columns_and_rows(tmp_path, monkeypatch):
    import csv

    import pandas as pd

    from backend.database import Result, Run, get_db

    monkeypatch.setattr(exports, "ROOT", tmp_path)
    rid = _seed_export_run()
    path, msg = exports.export_results(str(rid), "CSV")
    assert path and "Exported to" in msg
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        header = reader.fieldnames
        rows = list(reader)

    # The header must be exactly what the old pandas path produced.
    with get_db() as db:
        run = db.query(Run).filter(Run.id == rid).first()
        orm_rows = [r for r in db.query(Result).filter(Result.run_id == rid).order_by(Result.id)
                    if r.task_id not in exports._AGGREGATE_TASK_IDS]
    expected = list(pd.DataFrame(
        [exports._result_to_export_dict(r, run) for r in orm_rows]).columns)
    assert header == expected
    assert header[:len(exports._RESULT_EXPORT_BASE_COLUMNS)] == list(exports._RESULT_EXPORT_BASE_COLUMNS)
    assert header[len(exports._RESULT_EXPORT_BASE_COLUMNS) + len(exports._RUN_EXPORT_PARAM_COLUMNS):] == [
        "category", "z_extra", "a_extra"]
    # Aggregate pseudo-rows never appear.
    assert [r["task_id"] for r in rows] == ["t/0", "t/1"]


def test_streamed_json_export_and_sample_meta_truncation(tmp_path, monkeypatch):
    import json
    from pathlib import Path

    monkeypatch.setattr(exports, "ROOT", tmp_path)
    rid = _seed_export_run()
    path, msg = exports.export_results(str(rid), "JSON")
    assert path and "Exported to" in msg
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    assert [d["task_id"] for d in data] == ["t/0", "t/1"]

    meta = json.loads(data[0]["sample_meta"])
    assert meta["usage"] == {"completion_tokens": 6}
    assert "omitted from export" in meta["request_messages"]
    assert "Sample Inspector" in meta["request_messages"]


def test_streamed_export_aggregate_only_is_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(exports, "ROOT", tmp_path)
    rid = _seed_export_run(aggregate_only=True)
    path, msg = exports.export_results(str(rid), "CSV")
    assert path is None and "No results" in msg
    assert not (tmp_path / "records").exists()


def test_export_prunes_records_after_write(tmp_path, monkeypatch):
    monkeypatch.setattr(exports, "ROOT", tmp_path)
    records = tmp_path / "records"
    records.mkdir()
    # 55 old generated exports -> the new one pushes the directory over the cap.
    for i in range(55):
        old = records / f"all_history_old{i:02d}.csv"
        old.write_text("x")
        stamp = time.time() - (1000 - i)
        os.utime(old, (stamp, stamp))
    rid = _seed_export_run()
    path, _ = exports.export_results(str(rid), "CSV")
    assert path
    remaining = [p for p in records.iterdir() if exports._EXPORT_FILE_RE.match(p.name)]
    assert len(remaining) == exports._EXPORT_KEEP
    assert (records / "all_history_old00.csv").exists() is False


def test_all_history_markdown_streams_run_sections(tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(exports, "ROOT", tmp_path)
    _seed_export_run()
    path, msg = exports.export_all_history_markdown()
    assert path and "Exported to" in msg
    content = Path(path).read_text(encoding="utf-8")
    assert "# BenchMax — All Runs Summary" in content
    assert "## Run #" in content
    assert "---\n*Generated by BenchMax*" in content


# ---------------------------------------------------------------------------
# XLSX streamed exports
# ---------------------------------------------------------------------------


def test_streamed_xlsx_export_and_aggregate_empty(tmp_path, monkeypatch):
    import zipfile

    from openpyxl import load_workbook

    monkeypatch.setattr(exports, "ROOT", tmp_path)
    rid = _seed_export_run()
    path, msg = exports.export_results(str(rid), "XLSX")
    assert path and "Exported to" in msg
    with zipfile.ZipFile(path) as zf:
        assert "xl/worksheets/sheet1.xml" in zf.namelist()
    wb = load_workbook(path)
    rows = list(wb.active.iter_rows(values_only=False))
    assert len(rows) == 3  # header + 2 graded rows
    wb.close()


def test_streamed_xlsx_aggregate_only_is_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(exports, "ROOT", tmp_path)
    rid = _seed_export_run(aggregate_only=True)
    path, msg = exports.export_results(str(rid), "XLSX")
    assert path is None and "No results" in msg
    assert not (tmp_path / "records").exists()


def test_all_history_export_no_history(tmp_path, monkeypatch):
    monkeypatch.setattr(exports, "ROOT", tmp_path)
    path, msg = exports.export_all_history("XLSX")
    assert path is None and "No history to export." in msg


def test_comparison_export_no_data(tmp_path, monkeypatch):
    monkeypatch.setattr(exports, "ROOT", tmp_path)
    path, msg = exports.export_comparison("999999999", "XLSX")
    assert path is None and "No comparison data to export." in msg
