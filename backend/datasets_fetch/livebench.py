"""Download LiveBench from 6 HF categories (Parquet files)."""

from __future__ import annotations

import io
import threading
from pathlib import Path
from typing import Callable

from backend.datasets_fetch import common

CATEGORIES = [
    "reasoning", "math", "coding", "language", "data_analysis", "instruction_following"
]

MAX_MEMORY = 100 * 1024 * 1024  # 100 MB limit per parquet file


def fetch(target_dir: Path, hf_token: str, progress: Callable[[str], None],
          cancel: threading.Event) -> None:
    # Optional dependencies: imported lazily inside fetch, never at module
    # import time, so the registry loads without pyarrow/numpy present.
    import pyarrow.parquet as pq
    import numpy as np

    def _to_json_safe(val):
        """Convert numpy arrays and other non-serializable types to JSON-safe values."""
        if val is None:
            return ""
        if isinstance(val, np.ndarray):
            return [str(x) for x in val.tolist()]
        if isinstance(val, np.integer):
            return int(val)
        if isinstance(val, np.floating):
            return float(val)
        if isinstance(val, list):
            return [_to_json_safe(v) for v in val]
        if isinstance(val, dict):
            return {k: _to_json_safe(v) for k, v in val.items()}
        if isinstance(val, bytes):
            return val.decode("utf-8", errors="replace")
        return str(val)

    def download_parquet(category):
        url = f"https://huggingface.co/datasets/livebench/{category}/resolve/main/data/test-00000-of-00001.parquet"
        progress(f"  Downloading {category}...")
        data = common.download_bytes(url, cancel=cancel, timeout=120)

        # Check if file is too large for memory
        if len(data) > MAX_MEMORY:
            progress(f"  {category}: SKIPPED ({len(data)//1024//1024}MB too large)")
            return []

        table = pq.read_table(io.BytesIO(data))
        df = table.to_pandas()
        progress(f"  {category}: {len(df)} rows")
        samples = []
        for idx in range(len(df)):
            common.check_cancel(cancel)
            row = df.iloc[idx]
            # Extract question from 'turns' or 'question' field
            question = row.get("turns") if row.get("turns") is not None else (row.get("question") if row.get("question") is not None else "")
            if isinstance(question, list):
                parts = []
                for v in question:
                    if isinstance(v, dict):
                        parts.append(str(v.get("content", v.get("role", ""))))
                    else:
                        parts.append(str(v))
                question = "\n".join(parts)
            # Extract answer
            answer = row.get("answer") if row.get("answer") is not None else (row.get("ground_truth") if row.get("ground_truth") is not None else "")
            if isinstance(answer, list):
                answer = str(answer[0]) if len(answer) > 0 else ""
            if answer is None:
                answer = ""
            # Extract options
            options = row.get("options") if row.get("options") is not None else []
            if isinstance(options, dict):
                options = list(options.values())
            if options is None:
                options = []
            sample = {
                "task_id": f"livebench_{category}_{idx}",
                "category": category,
                "question": str(question),
                "options": [_to_json_safe(x) for x in options],
                "answer": str(answer),
            }
            if category == "instruction_following":
                inst_ids = row.get("instruction_ids")
                sample["instruction_ids"] = _to_json_safe(inst_ids) if inst_ids is not None else []
                kw = row.get("kwargs")
                sample["kwargs"] = _to_json_safe(kw) if kw is not None else []
            samples.append(sample)
        return samples

    all_samples = []
    for category in CATEGORIES:
        common.check_cancel(cancel)
        try:
            samples = download_parquet(category)
            all_samples.extend(samples)
        except common.FetchCancelled:
            raise
        except Exception as e:
            progress(f"  {category}: FAILED - {e}")

    progress(f"\nTotal: {len(all_samples)} samples")

    full_path = common.out(target_dir, "data/livebench_full.json")
    common.write_json(full_path, all_samples, indent=2, ensure_ascii=False)
    progress(f"Saved {len(all_samples)} samples to {full_path}")

    mini_path = common.out(target_dir, "data/livebench_mini.json")
    common.write_json(mini_path, all_samples[:5], indent=2, ensure_ascii=False)
    progress(f"Saved 5 samples to {mini_path}")
