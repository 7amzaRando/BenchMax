"""Download GAIA validation dataset from HuggingFace (~165 questions with public answers).

GAIA is a gated dataset — requires:
1. Accept terms at https://huggingface.co/datasets/gaia-benchmark/GAIA
2. Set HF_TOKEN environment variable or have it in Token-Stuff.md

Uses the validation split only (public ground-truth answers for local scoring).
The test set has withheld answers and is for leaderboard submission only.
"""

from __future__ import annotations

import json
import random
import threading
from pathlib import Path
from typing import Callable

from backend.datasets_fetch import common

# GAIA has multiple level configs. We combine all validation levels into one dataset.
# Configs: 2023_level1, 2023_level2, 2023_level3, 2024_level1, 2024_level2, 2024_level3
LEVEL_CONFIGS = [
    "2023_level1", "2023_level2", "2023_level3",
    "2024_level1", "2024_level2", "2024_level3",
]


def fetch(target_dir: Path, hf_token: str, progress: Callable[[str], None],
          cancel: threading.Event) -> None:
    progress("Downloading GAIA validation set (all levels)...")

    if not hf_token:
        progress("WARNING: No HF_TOKEN set. GAIA is a gated dataset and requires authentication.")
        progress("  Set your token via the Connection tab or HF_TOKEN env var.")

    samples = []
    level_counts = {}

    for config in LEVEL_CONFIGS:
        common.check_cancel(cancel)
        year = config[:4]
        level = config.split("_")[1]
        try:
            progress(f"  Loading {config} (validation split)...")
            ds = common.load_dataset_hf(hf_token, "gaia-benchmark/GAIA", config,
                                          split="validation", streaming=True)
            count = 0
            for item in ds:
                common.check_cancel(cancel)
                question = item.get("Question", "")
                answer = item.get("Final answer", "")
                task_id = item.get("task_id", "")
                annotator_meta = item.get("Annotator Metadata", {})
                level_val = annotator_meta.get("level", level) if isinstance(annotator_meta, dict) else level
                file_name = item.get("file_name", "")
                file_path = item.get("file_path", "")

                if not question or not answer:
                    continue

                sample = {
                    "task_id": f"gaia/{task_id}" if task_id else f"gaia/{config}_{count}",
                    "question": question,
                    "answer": str(answer).strip(),
                    "level": str(level_val),
                    "year": year,
                    "file_name": file_name,
                    "file_path": file_path,
                    "category": f"level_{level_val}",
                }
                samples.append(sample)
                count += 1

            level_counts[config] = count
            progress(f"    {config}: {count} samples")
        except common.FetchCancelled:
            raise
        except Exception as e:
            progress(f"    WARNING: Failed to load {config}: {e}")
            progress("    Make sure you accepted GAIA terms at https://huggingface.co/datasets/gaia-benchmark/GAIA")

    if not samples:
        raise RuntimeError(
            "\nERROR: No samples downloaded. Possible causes:\n"
            "  1. You haven't accepted GAIA terms on HuggingFace\n"
            "  2. HF_TOKEN is not set or invalid\n"
            "  3. Network error"
        )

    # Shuffle for balanced level distribution
    random.seed(42)
    random.shuffle(samples)

    full_path = common.out(target_dir, "data/gaia_full.json")
    # Atomic: a killed download must never clobber an existing good dataset.
    common.write_json(full_path, samples, indent=2, ensure_ascii=False)
    progress(f"\nSaved {len(samples)} samples to {full_path}")

    mini_path = common.out(target_dir, "data/gaia_mini.json")
    common.write_json(mini_path, samples[:5], indent=2, ensure_ascii=False)
    progress("Saved 5 samples to " + str(mini_path))

    progress(f"\nLevel breakdown: {json.dumps(level_counts, indent=2)}")
