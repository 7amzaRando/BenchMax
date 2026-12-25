"""Mechanical audit invariants - the anti-skip net required by COC rules 25-34.

Born from the runs 67/68 think-block scoring bug (2026-11-15): reasoning-model
think text was scored as the model's answer. Every benchmark module passed its
output into the scorers correctly in isolation, and unit tests stayed green
because their mocks shared the same assumption (raw == answer). The bug lived
at the call sites.

COC rule 33: once a bug of a class is found, it becomes a permanent mechanical
check here. If you fix a bug of a new "seam" class, add an invariant for it.

What is enforced:
  1. Anti-skip roster - every benchmark module is pinned and scanned; a
     renamed/deleted module fails loudly instead of silently shrinking audits.
  2. No scorer call site anywhere under backend/benchmarks may pass text that
     smells like a raw response (raw / raw_response / generation.get).
  3. The fallback idiom `answer_content or raw_response` (empty answer silently
     re-polluted with think text) is banned in benchmarks.
  4. Every module that calls the scorers / get_scorer imports answer_text
     (the think-stripped answer helper), so it had to choose a scored text.
  5. The benchmarks that gained the no-answer marker still wire it (empty answer
     is a first-class outcome, never a silent pass/fail).
  6. Reasoning-model test fixtures exist (raw != answer); a mock that mirrors
     the code under test proves nothing.
  7. The Audit Protocol section exists in CODE_OF_CONDUCT.md (canary against
     accidental deletion).
  8. response_tokens is EXCLUSIVE of thinking_tokens - every consumer
     (stacked UI chart, live stats, SQL aggregates) reconstructs the
     completion total as thinking + response. Born from the double-count
     bug: response_tokens was set to completion_tokens_est, so every
     reasoning-model run reported Thinking + Response > actual output.
  9. No backend string that the React UI renders as a text node may carry
     markdown (**bold** or `code` spans). The old Gradio frontend rendered
     these as markdown; React does not, so they printed literally. Born from
     run status_md showing "**HumanEval** — RUNNING", then the History run
     summary showing "**Run 10 — HumanEval**" / "Status: **COMPLETED**".
 10. Every direct `client.generate_completion()` / `generate_chat_completion()`
     call in backend/benchmarks forwards the Run-tab generation settings
     (`temperature`, `max_completion_tokens`, `system_prompt`, `stop_tokens`,
     `stream_timeout`, `stream_retries`). Born from BFCL and Aider Polyglot
     bypassing `_generate()` and silently dropping Run-tab settings.
     `base.py` is the sanctioned helper wrapper.
"""
import re
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend" / "benchmarks"
COC = ROOT / "CODE_OF_CONDUCT.md"
THINK_FIXTURES = ROOT / "tests" / "test_think_scoring.py"

# Pinned roster (anti-skip): the modules that carry LLM-output handling.
# If any of these disappears or is renamed, this test fails - so an "audit"
# can never silently cover less than the expected surface.
PINNED_MODULES = {
    "aime.py", "arc.py", "base.py", "bfcl.py", "bigcodebench.py",
    "code_bench.py", "commonsenseqa.py", "cruxeval.py", "custom.py",
    "gaia.py", "hellaswag.py", "humaneval.py", "humaneval_plus.py",
    "ifbench.py", "ifeval.py",
    "lite.py", "livebench.py", "livecodebench.py", "long_context_memory.py",
    "mcq.py", "mmlu_pro.py", "mmmu_pro.py", "niahs.py",
    "personal.py", "ruler.py", "scorer_base.py", "speed_test.py",
    "taubench_airline.py", "tectonic.py", "toolcall.py", "truthfulqa.py",
    "uncensor.py", "winogrande.py", "xstest.py", "zebralogic.py",
}

SCORER_NAMES = (
    "score_sample", "score_mcq", "score_mcq_multi", "score_exact",
    "score_exact_multi", "score_code", "score_constraints",
    "score_free_form", "get_scorer",
)

RAW_ARGUMENT_RE = re.compile(r"\braw(_response)?\b|generation\.get\(|_extract\(sample\.get")
RAW_FALLBACK_RE = re.compile(
    r"(or\s+(gen|generation)\.get\(\s*[\"']raw_response|"
    r"answer_content[\"']?\s*or\s*raw_response|"
    r"else\s*gen\.get\(\s*[\"']raw_response)"
)


def benchmark_files():
    return {p.name: p for p in BACKEND.glob("*.py")}


def _extract_call_args(src: str, fname: str):
    """Yield the argument text of each `fname(...)` call (string/paren aware)."""
    for m in re.finditer(r"\b" + re.escape(fname) + r"\s*\(", src):
        i, depth, instr = m.end(), 1, None
        j = i
        while j < len(src) and depth:
            ch = src[j]
            if instr:
                if ch == instr and src[j - 1] != "\\":
                    instr = None
            else:
                if ch in "\"'`":
                    instr = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
            j += 1
        yield src[i:j - 1]


def test_anti_skip_roster():
    files = benchmark_files()
    missing = PINNED_MODULES - set(files)
    assert not missing, f"pinned benchmark modules vanished: {sorted(missing)}"
    assert len(files) >= len(PINNED_MODULES)


def test_scorer_call_sites_never_take_raw_response():
    offenders = []
    for name, path in benchmark_files().items():
        if name == "scoring.py":
            continue
        src = path.read_text(encoding="utf-8")
        for fn in SCORER_NAMES:
            for args in _extract_call_args(src, fn):
                if RAW_ARGUMENT_RE.search(args):
                    offenders.append(f"{name}: {fn}({args[:120]}...)")
    assert not offenders, "scorer call sites passing raw-ish text:\n" + "\n".join(offenders)


def test_no_raw_fallback_idiom_in_benchmarks():
    offenders = []
    for name, path in benchmark_files().items():
        src = path.read_text(encoding="utf-8")
        for m in RAW_FALLBACK_RE.finditer(src):
            offenders.append(f"{name}: {src[max(0, m.start()-40):m.end()+20]!r}")
    assert not offenders, (
        "answer_content-or-raw_response fallback re-pollutes scoring with the "
        "think block:\n" + "\n".join(offenders)
    )


def test_benchmark_client_calls_forward_stream_opts():
    """Direct generation call sites must pass every Run-tab generation param."""
    required = (
        "temperature", "max_completion_tokens", "system_prompt",
        "stop_tokens", "stream_timeout", "stream_retries",
    )
    offenders = []
    for name, path in benchmark_files().items():
        if name == "base.py":
            continue
        src = path.read_text(encoding="utf-8")
        for fn in ("generate_completion", "generate_chat_completion"):
            for args in _extract_call_args(src, fn):
                missing = [k for k in required if k not in args]
                if missing:
                    offenders.append(f"{name}: {fn} missing {missing}")
    assert not offenders, (
        "direct generation call sites drop Run-tab settings:\n"
        + "\n".join(offenders)
    )


def test_scorer_consumers_import_answer_text():
    missing = []
    for name, path in benchmark_files().items():
        if name in ("scoring.py", "base.py"):
            continue
        src = path.read_text(encoding="utf-8")
        uses_scorer = any(
            fn in src for fn in
            ("score_sample(", "score_mcq(", "score_exact(", "score_code(",
             "score_constraints(", "get_scorer(")
        )
        if uses_scorer and "answer_text" not in src:
            missing.append(name)
    assert not missing, f"scorer consumers must import answer_text: {missing}"


def test_empty_answer_path_is_wired():
    for name in ("personal.py", "scorer_base.py", "tectonic.py", "custom.py", "uncensor.py"):
        src = (BACKEND / name).read_text(encoding="utf-8")
        assert "no_answer" in src, f"{name} lost its empty-answer (cut-off thinking) path"


def test_reasoning_model_fixtures_exist():
    src = THINK_FIXTURES.read_text(encoding="utf-8")
    assert "<think>" in src and "</think>" in src, (
        "tests/test_think_scoring.py must contain a reasoning-model fixture "
        "(think-wrapped raw where raw != answer), otherwise the suite can "
        "reproduce the green-but-wrong state"
    )


def test_coc_audit_protocol_present():
    if not COC.exists():
        pytest.skip("CODE_OF_CONDUCT.md is local-only (gitignored) in this checkout")
    src = COC.read_text(encoding="utf-8")
    assert "## Audit Protocol" in src, "COC Audit Protocol section was removed or renamed"
    for rule in range(25, 35):
        assert f"{rule}." in src, f"COC Audit Protocol rule {rule} is missing"


def test_response_tokens_exclusive_of_thinking():
    """response_tokens must be the answer-only share: thinking + response
    reconstructs the completion total (capped at the clamp edge)."""
    from backend.lm_studio.client import LMStudioClient, _StreamStats

    def assemble(full_text, thinking_content, completion_tokens, total_time,
                 parse_fn=None, **stats_kw):
        return LMStudioClient._assemble_result(
            "m", full_text, thinking_content,
            _StreamStats(prompt_tokens=8, completion_tokens=completion_tokens,
                         ttft=0.5, first_chunk_received=True,
                         total_time=total_time, **stats_kw),
            parse_fn or (lambda t: ("", t)),
        )

    # API reported usage + server-side reasoning split (the common path).
    out = assemble("final answer", "t" * 400, 400, 2.0)
    assert out["thinking_tokens"] + out["response_tokens"] == 400
    assert out["response_tokens"] < 400, "response_tokens re-absorbed the thinking share"

    # Exact API split: completion_tokens_details.reasoning_tokens wins over
    # the character ratio (reasoning_tokens is a subset of completion_tokens).
    out = assemble("answer", "t" * 400, 400, 2.0, reasoning_tokens=150)
    assert (out["thinking_tokens"], out["response_tokens"]) == (150, 250)

    # Broken backend: reasoning_tokens > completion_tokens is clamped.
    out = assemble("answer", "t" * 400, 100, 2.0, reasoning_tokens=180)
    assert (out["thinking_tokens"], out["response_tokens"]) == (100, 0)

    # Contradiction guard: reasoning_tokens=0 with streamed reasoning text
    # falls back to the length split instead of reporting 0 thinking tokens.
    out = assemble("answer", "t" * 400, 400, 2.0, reasoning_tokens=0)
    assert out["thinking_tokens"] >= 1 and out["response_tokens"] >= 1

    # Usage + no reasoning: everything is answer.
    out = assemble("hello", "", 4, 1.0)
    assert (out["thinking_tokens"], out["response_tokens"]) == (0, 4)

    # No usage (char-estimate path): non-empty parts never report 0 tokens.
    out = assemble("OK", "", 0, 1.0)
    assert out["response_tokens"] == 1
    out = assemble("", "why", 0, 1.0)
    assert out["thinking_tokens"] == 1 and out["response_tokens"] == 0

    # No usage + literal  thinking tags recovered by the parser: both shares >= 1.
    full = " thinkingreasoning here</think>The answer is 42"
    out = assemble(
        full, "", 0, 1.0,
        lambda t: (t.split("</think>")[0].replace(" thinking", ""),
                   t.split("</think>")[1].strip()))
    assert out["thinking_tokens"] >= 1 and out["response_tokens"] >= 1

def test_accuracy_display_keeps_two_decimals():
    """A benchmark score like 67.69% must never round to 67.7% (or 67.6%)."""
    from backend.ops.stats import _accuracy_pct
    from backend.ops.state import live_stats_to_display

    assert _accuracy_pct(88, 130) == 67.69  # 67.6923...
    assert f"{_accuracy_pct(88, 130)}%" == "67.69%"
    assert _accuracy_pct(0, 0) == 0.0

    live = live_stats_to_display({
        "total": 130, "correct": 88,
        "tps_sum": 0.0, "tps_n": 0,
        "ttft_sum": 0.0, "ttft_n": 0,
        "prompt_tps_sum": 0.0, "prompt_tps_n": 0,
        "total_tk": 0, "think_tk": 0, "resp_tk": 0, "tk_list": [],
    })
    assert f"{live['accuracy']}%" == "67.69%"


def test_source_canaries_have_behavioural_twins():
    """Rules 32/33: the source-text checks above are canaries, not evidence.

    The behavioural proof lives in test_think_mock_parity.py (cross-family
    evaluate_sample shape parity) and test_think_scoring.py (all scorer types).
    Assert here that those behavioural tests are actually collected so the
    canaries can never be mistaken for the verification itself.
    """
    twins = ROOT / "tests"
    parity = (twins / "test_think_mock_parity.py").read_text(encoding="utf-8")
    scoring = (twins / "test_think_scoring.py").read_text(encoding="utf-8")
    assert "test_cross_family_shape_parity" in parity
    assert "test_scorer_type_shape_parity" in scoring


def _source_lines(path, anchor, count):
    """The `count` lines starting at the first line containing `anchor`."""
    lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
    i = next(idx for idx, line in enumerate(lines) if anchor in line)
    return "\n".join(lines[i:i + count])


def test_ui_rendered_backend_strings_have_no_markdown():
    """The React UI renders these strings as plain text, so ** and ` would
    print as literal characters (see invariant 9 in the module docstring)."""
    chunks = {
        "history.summary": _source_lines("backend/ops/history.py", "summary = (", 14),
        "stats.status_md": _source_lines("backend/ops/stats/run_reads.py", '"status_md": f"', 4),
    }
    for label, chunk in chunks.items():
        assert "**" not in chunk, f"{label} carries markdown bold"
        assert "`" not in chunk, f"{label} carries markdown code spans"


def test_docker_readiness_roster_matches_metadata():
    """Every benchmark claiming `docker: True` must be in the BLOCKING readiness
    set. Found by the HumanEval+ audit: the UI badge came from BENCHMARK_META
    while /api/run/check used a separate hand-maintained set, so a missing
    entry reported 'ready' with Docker down and silently skipped the whole run.
    """
    from backend.config import BENCHMARK_META
    from backend.ops.datasets import _DOCKER_BENCHMARKS, _DOCKER_PARTIAL_BENCHMARKS

    declared = {name for name, meta in BENCHMARK_META.items() if meta.get("docker")}
    assert declared == _DOCKER_BENCHMARKS
    partial = {name for name, meta in BENCHMARK_META.items() if meta.get("docker_partial")}
    assert partial == _DOCKER_PARTIAL_BENCHMARKS
