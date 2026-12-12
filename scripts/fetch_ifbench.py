"""Download IfBench (allenai/IFBench_test, train split, 300 prompts).

IfBench holds out both the constraint types (55+ new verifiers IFEval never
had) and the prompt source (WildChat). Scored with the vendored official
verifiers in backend/benchmarks/ifbench_official/ (Apache-2.0, github.com/allenai/IFBench).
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

# Make the repo root importable when run as `python scripts/fetch_ifbench.py`.
sys.path.insert(0, str(REPO_ROOT))

# Fail loudly if upstream adds an instruction type we do not implement.
from backend.benchmarks.ifbench_official import instructions_registry


def download_ifbench():
    print("Downloading IfBench (train split)...", flush=True)
    ds = load_dataset("allenai/IFBench_test", split="train")
    samples = []
    unknown = []
    for item in ds:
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

    full_path = DATA_DIR / "ifbench_full.json"
    with open(full_path, "w", encoding="utf-8") as f:
        json.dump(samples, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(samples)} samples to {full_path}", flush=True)

    # Mini: 3 single-instruction + 2 multi-instruction so quick test exercises
    # both paths (the plain first-5 slice is all count:keywords_multiple).
    singles = [s for s in samples if len(s["instruction_id_list"]) == 1][:3]
    multis = [s for s in samples if len(s["instruction_id_list"]) > 1][:2]
    mini = singles + multis
    if len(singles) < 3 or len(multis) < 2:
        raise AssertionError(f"Cannot build mixed mini: {len(singles)} singles, {len(multis)} multis")
    mini_path = DATA_DIR / "ifbench_mini.json"
    with open(mini_path, "w", encoding="utf-8") as f:
        json.dump(mini, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(mini)} samples to {mini_path}", flush=True)
    return len(samples)


if __name__ == "__main__":
    count = download_ifbench()
    print(f"Done. Dataset has {count} prompts.", flush=True)
