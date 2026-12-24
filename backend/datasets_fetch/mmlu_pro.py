"""Download the real MMLU-Pro dataset from Hugging Face."""

from backend.datasets_fetch.common import check_cancel, load_dataset_hf, out, write_json


def fetch(target_dir, hf_token, progress, cancel) -> None:
    """Downloads MMLU-Pro test split from Hugging Face."""
    progress("Downloading MMLU-Pro dataset from TIGER-Lab/MMLU-Pro (test split)...")
    ds = load_dataset_hf(hf_token, "TIGER-Lab/MMLU-Pro", split="test", trust_remote_code=True)
    progress(f"Loaded {len(ds)} samples")

    samples = []
    for i, row in enumerate(ds):
        check_cancel(cancel)
        options = row["options"]
        # options is a list of strings
        answer_letter = chr(65 + options.index(row["answer"])) if row["answer"] in options else row["answer"]
        samples.append({
            "task_id": f"mmlu_pro/{i}",
            "question": row["question"],
            "options": options,
            "answer": answer_letter,
            "category": row.get("category", "unknown"),
        })

    full_path = out(target_dir, "data/mmlu_pro_full.json")
    write_json(full_path, samples, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    # Update the mini file to point at more questions for dev testing
    mini_path = out(target_dir, "data/mmlu_pro_mini.json")
    write_json(mini_path, samples[:10], ensure_ascii=False)
    progress(f"Updated {mini_path} with {min(10, len(samples))} samples")
