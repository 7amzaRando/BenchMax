from backend.benchmarks.mcq import GenericMCQBenchmark


class ARCBenchmark(GenericMCQBenchmark):
    dataset_file = "arc_full.json"
    # 3 ARC samples carry 5 options (genuine ARC items); the shown-option
    # intersection keeps A-D for the rest.
    valid_letters = "A-E"
    fetch_hint = "Run 'scripts/fetch_arc.py' to download it."
