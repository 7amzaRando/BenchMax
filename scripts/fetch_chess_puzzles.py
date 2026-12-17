"""Download the Epoch AI Chess Puzzles benchmark.

Writes data/chess_puzzles_full.json (100 puzzles) and
data/chess_puzzles_mini.json (5 puzzles spread across the set).

Source: https://github.com/epoch-research/chess-puzzles-mirror
(bench/task/chess_puzzles/puzzles.csv). Each row is a FEN position plus the
Stockfish best move in UCI. The mirror has no LICENSE file, so the data stays
local unless Epoch grants redistribution terms.
"""
import csv
import io
import json
import sys
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).parents[1]
DATA_DIR = REPO_ROOT / "data"

SOURCE = ("https://raw.githubusercontent.com/epoch-research/"
          "chess-puzzles-mirror/main/bench/task/chess_puzzles/puzzles.csv")
EXPECTED = 100
# Spread the mini set across the file instead of taking the first 5, so it
# covers different positions/material rather than one opening cluster.
MINI_INDICES = (0, 20, 40, 60, 80)

sys.path.insert(0, str(Path(__file__).parent))
from _atomic_io import atomic_write_json  # noqa: E402


def download():
    import chess

    print(f"Downloading Epoch AI Chess Puzzles from {SOURCE}...")
    req = urllib.request.Request(SOURCE, headers={"User-Agent": "BenchMax/1.0"})
    with urllib.request.urlopen(req, timeout=120) as response:
        text = response.read().decode("utf-8")

    rows = list(csv.DictReader(io.StringIO(text)))
    if len(rows) != EXPECTED:
        raise SystemExit(f"Unexpected puzzle count: {len(rows)} (expected {EXPECTED})")

    samples = []
    for i, row in enumerate(rows, 1):
        fen = (row.get("input") or "").strip()
        best = (row.get("target") or "").strip().lower()
        if not fen or not best:
            raise SystemExit(f"Puzzle {i}: missing FEN or target move")
        board = chess.Board(fen)
        move = chess.Move.from_uci(best)
        if move not in board.legal_moves:
            raise SystemExit(f"Puzzle {i}: {best} is not legal in {fen}")
        samples.append({
            "task_id": f"chess/{i}",
            "fen": fen,
            "best_move": best,
            "side_to_move": "white" if board.turn == chess.WHITE else "black",
        })

    full_path = DATA_DIR / "chess_puzzles_full.json"
    atomic_write_json(full_path, samples, indent=2)
    print(f"Saved {len(samples)} puzzles to {full_path}")

    mini = [samples[i] for i in MINI_INDICES]
    mini_path = DATA_DIR / "chess_puzzles_mini.json"
    atomic_write_json(mini_path, mini, indent=2)
    print(f"Updated {mini_path} with {len(mini)} puzzles")


if __name__ == "__main__":
    download()
    count = len(json.loads((DATA_DIR / "chess_puzzles_full.json").read_text(encoding="utf-8")))
    print(f"Done. Dataset has {count} puzzles.")
