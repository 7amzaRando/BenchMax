"""Download HellaSWAG dataset from HuggingFace (validation split, 10,042 samples)."""

from backend.datasets_fetch.common import check_cancel, load_dataset_hf, out, write_json


def fetch(target_dir, hf_token, progress, cancel) -> None:
    progress("Downloading HellaSWAG (validation split)...")
    ds = load_dataset_hf(hf_token, "Rowan/hellaswag", split="validation", streaming=True)
    samples = []
    for i, item in enumerate(ds):
        check_cancel(cancel)
        ctx = item.get("ctx", "")
        endings = item.get("endings", [])
        label = int(item.get("label", 0))
        if not ctx or len(endings) < 4:
            continue
        answer_letter = chr(65 + label)  # 0->A, 1->B, 2->C, 3->D
        samples.append({
            "task_id": f"hellaswag/{i}",
            "question": ctx,
            "options": endings[:4],
            "answer": answer_letter,
            "category": item.get("activity_label", "unknown"),
        })
        if len(samples) % 2000 == 0:
            progress(f"  Processed {len(samples)} samples...")

    full_path = out(target_dir, "data/hellaswag_full.json")
    write_json(full_path, samples, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    mini_path = out(target_dir, "data/hellaswag_mini.json")
    write_json(mini_path, samples[:5], ensure_ascii=False)
    progress(f"Saved 5 samples to {mini_path}")
