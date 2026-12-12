"""Download AIME 2026 (AIME I & II) from Hugging Face (MathArena/aime_2026).

Writes data/aime_full.json (30 problems, task ids 2026-AIME-I/1..15 and
2026-AIME-II/1..15) and data/aime_mini.json (first 5). The benchmark is
specifically the 2026 edition, not a multi-year AIME set.
"""
import difflib
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).parents[1]
DATA_DIR = REPO_ROOT / "data"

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

sys.path.insert(0, str(Path(__file__).parent))
from _atomic_io import atomic_write_json  # noqa: E402
from _hf_token import ensure_hf_token  # noqa: E402
ensure_hf_token()

SOURCE = "MathArena/aime_2026"        # 30 problems, problem_idx 1-30
SOURCE_I = "MathArena/aime_2026_I"    # the 15 AIME I problems


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def download_aime():
    print(f"Downloading AIME 2026 from {SOURCE}...")
    main = {int(r["problem_idx"]): r
            for r in load_dataset(SOURCE, split="train")}
    if sorted(main) != list(range(1, 31)):
        raise SystemExit(f"Unexpected AIME 2026 source shape: indices {sorted(main)}")

    # Split I/II by matching AIME I problem text (LaTeX spacing differs
    # slightly between the two views, so match fuzzily and require uniqueness).
    i_idx = []
    for row in load_dataset(SOURCE_I, split="train"):
        ratio, idx = max(
            (difflib.SequenceMatcher(None, _norm(row["problem"]), _norm(m["problem"])).ratio(), idx)
            for idx, m in main.items() if idx not in i_idx
        )
        if ratio <= 0.97:
            raise SystemExit(f"Could not match AIME I problem {row['problem_idx']} (best {ratio:.3f})")
        i_idx.append(idx)
    i_idx.sort()
    ii_idx = [idx for idx in main if idx not in i_idx]
    if len(i_idx) != 15 or len(ii_idx) != 15:
        raise SystemExit(f"Expected 15+15 problems, got {len(i_idx)}+{len(ii_idx)}")

    samples = []
    for exam, idxs in (("I", i_idx), ("II", ii_idx)):
        for n, idx in enumerate(idxs, 1):
            r = main[idx]
            samples.append({
                "task_id": f"2026-AIME-{exam}/{n}",
                "problem": r["problem"],
                "answer": str(r["answer"]).strip(),
            })
    if not all(s["answer"].isdigit() and 0 <= int(s["answer"]) <= 999 for s in samples):
        raise SystemExit("AIME 2026 answers must be integers 0-999")

    full_path = DATA_DIR / "aime_full.json"
    atomic_write_json(full_path, samples, indent=2, ensure_ascii=False)
    print(f"Saved {len(samples)} samples to {full_path}")

    mini_path = DATA_DIR / "aime_mini.json"
    atomic_write_json(mini_path, samples[:5], indent=2, ensure_ascii=False)
    print(f"Updated {mini_path} with 5 samples")


if __name__ == "__main__":
    download_aime()
    count = len(json.loads((DATA_DIR / "aime_full.json").read_text(encoding="utf-8")))
    print(f"Done. Dataset has {count} problems.")
