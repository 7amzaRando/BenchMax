"""Epoch AI Chess Puzzles (Epoch AI) — single-move chess puzzles.

100 FEN positions; the model names the best next move and it is compared with
Stockfish's move (UCI) from the official dataset. Scoring follows Epoch's own
scorer: an exact UCI match wins, otherwise the answer is read as a move in the
position (UCI variants like ``e2-e4`` and SAN like ``Nf3`` are accepted) and
compared in UCI. Because BenchMax has no ``submit_answer`` tool, the move is
also scanned out of prose (last legal-looking move wins); that extraction is a
BenchMax adaptation and is recorded in ``scoring_details.extraction``.

Source: https://github.com/epoch-research/chess-puzzles-mirror
"""
import logging
import re
from typing import Dict, Any, List, Optional, Tuple

import chess

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import answer_text

logger = logging.getLogger(__name__)

QUESTION_TEMPLATE = (
    "Below is a FEN string representing the state of a chess game. Analyze the position and "
    "determine the best next move for the player whose turn it is.\n"
    "\n"
    "{prompt}\n"
    "\n"
    "Submit the best next move as a four-character string stating the starting and ending squares "
    "of the piece to be moved, e.g. b1c3. Reply with the move only."
)

# A move written as from/to squares, optional separator, promotion and check mark.
_SQUARES = re.compile(r"([a-h][1-8])[-x:]?([a-h][1-8])=?([qrbn])?[+#]?")
# Characters an answer can be wrapped in or end with that are never part of a move.
_WRAPPING = " \t\r\n`'\"*.!?:,;"
# Piece letters a model might write lowercase. "b" is also a file, so a
# lowercase "b" is read as a bishop only when the standard reading fails.
_LOWERCASE_PIECES = "kqrbn"


def _parse_san(board: chess.Board, text: str) -> Optional[chess.Move]:
    try:
        move = board.parse_san(text)
    except ValueError:
        # Not SAN, an illegal move, or ambiguous between pieces.
        return None
    # python-chess reads "--" and "Z0" as a null move, which is never an answer.
    return move if move else None


def read_move(fen: str, answer: str) -> Optional[Tuple[str, str]]:
    """Read ``answer`` as a move in ``fen``.

    Returns ``(uci, notation)`` or None. UCI is read without a legality check
    (it is compared with the solution as-is); SAN is parsed against the board,
    so it must name exactly one legal move. Ported from Epoch's ``scorer.py``.
    """
    text = (answer or "").strip(_WRAPPING)
    if not text:
        return None
    squares = _SQUARES.fullmatch(text.lower())
    if squares:
        uci = "".join(part or "" for part in squares.groups())
        return uci, ("uci" if text.lower() == uci else "uci_variant")

    board = chess.Board(fen)
    move = _parse_san(board, text)
    if move is not None:
        return move.uci(), "san"
    if text[0] in _LOWERCASE_PIECES:
        move = _parse_san(board, text[0].upper() + text[1:])
        if move is not None:
            return move.uci(), "san_lowercase"
    return None


def extract_move(fen: str, answer: str) -> Optional[Tuple[str, str, str]]:
    """Extract ``(uci, notation, extraction)`` from a free-form answer.

    First the whole answer is read exactly like Epoch's scorer. If that fails,
    each line and whitespace-separated token is tried and the LAST readable
    move wins (models usually state the answer at the end). The extraction
    mode is recorded so a prose-derived score is distinguishable from an
    official whole-answer match.
    """
    if not answer or not answer.strip():
        return None
    whole = read_move(fen, answer)
    if whole:
        return whole[0], whole[1], "whole_answer"

    candidates: List[str] = []
    for line in answer.splitlines():
        candidates.append(line)
        candidates.extend(re.split(r"[\s,;:()\[\]{}]+", line))

    found = None
    for candidate in candidates:
        text = candidate.strip(_WRAPPING)
        if not text:
            continue
        read = read_move(fen, text)
        if read:
            found = (read[0], read[1], "prose")
    return found


class EpochChessPuzzlesBenchmark(BaseBenchmark):
    """Epoch AI Chess Puzzles — 100 positions, best-move exact match."""

    def __init__(self, db, client, quick_test=False):
        super().__init__(db, client, quick_test)

    def load_dataset(self) -> List[Dict[str, Any]]:
        path = self._resolve_dataset(
            "chess_puzzles_full.json",
            mini_name="chess_puzzles_mini.json",
            fetch_hint="Run 'scripts/fetch_chess_puzzles.py' to download it.",
        )
        data = self._load_json_cached(path)
        for i, item in enumerate(data):
            item["task_id"] = str(item.get("task_id") or f"chess/{i + 1}")
        return data

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any],
                              model_name: str) -> Dict[str, Any]:
        fen = str(sample.get("fen") or "").strip()
        expected = str(sample.get("best_move") or "").strip().lower()
        prompt = QUESTION_TEMPLATE.format(prompt=fen)

        gen = await self._generate(prompt, params, model_name)
        answer, no_answer = answer_text(gen)

        details: Dict[str, Any] = {
            "fen": fen,
            "expected_move": expected,
            "side_to_move": sample.get("side_to_move"),
        }

        if no_answer or not answer.strip():
            return self._result(
                prompt, gen,
                extracted_code="",
                correct=False,
                error_message="No answer",
                scoring_details={**details, "no_answer": True},
            )

        extracted = extract_move(fen, answer)
        if not extracted:
            return self._result(
                prompt, gen,
                extracted_code="",
                correct=False,
                error_message="No valid chess move found in response",
                scoring_details={**details, "no_answer": False},
            )

        uci, notation, mode = extracted
        correct = uci == expected
        details.update({
            "extracted_move": uci,
            "notation": notation,
            "extraction": mode,
        })
        return self._result(
            prompt, gen,
            extracted_code=uci,
            correct=correct,
            error_message=None if correct else f"Expected {expected}, extracted {uci}",
            scoring_details=details,
        )
