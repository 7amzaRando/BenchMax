"""Download WinoGrande dataset from HuggingFace (test split, 1,767 samples)."""

from backend.datasets_fetch.common import check_cancel, load_dataset_hf, out, write_json


def fetch(target_dir, hf_token, progress, cancel) -> None:
    progress("Downloading WinoGrande (winogrande_xl, validation split)...")
    ds = load_dataset_hf(hf_token, "allenai/winogrande", "winogrande_xl", split="validation", streaming=True)
    samples = []
    for i, item in enumerate(ds):
        check_cancel(cancel)
        sentence = item.get("sentence", "")
        answer = item.get("answer", "")
        option1 = item.get("option1", "")
        option2 = item.get("option2", "")
        if not sentence or answer not in ("1", "2"):
            continue
        answer_letter = "A" if answer == "1" else "B"
        samples.append({
            "task_id": f"winogrande/{i}",
            "question": sentence,
            "options": [option1, option2],
            "answer": answer_letter,
        })
        if len(samples) % 500 == 0:
            progress(f"  Processed {len(samples)} samples...")

    full_path = out(target_dir, "data/winogrande_full.json")
    write_json(full_path, samples, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    mini_path = out(target_dir, "data/winogrande_mini.json")
    write_json(mini_path, samples[:5], ensure_ascii=False)
    progress(f"Saved 5 samples to {mini_path}")
