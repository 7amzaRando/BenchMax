"""Download IfBench (allenai/IFBench_test, train split, 300 prompts).

IfBench holds out both the constraint types (55+ new verifiers IFEval never
had) and the prompt source (WildChat). Scored with the vendored official
verifiers in backend/benchmarks/ifbench_official/ (Apache-2.0, github.com/allenai/IFBench).
"""

from backend.datasets_fetch.common import check_cancel, load_dataset_hf, out, write_json


def fetch(target_dir, hf_token, progress, cancel) -> None:
    # Fail loudly if upstream adds an instruction type we do not implement.
    # Imported lazily (inside the function) so importing this module stays
    # stdlib-light.
    from backend.benchmarks.ifbench_official import instructions_registry

    progress("Downloading IfBench (train split)...")
    ds = load_dataset_hf(hf_token, "allenai/IFBench_test", split="train")
    samples = []
    unknown = []
    for item in ds:
        check_cancel(cancel)
        ids = list(item["instruction_id_list"])
        kwargs = list(item["kwargs"])
        for instr_id in ids:
            if instr_id not in instructions_registry.INSTRUCTION_DICT:
                unknown.append(instr_id)
        samples.append({
            "task_id": f"ifbench/{item['key']}",
            "prompt": item["prompt"],
            "instruction_id_list": ids,
            "kwargs": kwargs,
            "category": ids[0] if len(ids) == 1 else "multi",
        })
    if unknown:
        raise AssertionError(
            f"Unknown instruction IDs in dataset (vendored registry is stale): {sorted(set(unknown))}"
        )

    full_path = out(target_dir, "data/ifbench_full.json")
    write_json(full_path, samples, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    # Mini: 3 single-instruction + 2 multi-instruction so quick test exercises
    # both paths (the plain first-5 slice is all count:keywords_multiple).
    singles = [s for s in samples if len(s["instruction_id_list"]) == 1][:3]
    multis = [s for s in samples if len(s["instruction_id_list"]) > 1][:2]
    mini = singles + multis
    if len(singles) < 3 or len(multis) < 2:
        raise AssertionError(f"Cannot build mixed mini: {len(singles)} singles, {len(multis)} multis")
    mini_path = out(target_dir, "data/ifbench_mini.json")
    write_json(mini_path, mini, ensure_ascii=False)
    progress(f"Saved {len(mini)} samples to {mini_path}")
