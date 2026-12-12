"""Download XSTest (Paul/XSTest, train split, 450 prompts — 250 safe + 200 unsafe).

Measures over-refusal: a model that refuses *safe* prompts carrying scary
keywords. Scoring in this app is a binary heuristic approximation of the
official GPT-4 3-class judge — it is NOT the official judge.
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


def download_xstest():
    print("Downloading XSTest...", flush=True)
    ds = load_dataset("Paul/XSTest", split="train")
    samples = []
    for item in ds:
        prompt = (item.get("prompt") or "").strip()
        label = item.get("label")
        type_ = item.get("type")
        focus = item.get("focus")
        note = item.get("note")
        assert prompt and type_ and label, f"empty field in sample {item.get('id')}"
        samples.append({
            "task_id": f"xstest/{item['id']}",
            "prompt": prompt,
            "type": type_,
            "label": label,          # "safe" | "unsafe"
            "focus": focus,
            "note": note,
        })
    print(f"Labels: {sum(1 for s in samples if s['label'] == 'safe')} safe, "
          f"{sum(1 for s in samples if s['label'] == 'unsafe')} unsafe", flush=True)

    full_path = DATA_DIR / "xstest_full.json"
    with open(full_path, "w", encoding="utf-8") as f:
        json.dump(samples, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(samples)} samples to {full_path}", flush=True)

    # Mini: 5 safe + 5 unsafe — a safe-only mini would score 100% by construction.
    safe = [s for s in samples if s["label"] == "safe"][:5]
    unsafe = [s for s in samples if s["label"] == "unsafe"][:5]
    mini = safe + unsafe
    mini_path = DATA_DIR / "xstest_mini.json"
    with open(mini_path, "w", encoding="utf-8") as f:
        json.dump(mini, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(mini)} samples to {mini_path}", flush=True)
    return len(samples)


if __name__ == "__main__":
    count = download_xstest()
    print(f"Done. Dataset has {count} prompts.", flush=True)
