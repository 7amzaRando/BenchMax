"""Diff panel HTML is injected into the themed React app (History tab).

The old bug: backend generators hardcoded the dark-slate palette, so the
Diff panel looked identical on every theme (and HumanEval's <style> block
was stripped by DOMPurify anyway). These tests pin the contract:

1. No generator emits hardcoded hex colors.
2. Generators emit the theme-aware diff-* classes that index.css styles.
"""
import json
import re


# HTML entities (e.g. &#10003; = ✓) contain "#digits" — don't count those as colors
HEX_RE = re.compile(r"(?<!&)#[0-9a-fA-F]{3,8}\b")


def _no_hex(html: str):
    match = HEX_RE.search(html)
    assert match is None, f"hardcoded hex {match.group(0)!r} found in diff HTML: {html[:400]}"


def _dummy_bench():
    from backend.benchmarks.base import BaseBenchmark

    class _DummyBench(BaseBenchmark):
        def load_dataset(self):
            return []

        async def evaluate_sample(self, sample, params, model_name):
            return {}

    # generate_* helpers are static/class methods — bypass __init__ (needs db/client)
    return _DummyBench.__new__(_DummyBench)


class TestBaseDiff:
    def test_short_answer_mismatch_uses_classes(self):
        bench = _dummy_bench()
        html = bench.generate_diff(
            {"task_id": "t/0", "answer": "B"},
            {"raw_response": "A", "extracted_code": ""},
        )
        _no_hex(html)
        assert "diff-expected" in html
        assert "diff-model" in html

    def test_exact_match_banner_uses_classes(self):
        bench = _dummy_bench()
        html = bench.generate_diff(
            {"task_id": "t/0", "answer": "A"},
            {"raw_response": "A", "extracted_code": ""},
        )
        _no_hex(html)
        assert "diff-chip-ok" in html

    def test_unified_code_diff_uses_classes(self):
        long_expected = "\n".join(f"x{i} = {i}  # pad pad pad pad pad pad pad pad pad pad" for i in range(30))
        long_answer = "\n".join(f"y{i} = {i}  # pad pad pad pad pad pad pad pad pad pad" for i in range(30))
        bench = _dummy_bench()
        html = bench.generate_diff(
            {"task_id": "t/0", "answer": long_expected},
            {"raw_response": long_answer, "extracted_code": long_answer},
        )
        _no_hex(html)
        assert "diff-block-mono" in html
        assert "diff-line-add" in html or "diff-line-sub" in html

    def test_identical_long_output_match_banner(self):
        long_expected = "\n".join(f"x{i} = {i}  # pad pad pad pad pad pad pad pad pad pad" for i in range(30))
        bench = _dummy_bench()
        html = bench.generate_diff(
            {"task_id": "t/0", "answer": long_expected},
            {"raw_response": long_expected, "extracted_code": long_expected + "\n"},
        )
        _no_hex(html)
        assert "diff-panel-ok" in html

    def test_no_expected_answer_fallback_uses_classes(self):
        bench = _dummy_bench()
        html = bench.generate_diff(
            {"task_id": "t/0", "instruction_id_list": ["length_constraints:number_words"]},
            {"raw_response": "some answer", "extracted_code": ""},
        )
        _no_hex(html)
        assert "diff-panel" in html
        assert "diff-code" in html
        assert "diff-rules" in html

    def test_cutoff_thinking_still_no_hex(self):
        bench = _dummy_bench()
        html = bench.generate_diff(
            {"task_id": "t/0", "answer": "B"},
            {"raw_response": "<think>reasoning forever with no closing tag", "extracted_code": ""},
        )
        _no_hex(html)


class TestHumanEvalDiff:
    def test_htmldiff_table_has_no_hex_and_no_style_tag(self):
        from backend.benchmarks.humaneval import HumanEvalBenchmark

        bench = HumanEvalBenchmark.__new__(HumanEvalBenchmark)
        html = bench.generate_diff(
            {
                "task_id": "HumanEval/0",
                "prompt": "def f():\n    ",
                "canonical_solution": "return 1",
                "entry_point": "f",
            },
            {"extracted_code": "def f():\n    return 1", "raw_response": ""},
        )
        _no_hex(html)
        assert "<style" not in html  # DOMPurify strips it — must not rely on it
        assert "diff-table-wrap" in html


class TestLiveCodeBenchDiff:
    def test_question_and_tests_render_themed(self):
        from backend.benchmarks.livecodebench import LiveCodeBenchBenchmark

        bench = LiveCodeBenchBenchmark.__new__(LiveCodeBenchBenchmark)
        html = bench.generate_diff(
            {
                "task_id": "lcb/0",
                "question_title": "Two Sum",
                "question_content": "Find two indices summing to target.",
                "input_output": json.dumps({"fn_name": "two_sum", "inputs": [[2, 7]], "outputs": [[0, 1]]}),
            },
            {"extracted_code": "def two_sum(a, t): return [0, 1]", "raw_response": ""},
        )
        _no_hex(html)
        assert 'class="diff-panel"' in html
        assert "diff-code" in html


class TestRemovedBenchmarkFallback:
    def test_removed_benchmark_fallback_uses_classes(self):
        from backend.database import Run, Result, get_db
        from backend.operations import generate_diff

        with get_db() as db:
            run = Run(model_name="m", benchmark_name="MCP-Bench", status="COMPLETED",
                      current_index=1, total_samples=1)
            db.add(run)
            db.commit()
            db.refresh(run)
            rid = run.id
            db.add(Result(run_id=rid, task_id="mcp/0", prompt="Do X",
                          raw_response="did Y", extracted_code="code Y", correct=False))
            db.commit()
        html = generate_diff(str(rid), "mcp/0")
        assert "no longer available" in html
        _no_hex(html)
        assert "diff-panel" in html
        assert "diff-code" in html
