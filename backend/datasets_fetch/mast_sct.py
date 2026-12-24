"""Download the MAST Script Concordance Test (SCT) open subset.

Writes data/mast_sct_full.json (174 items) and data/mast_sct_mini.json
(5 items: 3 Adelaide + 2 Open Medical).

Source: https://github.com/ARISENetwork/mast (benchmarks/sct/dataset/),
MIT-licensed code and data. The open subset covers 174 of the full 750 items
(the other eight medical-institution sources are held out upstream).
"""
from __future__ import annotations

import json

from backend.datasets_fetch import common

BASE = "https://raw.githubusercontent.com/ARISENetwork/mast/main/benchmarks/sct/dataset/"
ITEMS_URL = BASE + "items.jsonl"
RUBRICS_URL = BASE + "rubrics.jsonl"
EXPECTED = 174


def _jsonl(text: str) -> list:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def fetch(target_dir, hf_token=None, progress=None, cancel=None) -> None:
    if progress is None:
        progress = lambda _msg: None  # noqa: E731
    progress(f"Downloading MAST SCT from {BASE}...")
    items = _jsonl(common.download_text(ITEMS_URL, cancel=cancel, timeout=120))
    rubrics = {str(r["id"]): r for r in _jsonl(common.download_text(RUBRICS_URL, cancel=cancel, timeout=120))}
    if len(items) != EXPECTED:
        raise RuntimeError(f"Unexpected item count: {len(items)} (expected {EXPECTED})")

    samples = []
    for item in items:
        common.check_cancel(cancel)
        item_id = str(item["id"])
        rubric = rubrics.get(item_id)
        if not rubric:
            raise RuntimeError(f"Item {item_id}: missing rubric")
        dist = rubric.get("expert_distribution")
        if not isinstance(dist, list) or len(dist) != 5 or not any(dist):
            raise RuntimeError(f"Item {item_id}: invalid expert distribution {dist!r}")
        source = item.get("source", "unknown")
        samples.append({
            "task_id": f"sct/{item_id}",
            "item_id": item_id,
            "scenario": item["scenario"],
            "hypothesis": item["hypothesis"],
            "new_information": item["new_information"],
            "source": source,
            "source_short": rubric.get("source", source),
            "expert_distribution": [float(w) for w in dist],
        })

    full_path = common.out(target_dir, "data/mast_sct_full.json")
    common.write_json(full_path, samples, indent=2)
    progress(f"Saved {len(samples)} items to {full_path}")

    # Keep the mini set representative of both released subtests.
    adelaide = [s for s in samples if s["source"] == "Adelaide SCT"][:3]
    open_medical = [s for s in samples if s["source"] == "Open Medical SCT"][:2]
    mini = adelaide + open_medical
    if len(mini) != 5:
        raise RuntimeError(f"Could not build a 5-item stratified mini set: {len(mini)}")
    mini_path = common.out(target_dir, "data/mast_sct_mini.json")
    common.write_json(mini_path, mini, indent=2)
    progress(f"Updated {mini_path} with {len(mini)} items")
