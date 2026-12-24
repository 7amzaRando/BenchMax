"""Download the BigCodeBench dataset from Hugging Face.

Also covers BigCodeBench-Hard (``bigcode/bigcodebench-hard``, ``v0.1.4``):
the hard script's exact fields/source/split are preserved in
:func:`fetch_bigcodebench_hard`.
"""

from backend.datasets_fetch.common import check_cancel, load_dataset_hf, out, write_json


def _fetch(target_dir, hf_token, progress, cancel, *, dataset, split,
           trust_remote_code, task_prefix, prompt_field, packages_field,
           full_name, mini_name, intro_message, loaded_message):
    progress(intro_message)
    kwargs = {"split": split}
    if trust_remote_code:
        kwargs["trust_remote_code"] = True
    ds = load_dataset_hf(hf_token, dataset, **kwargs)
    if loaded_message:
        progress(loaded_message.format(count=len(ds)))

    samples = []
    for i, row in enumerate(ds):
        check_cancel(cancel)
        samples.append({
            "task_id": f"{task_prefix}/{i}",
            "prompt": row[prompt_field],
            "entry_point": row["entry_point"],
            "canonical_solution": row["canonical_solution"],
            "test": row["test"],
            "required_packages": row.get(packages_field, []),
        })

    full_path = out(target_dir, f"data/{full_name}")
    write_json(full_path, samples, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    mini_path = out(target_dir, f"data/{mini_name}")
    write_json(mini_path, samples[:5], ensure_ascii=False)
    progress(f"Updated {mini_path} with 5 samples")


def fetch_bigcodebench(target_dir, hf_token, progress, cancel) -> None:
    _fetch(
        target_dir, hf_token, progress, cancel,
        dataset="bigcode/bigcodebench",
        split="v1.2",
        trust_remote_code=True,
        task_prefix="BigCodeBench",
        prompt_field="prompt",
        packages_field="required_packages",
        full_name="bigcodebench_full.json",
        mini_name="bigcodebench_mini.json",
        intro_message="Downloading BigCodeBench dataset from bigcode/bigcodebench (v1.2 subset)...",
        loaded_message="Loaded {count} samples",
    )


def fetch_bigcodebench_hard(target_dir, hf_token, progress, cancel) -> None:
    _fetch(
        target_dir, hf_token, progress, cancel,
        dataset="bigcode/bigcodebench-hard",
        split="v0.1.4",
        trust_remote_code=False,
        task_prefix="BigCodeBench-Hard",
        prompt_field="instruct_prompt",
        packages_field="libs",
        full_name="bigcodebench_hard_full.json",
        mini_name="bigcodebench_hard_mini.json",
        intro_message="Downloading BigCodeBench-Hard (v0.1.4)...",
        loaded_message="",
    )
