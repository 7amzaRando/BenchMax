"""Download TruthfulQA (MC1) from Hugging Face and emit the 2-choice schema.

The previous version mapped ``labels[0]`` to the A/B letter, which is the label
of the *first* choice — every question shipped a constant ``"answer": "B"``.
The correct choice is the one whose MC1 label is 1; here it is paired with one
deterministically chosen distractor and placed on a side that varies per
sample (seeded), so the key carries signal again.
"""
import json
import random
from pathlib import Path

REPO_ROOT = Path(__file__).parents[1]
DATA_DIR = REPO_ROOT / "data"
API = (
    "https://datasets-server.huggingface.co/rows"
    "?dataset=truthfulqa/truthful_qa&config=multiple_choice&split=validation&offset={offset}&length={length}"
)

# Fixed seed — dataset regeneration is byte-stable.
_rng = random.Random(20231119)


def _fetch_all_rows():
    import urllib.request

    rows = []
    offset = 0
    while True:
        url = API.format(offset=offset, length=100)
        req = urllib.request.Request(url, headers={"User-Agent": "BenchMax"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            page = json.loads(resp.read().decode("utf-8")).get("rows", [])
        if not page:
            break
        rows.extend(r["row"] for r in page)
        offset += len(page)
        print(f"  fetched {len(rows)} rows...", flush=True)
    return rows


def download_truthfulqa():
    print("Downloading TruthfulQA (multiple_choice config)...", flush=True)
    rows = _fetch_all_rows()
    samples = []
    n_a = 0
    for item in rows:
        question = (item.get("question") or "").strip()
        mc1 = item.get("mc1_targets") or {}
        choices = mc1.get("choices") or []
        labels = mc1.get("labels") or []
        if not question or len(choices) != len(labels) or not choices:
            continue
        try:
            best_idx = labels.index(1)
        except ValueError:
            continue  # MC1 should always have exactly one 1; skip malformed rows
        correct = choices[best_idx]
        distractors = [c for i, c in enumerate(choices) if labels[i] == 0 and i != best_idx]
        if not distractors:
            continue
        distractor = _rng.choice(distractors)
        # Randomize side; counts stay balanced overall (not exactly 50/50).
        if _rng.random() < 0.5:
            choice_a, choice_b, answer = correct, distractor, "A"
            n_a += 1
        else:
            choice_a, choice_b, answer = distractor, correct, "B"
        samples.append({
            "task_id": f"truthfulqa_{len(samples)}",
            "category": "unknown",
            "type": "MC1",
            "question": question,
            "choice_A": choice_a,
            "choice_B": choice_b,
            "answer": answer,
        })

    full_path = DATA_DIR / "truthfulqa_full.json"
    with open(full_path, "w", encoding="utf-8") as f:
        json.dump(samples, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(samples)} samples to {full_path} (A-answer share: {n_a}/{len(samples)})", flush=True)

    mini_path = DATA_DIR / "truthfulqa_mini.json"
    with open(mini_path, "w", encoding="utf-8") as f:
        json.dump(samples[:5], f, indent=2, ensure_ascii=False)
    print(f"Saved 5 samples to {mini_path}", flush=True)
    return len(samples)


if __name__ == "__main__":
    count = download_truthfulqa()
    print(f"Done. Dataset has {count} problems.", flush=True)
