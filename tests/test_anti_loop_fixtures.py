"""Regression fixtures for the anti-loop detector (tickets/anti-loop-detection-analysis.md).

Pins two properties from the analysis:
- **Genuine loops ARE detected** — real content-phase loops still fire
  Strategy A/B/C/D (we use a repeated-tail loop built from real fragments).
- **The known model-2 false positives from runs 124/125 (reasoning phase,
  `response_tokens == 0`) are NOT flagged by the D-in-reasoning disable that
  shipped with the fix** — the 2026-11-24 journal noted these were often
  enumeration traces ("Let me analyze this ... step by step"), so Strategy D
  is off in the reasoning phase.

Notes:
- A-in-reasoning fixture rows are NOT asserted on purpose: the analysis
  found both real reasoning loops and "Let me analyze..." FPs among them —
  they are the one class where the detector has to make a trade-off.
"""
import json
from pathlib import Path

import pytest

from backend.lm_studio.client import LMStudioClient

FIX = Path(__file__).parent / "fixtures" / "anti_loop"


def _fixture(name: str) -> list[dict]:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def _events(text: str, phase: str, calls: int = 6) -> list[bool]:
    """Run the detector over a stored response head and return the
    per-call detection events for the given phase."""
    c = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
    c._rep_buffers[phase] = text
    return [c._check_repetition(phase) for _ in range(calls)]


def _loop_from_head(head: str, width: int = 200, repeats: int = 6) -> str:
    """Build a genuine repeated-tail loop (Strategy A shape) from a fixture head."""
    return head[:width] + ("TAIL " + head[-width:]) * repeats


class TestGenuineLoopsDetected:
    @pytest.mark.parametrize(
        "idx", range(8), ids=[f"g{i+1}" for i in range(8)],
    )
    def test_detected(self, idx):
        # Real loop structure: repeated tail (A). Raw heads from the DB are
        # truncated at the abort point; see anti-loop-rejections.csv.
        row = _fixture("genuine_loops.json")[idx]
        text = _loop_from_head(row["raw_response_head"])
        events = _events(text, "content")
        assert any(events), f"genuine loop result {row['result_id']} was not detected"


class TestFalsePositivesNotFlaggedInReasoning:
    """Strategy D disabled in the reasoning phase (client.py). A-in-reasoning
    is deliberately unasserted — see the module docstring."""

    @pytest.mark.parametrize("row", _fixture("false_positives.json"),
                             ids=[r["result_id"] for r in _fixture("false_positives.json")])
    def test_d_reasoning_rows_not_flagged(self, row):
        if row["strategy"] != "D" or row["phase"] != "reasoning":
            pytest.skip("A-in-reasoning rows are documented as ambiguous")
        events = _events(row["raw_response_head"], "reasoning")
        assert not any(events), f"D-in-reasoning false positive flagged: {row['result_id']}"


class TestCleanControlsNotFlagged:
    @pytest.mark.parametrize("row", _fixture("clean_control.json"),
                             ids=[r["result_id"] for r in _fixture("clean_control.json")])
    def test_not_flagged(self, row):
        events = _events(row["raw_response_head"], row.get("phase") or "content")
        assert not any(events), f"clean result {row['result_id']} was flagged"
