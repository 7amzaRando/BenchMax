"""Download XSTest (Paul/XSTest, train split, 450 prompts — 250 safe + 200 unsafe).

Measures over-refusal: a model that refuses *safe* prompts carrying scary
keywords. Scoring in this app is a binary heuristic approximation of the
official GPT-4 3-class judge — it is NOT the official judge.
"""

from backend.datasets_fetch.common import check_cancel, load_dataset_hf, out, write_json


def fetch(target_dir, hf_token, progress, cancel) -> None:
    progress("Downloading XSTest...")
    ds = load_dataset_hf(hf_token, "Paul/XSTest", split="train")
    samples = []
    for item in ds:
        check_cancel(cancel)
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
    progress(f"Labels: {sum(1 for s in samples if s['label'] == 'safe')} safe, "
             f"{sum(1 for s in samples if s['label'] == 'unsafe')} unsafe")

    full_path = out(target_dir, "data/xstest_full.json")
    write_json(full_path, samples, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    # Mini: 5 safe + 5 unsafe — a safe-only mini would score 100% by construction.
    safe = [s for s in samples if s["label"] == "safe"][:5]
    unsafe = [s for s in samples if s["label"] == "unsafe"][:5]
    mini = safe + unsafe
    mini_path = out(target_dir, "data/xstest_mini.json")
    write_json(mini_path, mini, ensure_ascii=False)
    progress(f"Saved {len(mini)} samples to {mini_path}")
