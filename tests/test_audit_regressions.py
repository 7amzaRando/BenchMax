"""Regression pins for the 2026-11-19 audit fixes.

Covers (see AUDIT-2026-11-19.md and the task list):
(a) LiveBench math grading: minus signs survive numeric extraction, so
    expected "-5" vs response "5" grades incorrect.
(b) Custom-benchmark constraint specs fail closed: a missing/empty spec key
    is a failure, never a vacuous pass (scoring._check_constraint and
    ops.custom.validate_definition).
(c) speed_test: a think-only, empty-answer generation scores correct=False
    in both classes (Writing + Coding).
(d) base.py: when the retry-in-place restore raises, the run is marked
    FAILED with a notes marker instead of being stranded mid-retry.
(e) Exports: CSV formula-injection cells get a leading apostrophe; XLSX
    cell sanitizing strips XML-illegal control chars and caps at 32767.
(f) backend/main.py startup sweep flips leftover PENDING -> PAUSED.

No Docker required. Test-DB isolation comes from tests/conftest.py.
"""
import asyncio
import csv
import json
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch



# ---------------------------------------------------------------- (a) livebench math

class TestLivebenchMathSigns:
    def test_expected_negative_vs_positive_response_fails(self):
        from backend.benchmarks.livebench import LiveBenchBenchmark
        ok, err, _ = LiveBenchBenchmark._grade_math({"answer": "-5"}, "Answer: 5")
        assert ok is False

    def test_expected_positive_vs_negative_response_fails(self):
        from backend.benchmarks.livebench import LiveBenchBenchmark
        ok, err, _ = LiveBenchBenchmark._grade_math({"answer": "5"}, "Answer: -5")
        assert ok is False

    def test_matching_negative_integers_pass(self):
        from backend.benchmarks.livebench import LiveBenchBenchmark
        ok, err, _ = LiveBenchBenchmark._grade_math({"answer": "-5"}, "Answer: -5")
        assert ok is True


# ---------------------------------------------------------------- (b) constraint fail-closed

class TestConstraintFailClosed:
    def test_ends_with_without_text_spec_fails(self):
        from backend.benchmarks.scoring import _check_constraint
        ok, err = _check_constraint("any response text", {"rule": "ends_with"})
        assert ok is False
        assert "ends_with" in err

    def test_starts_with_without_text_spec_fails(self):
        from backend.benchmarks.scoring import _check_constraint
        ok, err = _check_constraint("any response text", {"rule": "starts_with"})
        assert ok is False
        assert "starts_with" in err

    def test_empty_text_spec_fails(self):
        from backend.benchmarks.scoring import _check_constraint
        ok, err = _check_constraint("anything", {"rule": "ends_with", "text": ""})
        assert ok is False

    def test_forbidden_with_empty_words_fails(self):
        from backend.benchmarks.scoring import _check_constraint
        ok, err = _check_constraint("hello world", {"rule": "forbidden", "words": []})
        assert ok is False
        assert "forbidden" in err

    def test_forbidden_with_missing_words_fails(self):
        from backend.benchmarks.scoring import _check_constraint
        ok, err = _check_constraint("hello world", {"rule": "forbidden"})
        assert ok is False

    def test_contains_without_text_fails(self):
        from backend.benchmarks.scoring import _check_constraint
        ok, err = _check_constraint("hello world", {"rule": "contains"})
        assert ok is False
        assert "contains" in err

    def test_nth_word_missing_word_fails(self):
        from backend.benchmarks.scoring import _check_constraint
        ok, err = _check_constraint("hello world", {"rule": "nth_word", "n": 1})
        assert ok is False
        assert "nth_word" in err

    def test_word_count_without_bound_fails(self):
        from backend.benchmarks.scoring import score_constraints
        ok, err = score_constraints("hello world foo", [{"rule": "word_count"}])
        assert ok is False

    def test_validate_definition_rejects_constraint_missing_text(self):
        from backend.ops.custom import validate_definition
        doc = {
            "schema_version": 1,
            "name": "Audit Constraint Pins",
            "samples": [{
                "type": "constraint",
                "prompt": "Say something that ends with the right thing.",
                "constraints": [{"rule": "ends_with"}],
            }],
        }
        normalized, errors = validate_definition(doc)
        assert errors
        assert any("ends_with" in e for e in errors)

    def test_validate_definition_rejects_forbidden_empty_words(self):
        from backend.ops.custom import validate_definition
        doc = {
            "schema_version": 1,
            "name": "Audit Constraint Pins 2",
            "samples": [{
                "type": "constraint",
                "prompt": "Say something without the forbidden words.",
                "constraints": [{"rule": "forbidden", "words": []}],
            }],
        }
        normalized, errors = validate_definition(doc)
        assert errors
        assert any("forbidden" in e for e in errors)


# ---------------------------------------------------------------- (c) speed_test think-only

def _think_only_gen(thinking: str, think_tokens: int = 280):
    """Reasoning-model generation in the real streaming shape: the think block
    lives inside raw_response, the answer is empty."""
    return {
        "model_name": "test-model",
        "raw_response": f"<think>\n{thinking}\n</think>\n\n",
        "thinking_content": thinking,
        "answer_content": "",
        "elapsed_time": 1.5,
        "ttft": 0.3,
        "tps": 50.0,
        "prompt_tokens": 100,
        "response_tokens": 0,
        "thinking_tokens": think_tokens,
        "answer_tokens": 0,
        "stream_timed_out": False,
    }


def _evaluate(bench_cls, sample, gen):
    client = MagicMock()
    client.generate_completion = AsyncMock(return_value=gen)
    client._rep_disabled = False
    client._repetition_detected = False
    bench = bench_cls(MagicMock(), client, quick_test=True)
    return asyncio.run(bench.evaluate_sample(sample, {"temperature": 0.7}, "test-model"))


class TestSpeedTestThinkOnly:
    def test_writing_think_only_empty_answer_not_correct(self):
        from backend.benchmarks.speed_test import WritingSpeedTestBenchmark
        bench = WritingSpeedTestBenchmark(MagicMock(), MagicMock(), quick_test=True)
        sample = bench.load_dataset()[0]
        gen = _think_only_gen("Brainstorming characters and a plot outline...")
        result = _evaluate(WritingSpeedTestBenchmark, sample, gen)
        assert result["correct"] is False

    def test_coding_think_only_empty_answer_not_correct(self):
        from backend.benchmarks.speed_test import CodingSpeedTestBenchmark
        bench = CodingSpeedTestBenchmark(MagicMock(), MagicMock(), quick_test=True)
        sample = bench.load_dataset()[0]
        gen = _think_only_gen("Planning the implementation step by step...")
        result = _evaluate(CodingSpeedTestBenchmark, sample, gen)
        assert result["correct"] is False


# ---------------------------------------------------------------- (d) retry restore failure

class TestRetryRestoreFailure:
    def test_restore_exception_marks_run_failed_with_notes_marker(self):
        from backend.benchmarks import base as base_mod
        from backend.benchmarks.base import BaseBenchmark
        from backend.database import Run, get_db

        with get_db() as db:
            run = Run(model_name="m", benchmark_name="Fake", status="PENDING",
                      parameters=json.dumps({
                          "retry_task_ids": ["t/1"],
                          "retry_in_place": True,
                          "original_total_samples": 1,
                          "original_current_index": 0,
                      }),
                      current_index=0, total_samples=1)
            db.add(run)
            db.commit()
            db.refresh(run)
            rid = run.id

        class FakeBench(BaseBenchmark):
            def load_dataset(self):
                return [{"task_id": "t/1", "prompt": "q"}]

            async def evaluate_sample(self, sample, params, model_name):
                return {"prompt": "q", "raw_response": "r", "extracted_code": "",
                        "correct": True, "error_message": "",
                        "elapsed_time": 0.1, "tps": 1.0, "ttft": 0.1,
                        "thinking_tokens": 0, "response_tokens": 1}

        params = {"retry_task_ids": ["t/1"], "retry_in_place": True,
                  "original_total_samples": 1, "original_current_index": 0}

        import backend.database as dbmod
        sess = dbmod.SessionLocal()
        try:
            bench = FakeBench(sess, MagicMock())
            # Fire no webhooks — this test must not perform network I/O.
            with patch.object(base_mod, "_restore_retry_pass", side_effect=RuntimeError("boom")), \
                 patch("backend.ops.webhooks.fire_run_webhook", lambda *a, **kw: None):
                asyncio.run(bench.run_evaluation(rid, params))
        finally:
            sess.close()

        with get_db() as db:
            run = db.query(Run).filter(Run.id == rid).first()
            assert run.status == "FAILED", (
                f"restore failure must land the run on FAILED, got {run.status}")
            assert "retry pass restore failed" in (run.notes or "")


# ---------------------------------------------------------------- (e) export injection

class TestCsvInjection:
    def test_formula_prefix_cells_get_leading_apostrophe(self, tmp_path, monkeypatch):
        import pandas as pd
        import backend.ops.exports as ex

        monkeypatch.setattr(ex, "ROOT", tmp_path)
        df = pd.DataFrame({
            "col": ["=1+1", "+cmd", "-2", "@SUM(A1)", "plain", "normal text"],
            "n": [1, 2, 3, 4, 5, 6],
        })
        path, msg = ex._export_dataframe(df, "audit_test", "CSV")
        assert path is not None
        with open(path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        col = [r["col"] for r in rows]
        assert col[0] == "'=1+1"
        assert col[1] == "'+cmd"
        assert col[2] == "'-2"
        assert col[3] == "'@SUM(A1)"
        assert col[4] == "plain"
        assert col[5] == "normal text"


class TestXlsxSanitize:
    def test_illegal_control_chars_stripped_and_cap_enforced(self):
        import backend.ops.exports as ex
        dirty = "ok\x0b\x00\x1ftext"
        cleaned = ex._xlsx_safe_cell(dirty)
        assert cleaned == "oktext"
        assert not any(ch in cleaned for ch in "\x00\x0b\x1f")
        long_cell = "x" * (ex._XLSX_MAX_CELL + 10)
        capped = ex._xlsx_safe_cell(long_cell)
        assert capped.endswith("…[truncated]")
        assert len(capped) == ex._XLSX_MAX_CELL

    def test_non_string_cells_untouched(self):
        import backend.ops.exports as ex
        assert ex._xlsx_safe_cell(42) == 42
        assert ex._xlsx_safe_cell(None) is None

    def test_formula_like_values_stay_literal_strings(self, tmp_path):
        import zipfile

        import pandas as pd
        from openpyxl import load_workbook

        import backend.ops.exports as ex
        target = tmp_path / "formulas.xlsx"
        df = pd.DataFrame({
            "=cmd|' /C calc'!A0": ["=HYPERLINK(\"http://example.invalid\",\"click\")",
                                   "+1+1", "-2-2", "@SUM(A1)", "plain"],
        })
        ex._write_xlsx(target, df)
        with zipfile.ZipFile(target) as zf:
            sheet_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert "<f>" not in sheet_xml

        wb = load_workbook(target)
        ws = wb.active
        cells = list(ws.iter_rows(values_only=False))
        assert cells[0][0].data_type == "s"
        assert cells[0][0].value == "=cmd|' /C calc'!A0"
        assert cells[1][0].value == "=HYPERLINK(\"http://example.invalid\",\"click\")"
        assert all(row[0].data_type == "s" for row in cells[1:])
        assert [row[0].value for row in cells[1:]] == [
            "=HYPERLINK(\"http://example.invalid\",\"click\")",
            "+1+1", "-2-2", "@SUM(A1)", "plain",
        ]

    def test_truncation_marker_survives_real_xlsx_write(self, tmp_path):
        import pandas as pd
        from openpyxl import load_workbook

        import backend.ops.exports as ex
        target = tmp_path / "long.xlsx"
        ex._write_xlsx(target, pd.DataFrame({"text": ["x" * 40000]}))
        wb = load_workbook(target)
        cell = wb.active.cell(row=2, column=1).value
        assert len(cell) == ex._XLSX_MAX_CELL
        assert cell.endswith("…[truncated]")
        assert ex._xlsx_safe_cell("x" * 40000) == cell


# ---------------------------------------------------------------- (f) startup PENDING -> PAUSED sweep
#
# The sweep lives in backend/ops/recovery.py (called from the app lifespan).
# Importing backend.main builds the whole FastAPI app, so pin the sweep at the
# source level instead: the RUNNING -> FAILED flip and the PENDING -> PAUSED
# flip must both exist in the recovery module's startup sweep.

class TestStartupPendingFlip:
    def test_main_startup_flips_pending_to_paused(self):
        root = Path(__file__).resolve().parents[1]
        src = (root / "backend" / "ops" / "recovery.py").read_text(encoding="utf-8")
        assert 'Run.status == "PENDING"' in src, (
            "startup sweep no longer queries for stale PENDING runs — "
            "queued-at-restart runs would be invisible zombies again")
        pending_block = re.search(
            r'Run\.status == "PENDING"(?P<body>.{0,600})', src, re.DOTALL)
        assert pending_block, "PENDING sweep missing from backend/ops/recovery.py"
        assert 'status = "PAUSED"' in pending_block.group("body"), (
            "PENDING runs must be flipped to PAUSED on server restart")
