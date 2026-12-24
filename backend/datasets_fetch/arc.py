"""Download ARC-Challenge dataset from HuggingFace (test split, 1,172 samples)."""

from backend.datasets_fetch.common import check_cancel, load_dataset_hf, out, write_json


def fetch(target_dir, hf_token, progress, cancel) -> None:
    progress("Downloading ARC-Challenge (test split)...")
    ds = load_dataset_hf(hf_token, "allenai/ai2_arc", "ARC-Challenge", split="test", streaming=True)
    samples = []
    for i, item in enumerate(ds):
        check_cancel(cancel)
        question = item.get("question", "")
        choices = item.get("choices", {})
        answer_key = item.get("answerKey", "")
        texts = choices.get("text", [])
        if not question or not texts or not answer_key:
            continue
        # ARC ships answerKey as 1-4 for a few legacy items; normalize to letters
        # against the option count so letter-only scorers stay gradeable.
        if answer_key.isdigit():
            idx = int(answer_key) - 1
            if 0 <= idx < len(texts):
                answer_key = chr(ord("A") + idx)
        elif len(answer_key) == 1 and answer_key.isupper():
            pass
        else:
            continue  # unrecognizable key — don't ship an unwinnable sample
        samples.append({
            "task_id": f"arc/{i}",
            "question": question,
            "options": texts,
            "answer": answer_key,
            "category": "ARC-Challenge",
        })
        if len(samples) % 500 == 0:
            progress(f"  Processed {len(samples)} samples...")

    full_path = out(target_dir, "data/arc_full.json")
    write_json(full_path, samples, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    mini_path = out(target_dir, "data/arc_mini.json")
    write_json(mini_path, samples[:5], ensure_ascii=False)
    progress(f"Saved 5 samples to {mini_path}")
