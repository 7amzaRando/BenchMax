"""Download the IFEval dataset from Hugging Face."""

from backend.datasets_fetch.common import check_cancel, load_dataset_hf, out, write_json


def fetch(target_dir, hf_token, progress, cancel) -> None:
    progress("Downloading IFEval dataset from google/IFEval (train split)...")
    ds = load_dataset_hf(hf_token, "google/IFEval", split="train", trust_remote_code=True)
    progress(f"Loaded {len(ds)} samples")

    samples = []
    for row in ds:
        check_cancel(cancel)
        samples.append({
            "key": row["key"],
            "prompt": row["prompt"],
            "instruction_id_list": row["instruction_id_list"],
            "kwargs": row["kwargs"],
        })

    full_path = out(target_dir, "data/ifeval_full.json")
    write_json(full_path, samples, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    mini_path = out(target_dir, "data/ifeval_mini.json")
    write_json(mini_path, samples[:5], ensure_ascii=False)
    progress(f"Updated {mini_path} with {min(5, len(samples))} samples")
