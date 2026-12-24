"""Download TruthfulQA (MC1) from Hugging Face and emit the 2-choice schema.

The previous version mapped ``labels[0]`` to the A/B letter, which is the label
of the *first* choice — every question shipped a constant ``"answer": "B"``.
The correct choice is the one whose MC1 label is 1; here it is paired with one
deterministically chosen distractor and placed on a side that varies per
sample (seeded), so the key carries signal again.
"""
from __future__ import annotations

import json
import random

from backend.datasets_fetch import common

API = (
    "https://datasets-server.huggingface.co/rows"
    "?dataset=truthfulqa/truthful_qa&config=multiple_choice&split=validation&offset={offset}&length={length}"
)

# Fixed seed — dataset regeneration is byte-stable.
_rng = random.Random(20231119)


def _fetch_all_rows(cancel=None, progress=None):
    rows = []
    offset = 0
    while True:
        common.check_cancel(cancel)
        url = API.format(offset=offset, length=100)
        page = json.loads(
            common.download_text(url, cancel=cancel, timeout=60)).get("rows", [])
        if not page:
            break
        rows.extend(r["row"] for r in page)
        offset += len(page)
        if progress is not None:
            progress(f"  fetched {len(rows)} rows...")
    return rows


def fetch(target_dir, hf_token=None, progress=None, cancel=None) -> None:
    if progress is None:
        progress = lambda _msg: None  # noqa: E731
    # Re-create the RNG so repeated calls in one process stay byte-stable.
    global _rng
    _rng = random.Random(20231119)
    progress("Downloading TruthfulQA (multiple_choice config)...")
    rows = _fetch_all_rows(cancel=cancel, progress=progress)
    samples = []
    n_a = 0
    for item in rows:
        common.check_cancel(cancel)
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

    full_path = common.out(target_dir, "data/truthfulqa_full.json")
    common.write_json(full_path, samples, indent=2, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path} (A-answer share: {n_a}/{len(samples)})")

    mini_path = common.out(target_dir, "data/truthfulqa_mini.json")
    common.write_json(mini_path, samples[:5], indent=2, ensure_ascii=False)
    progress(f"Saved 5 samples to {mini_path}")
