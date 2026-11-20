"""Download SciCode1/SciCode problems (65 test + 15 validation = 80 problems)
and the numeric test data (test_data.h5) from the upstream Google Drive folder.

The Drive folder is linked from the upstream README
(https://github.com/scicode-bench/SciCode). test_data.h5 is NOT on HuggingFace —
without it nothing can be graded. If the download fails, place test_data.h5
manually at data/scicode_test_data.h5 and re-run; the script exits non-zero
instead of writing a dataset that cannot be scored.
"""
import json
import sys
from pathlib import Path

try:
    from datasets import load_dataset
    import gdown
except ImportError:
    sys.exit("Missing fetch dependencies. Run: .venv\\Scripts\\python -m pip install -r backend\\requirements-scripts.txt")

REPO_ROOT = Path(__file__).parents[1]
DATA_DIR = REPO_ROOT / "data"
DRIVE_FOLDER = "https://drive.google.com/drive/folders/1W5GZW6_bdiDAiipuFMqdUhvUaHIj6-pR?usp=drive_link"
H5_PATH = DATA_DIR / "scicode_test_data.h5"


def classify(dependencies: str) -> str:
    deps = (dependencies or "").lower()
    if any(tok in deps for tok in ("matplotlib", "plt", "plot")):
        return "Visualization"
    if any(tok in deps for tok in ("sympy", "symbolic")):
        return "Symbolic"
    if any(tok in deps for tok in ("scipy", "numpy", "mesh", "gradient", "integral", "ode", "solve_ivp")):
        return "Numerical"
    return "Scientific"


def download_scicode() -> None:
    print("Downloading SciCode1/SciCode (test + validation)...", flush=True)
    problems = []
    for split in ("test", "validation"):
        ds = load_dataset("SciCode1/SciCode", split=split)
        problems.extend(ds)
    assert len(problems) == 80, f"expected 80 problems, got {len(problems)}"

    sub_steps = sum(len(p["sub_steps"]) for p in problems)
    print(f"Problems: {len(problems)}, sub-steps: {sub_steps}", flush=True)

    samples = []
    for p in problems:
        samples.append({
            "task_id": f"scicode/{p['problem_id']}",
            "problem_id": str(p["problem_id"]),
            "problem_name": p["problem_name"],
            "description": p["problem_description_main"],
            "background": p["problem_background_main"],
            "io": p["problem_io"],
            "dependencies": p["required_dependencies"],
            "sub_steps": [
                {
                    "step_number": s["step_number"],
                    "description": s["step_description_prompt"],
                    "background": s["step_background"],
                    "function_header": s["function_header"],
                    "test_cases": list(s["test_cases"]),
                    "return_line": s["return_line"],
                    "ground_truth": s.get("ground_truth_code") or "",
                }
                for s in p["sub_steps"]
            ],
            "category": classify(p["required_dependencies"]),
        })

    full_path = DATA_DIR / "scicode_full.json"
    with open(full_path, "w", encoding="utf-8") as f:
        json.dump(samples, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(samples)} problems to {full_path}", flush=True)

    # Mini: 5 problems with <=3 sub-steps (quick test must not take an hour).
    # Mini exercises multi-step accumulation: prefer 2-3-step problems over
    # single-step ones (same shape as the full task; verifier prompts accumulate).
    mini = [s for s in samples if 2 <= len(s["sub_steps"]) <= 3][:5]
    if len(mini) < 5:
        mini = (mini + [s for s in samples if len(s["sub_steps"]) == 1])[:5]
    if len(mini) < 5:
        raise AssertionError(f"not enough small problems for a mini dataset ({len(mini)})")
    mini_path = DATA_DIR / "scicode_mini.json"
    with open(mini_path, "w", encoding="utf-8") as f:
        json.dump(mini, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(mini)} problems to {mini_path}", flush=True)

    # Numeric test data (~1 GB, not on HF). Required — nothing can be graded without it.
    if H5_PATH.exists() and H5_PATH.stat().st_size > 1_000_000:
        print(f"test_data.h5 already present ({H5_PATH.stat().st_size:,} bytes) — skipping download.", flush=True)
        return
    print("Downloading test_data.h5 from Google Drive (~1 GB)...", flush=True)
    tmp_dir = DATA_DIR / ".scicode_h5_tmp"
    tmp_dir.mkdir(exist_ok=True)
    try:
        gdown.download_folder(DRIVE_FOLDER, output=str(tmp_dir), quiet=False)
    except Exception as e:
        print(f"\nFATAL: could not download test_data.h5 from Google Drive: {e}", flush=True)
        print("Place test_data.h5 manually at data/scicode_test_data.h5 and re-run.", flush=True)
        sys.exit(1)
    h5_candidates = list(tmp_dir.rglob("*.h5"))
    if not h5_candidates:
        print("\nFATAL: Drive folder downloaded but contained no .h5 file.", flush=True)
        sys.exit(1)
    h5 = max(h5_candidates, key=lambda p: p.stat().st_size)
    h5.replace(H5_PATH)
    try:
        import shutil
        shutil.rmtree(tmp_dir)
    except Exception:
        pass
    if H5_PATH.stat().st_size < 1_000_000:
        print(f"\nFATAL: downloaded H5 is suspiciously small ({H5_PATH.stat().st_size} bytes).", flush=True)
        sys.exit(1)
    print(f"Saved {H5_PATH} ({H5_PATH.stat().st_size:,} bytes)", flush=True)


if __name__ == "__main__":
    print("SciCode fetch — note: the Google Drive download is ~1 GB.", flush=True)
    download_scicode()
    print("Done.", flush=True)
