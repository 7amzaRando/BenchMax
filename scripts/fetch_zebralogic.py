"""Download ZebraLogic (WildEval/ZebraLogic, grid_mode/test, 1,000 puzzles).

CRITICAL: use WildEval/ZebraLogic only — the allenai/ZebraLogicBench mirror has
its solutions masked with "___" and cannot be graded. The guard below refuses
to write a masked dataset.
"""
import json
import sys
from pathlib import Path

try:
    from datasets import load_dataset
except ImportError:
    # Never install packages into the running interpreter: that mutates the
    # user's venv mid-run and can break the rest of the app. Tell them instead.
    raise SystemExit(
        "ERROR: the 'datasets' package is required for this fetch script.\n"
        "Install it in the BenchMax venv, then re-run:\n"
        "  .venv\\Scripts\\python -m pip install datasets"
    )

REPO_ROOT = Path(__file__).parents[1]
DATA_DIR = REPO_ROOT / "data"


def build_prompt(item) -> str:
    header = item["solution"]["header"]
    return (
        f"{item['puzzle']}\n\n"
        f"{header}\n"
        "Solve the puzzle. Output ONLY a JSON object with this exact shape:\n"
        '{"header": ["House", "Name", ...], "rows": [["1", ...], ["2", ...], ...]}'
    )


def download_zebralogic():
    print("Downloading ZebraLogic (grid_mode, test split)...", flush=True)
    ds = load_dataset("WildEval/ZebraLogic", "grid_mode", split="test")
    samples = []
    for item in ds:
        solution = item["solution"]
        # Fetch-script guard: never write a masked (allenai mirror) dataset.
        cells = [c for row in solution["rows"] for c in row]
        assert cells and all(c != "___" for c in cells), (
            "Masked solutions detected — you are using allenai/ZebraLogicBench, "
            "switch to WildEval/ZebraLogic"
        )
        size = item["size"]  # e.g. "5*6" = houses*attributes
        samples.append({
            "task_id": f"zebralogic/{item['id']}",
            "prompt": build_prompt(item),
            "size": size,
            "category": size.replace("*", "x"),
            "solution": solution,
            "puzzle_id": item["id"],
        })

    full_path = DATA_DIR / "zebralogic_full.json"
    with open(full_path, "w", encoding="utf-8") as f:
        json.dump(samples, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(samples)} samples to {full_path}", flush=True)

    # Mini: one puzzle per headline bucket (2x2, 3x3, 4x4, 5x5, 6x6) so quick
    # test is not degenerate.
    mini = []
    for bucket in ("2*2", "3*3", "4*4", "5*5", "6*6"):
        for s in samples:
            if s["size"] == bucket:
                mini.append(s)
                break
        else:
            raise AssertionError(f"No {bucket} puzzle found in dataset")
    mini_path = DATA_DIR / "zebralogic_mini.json"
    with open(mini_path, "w", encoding="utf-8") as f:
        json.dump(mini, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(mini)} samples to {mini_path}", flush=True)
    return len(samples)


if __name__ == "__main__":
    count = download_zebralogic()
    print(f"Done. Dataset has {count} puzzles.", flush=True)
