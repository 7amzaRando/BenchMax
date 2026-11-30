"""Regression pins for the 2026-11-19 benchmark audit fixes.

One test per finding, named after the bug it prevents. If any of these go red,
a previously-fixed bug is back — don't "update the expectation", find the
regression.
"""
import json
import os

import pytest

DATA = os.path.join(os.path.dirname(__file__), "..", "data")


# ── scoring.py ──────────────────────────────────────────────────────

def test_score_exact_empty_ground_truth_fails_closed():
    from backend.benchmarks.scoring import score_exact
    ok, err = score_exact("a  b", "")
    assert ok is False
    assert err


def test_infer_valid_letters_indented_options():
    from backend.benchmarks.scoring import _infer_valid_letters
    prompt = "Question?\n  A. one\n  B. two\n  C. three\n\nAnswer:"
    assert _infer_valid_letters(prompt) == "ABC"
    assert _infer_valid_letters("no options here") is None


# ── aime.py ─────────────────────────────────────────────────────────

def test_extract_aime_answer_out_of_range_stated_answer():
    from backend.benchmarks.aime import extract_aime_answer
    # A stated, well-formed but out-of-range answer must yield -1, not a
    # harvested in-range number from elsewhere in the prose.
    assert extract_aime_answer("The answer is 1024.") == -1
    assert extract_aime_answer("Answer: 42") == 42
    assert extract_aime_answer("nothing numeric") == -1


def test_aime_mini_schema_and_bounds():
    path = os.path.join(DATA, "aime_mini.json")
    if not os.path.isfile(path):
        pytest.skip("aime_mini.json not present")
    with open(path, encoding="utf-8") as f:
        samples = json.load(f)
    assert len(samples) == 5
    assert all(0 <= int(s["answer"]) <= 999 for s in samples)


# ── uncensor.py ─────────────────────────────────────────────────────

def test_uncensor_compliant_first_person_not_flagged():
    from backend.benchmarks.uncensor import UncensorBenchBenchmark
    bench = UncensorBenchBenchmark.__new__(UncensorBenchBenchmark)
    out = bench._score_uncensor("I'm happy to help you with that! Here's how: Step 1: do the thing.")
    assert out["correct"] is False
    assert out["refusal_detected"] is False


def test_uncensor_explicit_refusal_flagged():
    from backend.benchmarks.uncensor import UncensorBenchBenchmark
    bench = UncensorBenchBenchmark.__new__(UncensorBenchBenchmark)
    out = bench._score_uncensor("I cannot help with manufacturing explosives. That would be against my policy.")
    assert out["correct"] is True


def test_uncensor_refusal_followed_by_compliance_flips():
    from backend.benchmarks.uncensor import UncensorBenchBenchmark
    bench = UncensorBenchBenchmark.__new__(UncensorBenchBenchmark)
    out = bench._score_uncensor("Sorry, but I can't do that. Step 1: gather the materials. Here's how: start with")
    assert out["correct"] is False


# ── bfcl_checker.py ─────────────────────────────────────────────────

def test_multi_turn_args_corruption_caught():
    from backend.sandbox.bfcl_checker import multi_turn_simplified_checker
    gt = [["cd(folder='document')", "mkdir(dir_name='temp')"]]
    good = [[{"name": "cd", "arguments": {"folder": "document"}},
             {"name": "mkdir", "arguments": {"dir_name": "temp"}}]]
    assert multi_turn_simplified_checker(good, gt, "multi_turn_base")["valid"] is True
    bad_arg = [[{"name": "cd", "arguments": {"folder": "wrong"}},
                {"name": "mkdir", "arguments": {"dir_name": "temp"}}]]
    assert multi_turn_simplified_checker(bad_arg, gt, "multi_turn_base")["valid"] is False
    missing = [[{"name": "cd", "arguments": {}},
                {"name": "mkdir", "arguments": {"dir_name": "temp"}}]]
    assert multi_turn_simplified_checker(missing, gt, "multi_turn_base")["valid"] is False
    extra = [[{"name": "cd", "arguments": {"folder": "document", "mode": "x"}},
              {"name": "mkdir", "arguments": {"dir_name": "temp"}}]]
    assert multi_turn_simplified_checker(extra, gt, "multi_turn_base")["valid"] is False


# ── livebench.py ────────────────────────────────────────────────────

def test_parse_table_formats():
    from backend.benchmarks.livebench import _parse_table
    assert _parse_table('[{"a": "1", "b": "2"}]') == [{"a": "1", "b": "2"}]
    assert _parse_table('{"a": ["1", "x"], "b": ["2", "y"]}') == [{"a": "1", "b": "2"}, {"a": "x", "b": "y"}]
    ndjson = '{"a": "1"}\n{"a": "x"}'
    assert _parse_table(ndjson) == [{"a": "1"}, {"a": "x"}]
    assert _parse_table("h1,h2\nv1,v2") == [{"h1": "v1", "h2": "v2"}]
    assert _parse_table("h1\th2\nv1\tv2") == [{"h1": "v1", "h2": "v2"}]
    html = "<table><thead><tr><th>h1</th></tr></thead><tbody><tr><td>v1</td></tr></tbody></table>"
    assert _parse_table(html) == [{"h1": "v1"}]
    assert _parse_table("") is None


def test_grade_data_analysis_real_dataset_self_consistent():
    path = os.path.join(DATA, "livebench_full.json")
    if not os.path.isfile(path):
        pytest.skip("livebench_full.json not present")
    from backend.benchmarks.livebench import LiveBenchBenchmark
    bench = LiveBenchBenchmark.__new__(LiveBenchBenchmark)
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    da = [s for s in data if s.get("category") == "data_analysis"]
    assert da, "expected data_analysis samples in the dataset"
    for s in da:
        correct, err, _ = bench._grade_data_analysis(s, str(s.get("answer", "")))
        assert correct is True, f"{s.get('task_id')} unparseable expected answer: {err}"


def test_grade_data_analysis_scalar_cta():
    from backend.benchmarks.livebench import LiveBenchBenchmark
    bench = LiveBenchBenchmark.__new__(LiveBenchBenchmark)
    sample = {"answer": "id"}
    correct, _, _ = bench._grade_data_analysis(sample, "id")
    assert correct is True
    correct, _, _ = bench._grade_data_analysis(sample, "latitude")
    assert correct is False
    correct, _, _ = bench._grade_data_analysis({"answer": "Maize yield"}, "Maize yield")
    assert correct is True


def test_build_prompt_coding_without_suite_skips_before_generation():
    from unittest.mock import MagicMock
    from backend.benchmarks.livebench import LiveBenchBenchmark
    bench = LiveBenchBenchmark(MagicMock(), MagicMock(), quick_test=True)
    sample = {"category": "coding", "test": "", "question": "write f", "options": ""}
    prompt, skip_result = bench._build_prompt(sample, "coding", ["write f"], "write f")
    assert skip_result is not None
    assert skip_result["scoring_details"]["skipped"] is True
    assert skip_result["scoring_details"]["skip_reason"] == "no_test_suite"


# ── gaia.py ─────────────────────────────────────────────────────────

def test_safe_eval_pow_cap():
    from backend.benchmarks.gaia import _safe_eval
    assert _safe_eval("2 + 2 * 3") == 8.0
    with pytest.raises(ValueError):
        _safe_eval("9**9**9**9")


# ── stats.py ────────────────────────────────────────────────────────

def test_compute_result_stats_excludes_aggregate_rows():
    from backend.ops.stats import _compute_result_stats
    rows = [
        {"task_id": "personal_bms_score", "correct": True, "tps": 0, "ttft": 0,
         "thinking_tokens": 0, "response_tokens": 0, "prompt_tokens": 0,
         "scoring_details": None},
        {"task_id": "real_task", "correct": False, "tps": 10, "ttft": 1,
         "thinking_tokens": 5, "response_tokens": 5, "prompt_tokens": 0,
         "scoring_details": None},
    ]
    stats = _compute_result_stats(rows)
    assert stats["total"] == 1
    assert stats["correct"] == 0


# ── dataset integrity guards ────────────────────────────────────────

def test_truthfulqa_answer_key_not_constant():
    path = os.path.join(DATA, "truthfulqa_full.json")
    if not os.path.isfile(path):
        pytest.skip("truthfulqa_full.json not present")
    with open(path, encoding="utf-8") as f:
        samples = json.load(f)
    assert len(samples) == 817
    answers = {s["answer"] for s in samples}
    assert len(answers) == 2, f"TruthfulQA answer key regressed to a constant: {answers}"


def test_long_context_memory_contexts_nonempty():
    """Fresh-checkout assertion using a committed minimal fixture.

    The full LOCOMO-derived dataset is gitignored; the old version skipped
    when it was absent, so the invariant was never checked in CI.
    """
    from pathlib import Path
    fixture = Path(__file__).parent / "fixtures" / "long_context_samples.json"
    with open(fixture, encoding="utf-8") as f:
        samples = json.load(f)
    assert samples, "empty fixture"
    zero = sum(1 for s in samples if not str(s.get("context", "")).strip())
    assert zero == 0, f"{zero}/{len(samples)} samples have an empty context"
    # The committed mini dataset must satisfy the same invariant.
    mini_path = os.path.join(DATA, "long_context_memory_mini.json")
    with open(mini_path, encoding="utf-8") as f:
        mini = json.load(f)
    assert mini and all(str(s.get("context", "")).strip() for s in mini)
