"""Download AIME 2026 (AIME I & II) from Hugging Face (MathArena/aime_2026).

Writes data/aime_full.json (30 problems, task ids 2026-AIME-I/1..15 and
2026-AIME-II/1..15) and data/aime_mini.json (first 5). The benchmark is
specifically the 2026 edition, not a multi-year AIME set.
"""

import difflib
import re

from backend.datasets_fetch.common import check_cancel, load_dataset_hf, out, write_json

SOURCE = "MathArena/aime_2026"        # 30 problems, problem_idx 1-30
SOURCE_I = "MathArena/aime_2026_I"    # the 15 AIME I problems


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def fetch(target_dir, hf_token, progress, cancel) -> None:
    progress(f"Downloading AIME 2026 from {SOURCE}...")
    main = {}
    for r in load_dataset_hf(hf_token, SOURCE, split="train"):
        check_cancel(cancel)
        main[int(r["problem_idx"])] = r
    if sorted(main) != list(range(1, 31)):
        raise RuntimeError(f"Unexpected AIME 2026 source shape: indices {sorted(main)}")

    # Split I/II by matching AIME I problem text (LaTeX spacing differs
    # slightly between the two views, so match fuzzily and require uniqueness).
    i_idx = []
    for row in load_dataset_hf(hf_token, SOURCE_I, split="train"):
        check_cancel(cancel)
        ratio, idx = max(
            (difflib.SequenceMatcher(None, _norm(row["problem"]), _norm(m["problem"])).ratio(), idx)
            for idx, m in main.items() if idx not in i_idx
        )
        if ratio <= 0.97:
            raise RuntimeError(f"Could not match AIME I problem {row['problem_idx']} (best {ratio:.3f})")
        i_idx.append(idx)
    i_idx.sort()
    ii_idx = [idx for idx in main if idx not in i_idx]
    if len(i_idx) != 15 or len(ii_idx) != 15:
        raise RuntimeError(f"Expected 15+15 problems, got {len(i_idx)}+{len(ii_idx)}")

    samples = []
    for exam, idxs in (("I", i_idx), ("II", ii_idx)):
        for n, idx in enumerate(idxs, 1):
            check_cancel(cancel)
            r = main[idx]
            samples.append({
                "task_id": f"2026-AIME-{exam}/{n}",
                "problem": r["problem"],
                "answer": str(r["answer"]).strip(),
            })
    if not all(s["answer"].isdigit() and 0 <= int(s["answer"]) <= 999 for s in samples):
        raise RuntimeError("AIME 2026 answers must be integers 0-999")

    full_path = out(target_dir, "data/aime_full.json")
    write_json(full_path, samples, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    mini_path = out(target_dir, "data/aime_mini.json")
    write_json(mini_path, samples[:5], ensure_ascii=False)
    progress(f"Updated {mini_path} with 5 samples")
