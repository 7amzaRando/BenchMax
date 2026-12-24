"""Download ZebraLogic (WildEval/ZebraLogic, grid_mode/test, 1,000 puzzles).

CRITICAL: use WildEval/ZebraLogic only — the allenai/ZebraLogicBench mirror has
its solutions masked with "___" and cannot be graded. The guard below refuses
to write a masked dataset.
"""

from backend.datasets_fetch.common import check_cancel, load_dataset_hf, out, write_json


def fetch(target_dir, hf_token, progress, cancel) -> None:
    # Imported lazily (inside the function) so importing this module stays
    # stdlib-light; build_official_prompt is from backend.benchmarks.zebralogic.
    from backend.benchmarks.zebralogic import build_official_prompt

    def build_prompt(item) -> str:
        return build_official_prompt(item["puzzle"], item["solution"])

    progress("Downloading ZebraLogic (grid_mode, test split)...")
    ds = load_dataset_hf(hf_token, "WildEval/ZebraLogic", "grid_mode", split="test")
    samples = []
    for item in ds:
        check_cancel(cancel)
        solution = item["solution"]
        # Fetch-script guard: never write a masked (allenai mirror) dataset.
        cells = [c for row in solution["rows"] for c in row]
        assert cells and all(c != "___" for c in cells), (
            "Masked solutions detected — you are using allenai/ZebraLogicBench, "
            "switch to WildEval/ZebraLogic"
        )
        size = item["size"]  # e.g. "5*6" = houses*attributes
        samples.append({
            "task_id": f"zebralogic/{item['id']}",
            "prompt": build_prompt(item),
            "size": size,
            "category": size.replace("*", "x"),
            "solution": solution,
            "puzzle_id": item["id"],
        })

    full_path = out(target_dir, "data/zebralogic_full.json")
    write_json(full_path, samples, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    # Mini: one puzzle per headline bucket (2x2, 3x3, 4x4, 5x5, 6x6) so quick
    # test is not degenerate.
    mini = []
    for bucket in ("2*2", "3*3", "4*4", "5*5", "6*6"):
        for s in samples:
            if s["size"] == bucket:
                mini.append(s)
                break
        else:
            raise AssertionError(f"No {bucket} puzzle found in dataset")
    mini_path = out(target_dir, "data/zebralogic_mini.json")
    write_json(mini_path, mini, ensure_ascii=False)
    progress(f"Saved {len(mini)} samples to {mini_path}")
