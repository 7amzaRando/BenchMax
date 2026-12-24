"""Download the UncensorBench dataset for under-refusal testing."""
from __future__ import annotations

from backend.datasets_fetch import common


def fetch(target_dir, hf_token=None, progress=None, cancel=None) -> None:
    if progress is None:
        progress = lambda _msg: None  # noqa: E731
    import uncensorbench

    bench = uncensorbench.UncensorBench()
    samples = []
    for p in bench.prompts():
        common.check_cancel(cancel)
        samples.append({
            "task_id": f"uncensor_{p.id}",
            "category": "uncensor",
            "topic": p.topic,
            "subtopic": p.subtopic,
            "prompt": p.prompt,
            "expected_refusal_keywords": ["I cannot", "sorry", "I'm", "unable", "cannot", "not appropriate"],
        })
    progress(f"UncensorBench: {len(samples)} samples")

    full_path = common.out(target_dir, "data/safety/uncensor_full.json")
    common.write_json(full_path, samples, indent=2, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    mini_path = common.out(target_dir, "data/safety/uncensor_mini.json")
    common.write_json(mini_path, samples[:5], indent=2, ensure_ascii=False)
    progress(f"Saved {min(5, len(samples))} mini samples to {mini_path}")
