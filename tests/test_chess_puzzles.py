"""Tests for Epoch AI Chess Puzzles (move extraction + scoring)."""
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.conftest import GEN_SHAPES, make_gen

FULL_PATH = Path(__file__).resolve().parents[1] / "data" / "chess_puzzles_full.json"

START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
PUZZLE_FEN = "6k1/3R4/2N3p1/PpPp4/1P1r4/5r2/6K1/8 b - - 3 56"


def _run(coro):
    return asyncio.run(coro)


def _bench(quick_test=True):
    from backend.benchmarks.chess_puzzles import EpochChessPuzzlesBenchmark
    return EpochChessPuzzlesBenchmark(MagicMock(), MagicMock(), quick_test=quick_test)


def _client(answer, shape="think", thinking=None):
    client = MagicMock()
    client.generate_completion = AsyncMock(
        return_value=make_gen(answer, shape=shape, thinking=thinking))
    return client


class TestReadMove:
    def test_uci_exact(self):
        from backend.benchmarks.chess_puzzles import read_move
        assert read_move(PUZZLE_FEN, "d4d3") == ("d4d3", "uci")

    def test_uci_variant(self):
        from backend.benchmarks.chess_puzzles import read_move
        assert read_move(PUZZLE_FEN, "d4-d3") == ("d4d3", "uci_variant")

    def test_san(self):
        from backend.benchmarks.chess_puzzles import read_move
        assert read_move(START_FEN, "Nf3") == ("g1f3", "san")

    def test_lowercase_san(self):
        from backend.benchmarks.chess_puzzles import read_move
        assert read_move(START_FEN, "nf3") == ("g1f3", "san_lowercase")

    def test_wrapping_characters_stripped(self):
        from backend.benchmarks.chess_puzzles import read_move
        assert read_move(PUZZLE_FEN, "`d4d3`.") == ("d4d3", "uci")

    @pytest.mark.parametrize("answer", ["", "   ", "I like this position", "Ke2", "Z9"])
    def test_unreadable(self, answer):
        from backend.benchmarks.chess_puzzles import read_move
        assert read_move(START_FEN, answer) is None


class TestExtractMove:
    def test_whole_answer_first(self):
        from backend.benchmarks.chess_puzzles import extract_move
        assert extract_move(PUZZLE_FEN, "d4d3") == ("d4d3", "uci", "whole_answer")

    def test_prose_fallback(self):
        from backend.benchmarks.chess_puzzles import extract_move
        assert extract_move(PUZZLE_FEN, "The best move is d4d3.") == ("d4d3", "uci", "prose")

    def test_last_move_wins(self):
        from backend.benchmarks.chess_puzzles import extract_move
        assert extract_move(PUZZLE_FEN, "It is not h2h3. Best: d4d3.") == ("d4d3", "uci", "prose")

    def test_no_move(self):
        from backend.benchmarks.chess_puzzles import extract_move
        assert extract_move(PUZZLE_FEN, "I would improve the rook.") is None


class TestEvaluate:
    def _sample(self):
        return {"task_id": "chess/1", "fen": PUZZLE_FEN, "best_move": "d4d3",
                "side_to_move": "black"}

    @pytest.mark.parametrize("gen_shape", GEN_SHAPES)
    def test_correct_uci(self, gen_shape):
        bench = _bench()
        bench.client = _client("d4d3", shape=gen_shape)
        result = _run(bench.evaluate_sample(
            self._sample(), {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert result["correct"] is True
        assert result["extracted_code"] == "d4d3"
        assert result["scoring_details"]["extraction"] == "whole_answer"

    def test_correct_san(self):
        bench = _bench()
        bench.client = _client("Nf3")
        sample = {"task_id": "chess/1", "fen": START_FEN, "best_move": "g1f3",
                  "side_to_move": "white"}
        result = _run(bench.evaluate_sample(
            sample, {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert result["correct"] is True
        assert result["scoring_details"]["notation"] == "san"

    def test_wrong_move(self):
        bench = _bench()
        bench.client = _client("h2h3")
        result = _run(bench.evaluate_sample(
            self._sample(), {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert result["correct"] is False
        assert "Expected d4d3" in result["error_message"]

    def test_unparseable_answer(self):
        bench = _bench()
        bench.client = _client("I would improve the rook.")
        result = _run(bench.evaluate_sample(
            self._sample(), {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert result["correct"] is False
        assert "No valid chess move" in result["error_message"]

    @pytest.mark.parametrize("gen_shape", GEN_SHAPES)
    def test_empty_answer(self, gen_shape):
        bench = _bench()
        bench.client = _client("", shape=gen_shape)
        result = _run(bench.evaluate_sample(
            self._sample(), {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert result["correct"] is False
        assert result["error_message"] == "No answer"
        assert result["scoring_details"]["no_answer"] is True

    def test_think_block_is_not_scored(self):
        """The reasoning text must never be graded as the answer."""
        bench = _bench()
        bench.client = _client("h2h3", thinking="The best move is clearly d4d3.")
        result = _run(bench.evaluate_sample(
            self._sample(), {"temperature": 0.0, "max_completion_tokens": 100}, "test"))
        assert result["correct"] is False
        assert result["scoring_details"]["extracted_move"] == "h2h3"


class TestDataset:
    @pytest.mark.skipif(not FULL_PATH.exists(), reason="full chess puzzle dataset not installed")
    def test_full_has_100_puzzles(self):
        data = _bench(quick_test=False).load_dataset()
        assert len(data) == 100
        assert all(item.get("task_id") and item.get("fen") and item.get("best_move")
                   for item in data)

    def test_mini_has_5_puzzles(self):
        data = _bench().load_dataset()
        assert len(data) == 5
        assert len({item["task_id"] for item in data}) == 5

    def test_prompt_contains_fen_and_format(self):
        from backend.benchmarks.chess_puzzles import QUESTION_TEMPLATE
        prompt = QUESTION_TEMPLATE.format(prompt=PUZZLE_FEN)
        assert PUZZLE_FEN in prompt
        assert "four-character" in prompt
