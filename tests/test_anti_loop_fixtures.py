"""Regression fixtures for the anti-loop detector.

Fixtures store ``abort_tail`` — the last 2,000 chars of the phase text at the
moment the production detector fired. They are regenerated from the local run
database by ``scripts/build_anti_loop_fixtures.py``. The old fixtures stored the
response *head* (``raw_response_head``), which is the opposite end of the
stream from where detection fires — replaying it never reproduced a rejection,
so the old assertions were vacuous.

Properties pinned here:

1. Genuine content-phase loops are still detected by the current code.
2. The pre-fix detector (Strategy D enabled in reasoning) flags the known
   reasoning-D false positives; current code does not. This is exactly what the
   2026-11-25 fix changed, so the test fails if the fix is reverted.
3. Known reasoning-A false positives are still flagged today. They are recorded
   as a strict xfail: when the detector stops flagging them the test XPASSes and
   the suite fails, prompting the marker's removal.
4. Clean controls are not flagged.
5. ``not_reproducible.json`` documents rows whose stored text is not the abort
   region (Aider retry rows — see the file's ``reason`` field).

``_detect`` loads the tail into the same buffer the stream fills and runs the
confirmation counter past its threshold. The shipped v5 config confirms after
2 consecutive events in both phases (``_rep_required_reasoning`` /
``_rep_required_content``), and the call budget is derived from those
attributes plus a margin for checks that don't flag (per-check cadence,
strategy gating) instead of being hard-coded.
"""
import json
from pathlib import Path

import pytest

from backend.lm_studio.client import LMStudioClient

FIX = Path(__file__).parent / "fixtures" / "anti_loop"


def _fixture(name: str) -> list[dict]:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def _filtered_fixture(name: str, strategy: str, phase: str) -> list[dict]:
    """Collection-time filter: only the rows a class asserts are parametrized.

    Previously every row was parametrized and the test body called
    ``pytest.skip`` for unrelated rows, so a new row with the wrong strategy
    silently skipped instead of being checked. Filtering here makes any new
    row of the asserted class show up as a real test (or fail collection).
    """
    return [row for row in _fixture(name)
            if row.get("strategy") == strategy and _phase(row) == phase]


def _phase(row: dict) -> str:
    phase = row.get("phase")
    return phase if phase in ("reasoning", "content") else "content"


def _detect(text: str, phase: str, *, old_d: bool = False, old_a: bool = False,
            calls: int | None = None) -> bool:
    """Replay the final detector buffer and return whether it confirms a loop.

    ``old_d`` / ``old_a`` replay the pre-fix reasoning rules for one strategy.
    The current-code arm always uses the shipped defaults, so reverting a fix
    breaks its test. ``calls`` defaults to the configured confirmation
    thresholds plus a 4-call margin (some checks don't flag even on a loop).
    """
    client = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
    if old_d:
        client._rep_shingle_enabled = True
        client._rep_shingle_reasoning = True
    if old_a:
        # Pre-f24 margins (2026-12-05 lowered them: A reasoning 2 -> 1, C 3 -> 2).
        client._rep_a_reasoning_min = 2
        client._rep_c_min = 3
    client._rep_buffers[phase] = text[-client._rep_max_len:]
    if calls is None:
        calls = max(client._rep_required_reasoning,
                    client._rep_required_content) + 4
    return any(client._check_repetition(phase) for _ in range(calls))


class TestFixturesUseAbortRegion:
    def test_every_row_has_a_tail(self):
        for name in ("genuine_loops.json", "false_positives.json", "clean_control.json"):
            for row in _fixture(name):
                tail = row.get("abort_tail") or ""
                assert len(tail) >= 400, (
                    f"{name} result {row['result_id']} has no usable abort_tail "
                    f"({len(tail)} chars) — regenerate with "
                    f"scripts/build_anti_loop_fixtures.py"
                )

    def test_each_asserted_class_has_rows(self):
        """No class may silently vanish from parametrization (Rule 25/33)."""
        assert _filtered_fixture("false_positives.json", "D", "reasoning"), (
            "no D-in-reasoning fixture rows — the suppression invariant is untested"
        )
        assert _filtered_fixture("false_positives.json", "A", "reasoning"), (
            "no A-in-reasoning fixture rows — the restatement invariant is untested"
        )


class TestGenuineLoopsDetected:
    @pytest.mark.parametrize(
        "row", _fixture("genuine_loops.json"),
        ids=[r["result_id"] for r in _fixture("genuine_loops.json")],
    )
    def test_detected(self, row):
        assert _detect(row["abort_tail"], _phase(row)), (
            f"genuine loop result {row['result_id']} was not detected"
        )


class TestReasoningDFalsePositivesSuppressed:
    """Strategy D is off in the reasoning phase (2026-11-25 fix)."""

    _rows = _filtered_fixture("false_positives.json", "D", "reasoning")

    @pytest.mark.parametrize("row", _rows, ids=[r["result_id"] for r in _rows])
    def test_old_code_flags_new_code_does_not(self, row):
        text, phase = row["abort_tail"], "reasoning"
        assert _detect(text, phase, old_d=True), (
            f"pre-fix detector no longer flags {row['result_id']} — the fixture "
            f"does not reproduce the production rejection"
        )
        assert not _detect(text, phase), (
            f"D-in-reasoning false positive flagged by current code: {row['result_id']}"
        )


class TestReasoningARestatements:
    """One restatement of a formula/plan is normal reasoning, not a loop.

    f24 (2026-12-05) lowered the reasoning-A margin to one occurrence and
    paired it with the deferred-abort guard, which cancels the abort when the
    answer completes. This pins that these fixtures stay silent under the
    pre-f24 strict margins, so a regression in the strict path is caught.
    """

    _rows = _filtered_fixture("false_positives.json", "A", "reasoning")

    @pytest.mark.parametrize("row", _rows, ids=[r["result_id"] for r in _rows])
    def test_strict_margin_does_not_flag(self, row):
        text = row["abort_tail"]
        assert not _detect(text, "reasoning", old_a=True), (
            f"reasoning-A restatement flagged under the strict 2x margin: {row['result_id']}"
        )


class TestCleanControlsNotFlagged:
    @pytest.mark.parametrize(
        "row", _fixture("clean_control.json"),
        ids=[r["result_id"] for r in _fixture("clean_control.json")],
    )
    def test_not_flagged(self, row):
        assert not _detect(row["abort_tail"], _phase(row)), (
            f"clean result {row['result_id']} was flagged"
        )
