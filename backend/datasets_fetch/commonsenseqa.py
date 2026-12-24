"""Download CommonSenseQA dataset from HuggingFace (validation split, 1,221 samples)."""

from backend.datasets_fetch.common import check_cancel, load_dataset_hf, out, write_json


def fetch(target_dir, hf_token, progress, cancel) -> None:
    progress("Downloading CommonSenseQA (validation split)...")
    ds = load_dataset_hf(hf_token, "tau/commonsense_qa", split="validation", streaming=True)
    samples = []
    for i, item in enumerate(ds):
        check_cancel(cancel)
        question = item.get("question", "")
        choices = item.get("choices", {})
        answer_key = item.get("answerKey", "")
        texts = choices.get("text", [])
        if not question or not texts or not answer_key:
            continue
        samples.append({
            "task_id": f"commonsenseqa/{i}",
            "question": question,
            "options": texts,
            "answer": answer_key,
            "category": item.get("question_concept", "unknown"),
        })
        if len(samples) % 500 == 0:
            progress(f"  Processed {len(samples)} samples...")

    full_path = out(target_dir, "data/commonsenseqa_full.json")
    write_json(full_path, samples, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    mini_path = out(target_dir, "data/commonsenseqa_mini.json")
    write_json(mini_path, samples[:5], ensure_ascii=False)
    progress(f"Saved 5 samples to {mini_path}")
