"""Download the full HumanEval dataset (164 problems) from GitHub."""
from __future__ import annotations

import gzip
import io
import json

from backend.datasets_fetch import common

URLS = [
    "https://raw.githubusercontent.com/openai/human-eval/master/data/HumanEval.jsonl.gz",
]


def fetch(target_dir, hf_token=None, progress=None, cancel=None) -> None:
    if progress is None:
        progress = lambda _msg: None  # noqa: E731
    text = None
    for url in URLS:
        try:
            progress(f"Downloading {url}...")
            raw = common.download_bytes(url, cancel=cancel, timeout=60)
            # Decompress gzip
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as f:
                text = f.read().decode("utf-8")
            progress("Success!")
            break
        except common.FetchCancelled:
            raise
        except Exception as e:
            progress(f"Failed: {e}")
            continue

    if not text:
        raise RuntimeError("ERROR: Could not download HumanEval from any source.")

    problems = []
    for line in text.strip().splitlines():
        if line.strip():
            problem = json.loads(line)
            problems.append(problem)

    output_path = common.out(target_dir, "data/humaneval_full.json")
    common.write_json(output_path, problems, indent=2)

    progress(f"Downloaded {len(problems)} HumanEval problems to {output_path}")
    sample = problems[0]
    progress(f"Keys: {list(sample.keys())}")
    progress(f"First task: {sample['task_id']}")
    progress(f"Entry point: {sample['entry_point']}")
