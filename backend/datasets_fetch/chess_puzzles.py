"""Download the Epoch AI Chess Puzzles benchmark.

Writes data/chess_puzzles_full.json (100 puzzles) and
data/chess_puzzles_mini.json (5 puzzles spread across the set).

Source: https://github.com/epoch-research/chess-puzzles-mirror
(bench/task/chess_puzzles/puzzles.csv). Each row is a FEN position plus the
Stockfish best move in UCI. The mirror has no LICENSE file, so the data stays
local unless Epoch grants redistribution terms.
"""
from __future__ import annotations

import csv
import io

from backend.datasets_fetch import common

SOURCE = ("https://raw.githubusercontent.com/epoch-research/"
          "chess-puzzles-mirror/main/bench/task/chess_puzzles/puzzles.csv")
EXPECTED = 100
# Spread the mini set across the file instead of taking the first 5, so it
# covers different positions/material rather than one opening cluster.
MINI_INDICES = (0, 20, 40, 60, 80)


def fetch(target_dir, hf_token=None, progress=None, cancel=None) -> None:
    if progress is None:
        progress = lambda _msg: None  # noqa: E731
    import chess

    progress(f"Downloading Epoch AI Chess Puzzles from {SOURCE}...")
    text = common.download_text(SOURCE, cancel=cancel, timeout=120)

    rows = list(csv.DictReader(io.StringIO(text)))
    if len(rows) != EXPECTED:
        raise RuntimeError(f"Unexpected puzzle count: {len(rows)} (expected {EXPECTED})")

    samples = []
    for i, row in enumerate(rows, 1):
        common.check_cancel(cancel)
        fen = (row.get("input") or "").strip()
        best = (row.get("target") or "").strip().lower()
        if not fen or not best:
            raise RuntimeError(f"Puzzle {i}: missing FEN or target move")
        board = chess.Board(fen)
        move = chess.Move.from_uci(best)
        if move not in board.legal_moves:
            raise RuntimeError(f"Puzzle {i}: {best} is not legal in {fen}")
        samples.append({
            "task_id": f"chess/{i}",
            "fen": fen,
            "best_move": best,
            "side_to_move": "white" if board.turn == chess.WHITE else "black",
        })

    full_path = common.out(target_dir, "data/chess_puzzles_full.json")
    common.write_json(full_path, samples, indent=2)
    progress(f"Saved {len(samples)} puzzles to {full_path}")

    mini = [samples[i] for i in MINI_INDICES]
    mini_path = common.out(target_dir, "data/chess_puzzles_mini.json")
    common.write_json(mini_path, mini, indent=2)
    progress(f"Updated {mini_path} with {len(mini)} puzzles")
