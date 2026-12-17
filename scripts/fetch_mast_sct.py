"""Download the MAST Script Concordance Test (SCT) open subset.

Writes data/mast_sct_full.json (174 items) and data/mast_sct_mini.json
(5 items: 3 Adelaide + 2 Open Medical).

Source: https://github.com/ARISENetwork/mast (benchmarks/sct/dataset/),
MIT-licensed code and data. The open subset covers 174 of the full 750 items
(the other eight medical-institution sources are held out upstream).
"""
import json
import sys
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).parents[1]
DATA_DIR = REPO_ROOT / "data"

BASE = "https://raw.githubusercontent.com/ARISENetwork/mast/main/benchmarks/sct/dataset/"
ITEMS_URL = BASE + "items.jsonl"
RUBRICS_URL = BASE + "rubrics.jsonl"
EXPECTED = 174

sys.path.insert(0, str(Path(__file__).parent))
from _atomic_io import atomic_write_json  # noqa: E402


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "BenchMax/1.0"})
    with urllib.request.urlopen(req, timeout=120) as response:
        return response.read().decode("utf-8")


def _jsonl(text: str) -> list:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def download():
    print(f"Downloading MAST SCT from {BASE}...")
    items = _jsonl(_get(ITEMS_URL))
    rubrics = {str(r["id"]): r for r in _jsonl(_get(RUBRICS_URL))}
    if len(items) != EXPECTED:
        raise SystemExit(f"Unexpected item count: {len(items)} (expected {EXPECTED})")

    samples = []
    for item in items:
        item_id = str(item["id"])
        rubric = rubrics.get(item_id)
        if not rubric:
            raise SystemExit(f"Item {item_id}: missing rubric")
        dist = rubric.get("expert_distribution")
        if not isinstance(dist, list) or len(dist) != 5 or not any(dist):
            raise SystemExit(f"Item {item_id}: invalid expert distribution {dist!r}")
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

    full_path = DATA_DIR / "mast_sct_full.json"
    atomic_write_json(full_path, samples, indent=2)
    print(f"Saved {len(samples)} items to {full_path}")

    # Keep the mini set representative of both released subtests.
    adelaide = [s for s in samples if s["source"] == "Adelaide SCT"][:3]
    open_medical = [s for s in samples if s["source"] == "Open Medical SCT"][:2]
    mini = adelaide + open_medical
    if len(mini) != 5:
        raise SystemExit(f"Could not build a 5-item stratified mini set: {len(mini)}")
    mini_path = DATA_DIR / "mast_sct_mini.json"
    atomic_write_json(mini_path, mini, indent=2)
    print(f"Updated {mini_path} with {len(mini)} items")


if __name__ == "__main__":
    download()
    count = len(json.loads((DATA_DIR / "mast_sct_full.json").read_text(encoding="utf-8")))
    print(f"Done. Dataset has {count} items.")
