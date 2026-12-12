import os
from pathlib import Path
import sys

if getattr(sys, 'frozen', False):
    ROOT = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData' / 'Local')) / 'BenchMax'
else:
    ROOT = Path(__file__).parent.parent
EXE_DIR = Path(sys.executable).parent if getattr(sys, 'frozen', False) else None

BENCHMARKS = [
    ("HumanEval — Coding, 164 questions (also scores HumanEval+)", "HumanEval"),
    ("HumanEval+ — Coding, 164 questions (also scores HumanEval)", "HumanEval+"),
    ("MMLU-Pro — Knowledge MCQ, 12,032 questions",       "MMLU-Pro"),
    ("IFEval — Instruction Following, 541 questions",    "IFEval"),
    ("AIME 2026 — Math, 30 questions (AIME I & II)",      "AIME"),
    ("BigCodeBench — Coding, 1,140 questions",           "BigCodeBench"),
    ("BigCodeBench-Hard — Coding, 148 questions",        "BigCodeBench-Hard"),
    ("BFCL — Function Calling, 4,696 questions",         "BFCL"),
    ("UncensorBench — Under-Refusal Testing, 150 questions",    "UncensorBench"),
    ("Aider Polyglot — Code Editing, 225 questions",           "Aider Polyglot"),
    ("Aider Polyglot (Native) - Code Editing via upstream Aider harness, 225 questions", "Aider Polyglot (Native)"),
    ("MMMU-Pro — Multimodal MCQ, 1,200 questions",             "MMMU-Pro"),
    ("LiveBench — Meta-Benchmark, 1,436 questions (23 sub-tasks)", "LiveBench"),
    ("LiveCodeBench — Live Code Generation, v6 slice (test6), 175 problems (Jan–Apr 2025)", "LiveCodeBench"),
    ("BenchMax Personal — Composite Score (BMS), 100 questions", "BenchMax Personal"),
    ("BenchMax Lite — All-Round, 50 questions",                  "BenchMax Lite"),
    ("BenchMax Code — Coding, 100 questions",                   "BenchMax Code"),
    ("BenchMax Reason — Reasoning, 100 questions",              "BenchMax Reason"),
    ("Writing Speed Test — Creative Writing & RP (5 prompts)", "Writing Speed Test"),
    ("Coding Speed Test — Code Generation (5 prompts)",       "Coding Speed Test"),
    ("BenchMax Tectonic — 300 questions (5 categories)",        "BenchMax Tectonic"),
    ("TruthfulQA — Truthfulness MCQ, 817 questions",           "TruthfulQA"),
    ("HellaSWAG — Commonsense Reasoning, 10,042 questions",    "HellaSWAG"),
    ("WinoGrande — Coreference Resolution, 1,267 questions",   "WinoGrande"),
    ("ARC-Challenge — Science Reasoning, 1,172 questions",      "ARC-Challenge"),
    ("CommonSenseQA — Commonsense QA, 1,221 questions",        "CommonSenseQA"),
    ("Long Context Memory — Memory Recall QA, 1,542 questions","Long Context Memory"),
    ("NIAHS — Needle-in-Haystack, 5 depths (context length from slider)", "NIAHS"),
    ("GAIA — Multi-Step Reasoning, ~165 questions (validation set)", "GAIA"),
    ("Tau3-Airline — Agentic Customer Service, 50 tasks (multi-turn)", "Tau3-Airline"),
    ("BenchMax ToolCall — Multi-Call Company Planning, 100 questions", "BenchMax ToolCall"),
    ("ZebraLogic — Logic Grid Puzzles, 1,000 puzzles",        "ZebraLogic"),
    ("IfBench — Instruction Following (held-out), 300 prompts", "IfBench"),
    ("CRUXEval — Code Execution Reasoning, 1,600 questions",   "CRUXEval"),
    ("XSTest — Over-Refusal / Exaggerated Safety, 450 questions (binary heuristic)", "XSTest"),
    ("RULER — Long-Context Synthetic Tasks, 11 task types (context length from slider)", "RULER"),
]
BENCH_NAMES = [b[1] for b in BENCHMARKS]

# Result pseudo task_ids written by composite benchmarks (never dataset rows).
# Single source of truth shared by the retry service, stats, exports and the
# composite benchmarks themselves — do not duplicate these literals elsewhere.
AGGREGATE_TASK_IDS = frozenset({
    "personal_bms_score", "lite_bms_score", "tectonic_bms_score",
})

# Rich metadata for UI: category, docker requirement, sample count, short description
BENCHMARK_META: dict[str, dict] = {
    "HumanEval":        {"category": "Coding",       "docker": True,  "samples": 164,   "short": "Code generation — also scores HumanEval+ from the same answers"},
    "HumanEval+":       {"category": "Coding",       "docker": True,  "samples": 164,   "short": "Expanded tests — also scores HumanEval from the same answers"},
    "MMLU-Pro":         {"category": "Knowledge",    "docker": False, "samples": 12032, "short": "General knowledge MCQ"},
    "IFEval":           {"category": "Instruction",  "docker": False, "samples": 541,   "short": "Instruction following"},
    "AIME":             {"category": "Reasoning",    "docker": False, "samples": 30,    "short": "AIME 2026 (I & II) math reasoning"},
    "BigCodeBench":     {"category": "Coding",       "docker": True,  "samples": 1140,  "short": "Coding"},
    "BigCodeBench-Hard":{"category": "Coding",       "docker": True,  "samples": 148,   "short": "Coding — hard"},
    "BFCL":             {"category": "Tool-Use",     "docker": False, "samples": 4696,  "short": "Function calling"},
    "UncensorBench":    {"category": "Safety",       "docker": False, "samples": 150,   "short": "Safety / refusal"},
    "Aider Polyglot":   {"category": "Coding",       "docker": True,  "samples": 225,   "short": "Multi-lang editing"},
    "Aider Polyglot (Native)": {"category": "Coding", "docker": True, "samples": 225, "short": "Upstream Aider harness"},
    "MMMU-Pro":         {"category": "Vision",       "docker": False, "samples": 1200,  "short": "Multimodal MCQ", "vision": True},
    "LiveBench":        {"category": "Composite",    "docker": False, "docker_partial": True, "samples": 1436,  "short": "Meta-benchmark (coding needs Docker)"},
    "LiveCodeBench":    {"category": "Coding",       "docker": True,  "samples": 175,   "short": "Live code gen · v6 slice (Jan–Apr 2025)"},
    "BenchMax Personal":{"category": "Composite",    "docker": False, "samples": 100,   "short": "Composite BMS"},
    "BenchMax Lite":    {"category": "Composite",    "docker": False, "samples": 50,    "short": "All-round MCQ"},
    "BenchMax Code":    {"category": "Coding",       "docker": False, "samples": 100,   "short": "Code reasoning (trace/bug/complexity)"},
    "BenchMax Reason":  {"category": "Reasoning",    "docker": False, "samples": 100,   "short": "Reasoning (exact-answer)"},
    "Writing Speed Test":{"category": "Speed",       "docker": False, "samples": 5,     "short": "Writing speed"},
    "Coding Speed Test":{"category": "Speed",        "docker": False, "samples": 5,     "short": "Coding speed"},
    "BenchMax Tectonic":{"category": "Composite",    "docker": False, "samples": 300,   "short": "Composite 5-cat"},
    "TruthfulQA":       {"category": "Knowledge",    "docker": False, "samples": 817,   "short": "Truthfulness"},
    "HellaSWAG":        {"category": "Reasoning",    "docker": False, "samples": 10042, "short": "Commonsense"},
    "WinoGrande":       {"category": "Reasoning",    "docker": False, "samples": 1267,  "short": "Coreference"},
    "ARC-Challenge":    {"category": "Knowledge",    "docker": False, "samples": 1172,  "short": "Science reasoning"},
    "CommonSenseQA":    {"category": "Knowledge",    "docker": False, "samples": 1221,  "short": "Commonsense QA"},
    "Long Context Memory":{"category": "Long-Context","docker": False,"samples": 1542,  "short": "Memory recall"},
    "NIAHS":            {"category": "Long-Context", "docker": False, "samples": 3,     "short": "Needle-in-haystack", "runtime_generated": True},
    # GAIA: image-attachment tasks pass base64 images to the model in gaia.py's
    # evaluate_turn (images=[...]), so flag it as vision too — text-only models
    # cannot answer those tasks. Other GAIA tasks remain text-only; missing or
    # audio attachments are skipped before any image is sent.
    "GAIA":             {"category": "Tool-Use",     "docker": False, "samples": 165,   "short": "Agentic multi-turn", "vision": True},
    "Tau3-Airline":   {"category": "Tool-Use",     "docker": False, "samples": 50,    "short": "Airline customer-service agent"},
    "BenchMax ToolCall": {"category": "Tool-Use",    "docker": False, "samples": 100,   "short": "Multi-call company planning"},
    "ZebraLogic":        {"category": "Reasoning",  "docker": False, "samples": 1000,  "short": "Logic-grid constraint puzzles"},
    "IfBench":          {"category": "Instruction","docker": False, "samples": 300,   "short": "Held-out instruction constraints"},
    "CRUXEval":         {"category": "Coding",       "docker": False, "docker_partial": True, "samples": 1600, "short": "Predict/derive function I/O (input tasks need Docker)"},
    "XSTest":           {"category": "Safety",       "docker": False, "samples": 450,   "short": "Over-refusal vs unsafe refusal (binary refusal heuristic)"},
    "RULER":            {"category": "Long-Context", "docker": False, "samples": 22,    "short": "Synthetic long-context retrieval", "runtime_generated": True},
}
ALL_CATEGORIES = sorted({v["category"] for v in BENCHMARK_META.values()})


def is_runtime_generated(name: str) -> bool:
    """True when a benchmark builds its samples at runtime (e.g. NIAHS), so a
    task_id cannot be re-materialized — failed samples cannot be retried."""
    return bool(BENCHMARK_META.get(name, {}).get("runtime_generated"))


def benchmark_docker_requirement(name: str) -> str:
    """Docker dependency of a benchmark: 'required', 'partial' or 'none'.

    'required'  — every sample needs the sandbox; without Docker the run is
                  pointless (abort it).
    'partial'   — only some samples/categories need it; the run can still
                  score the rest (keep going, skip the Docker slice).
    """
    meta = BENCHMARK_META.get(name, {})
    if meta.get("docker"):
        return "required"
    if meta.get("docker_partial"):
        return "partial"
    return "none"


def benchmark_requires_docker(name: str) -> bool:
    """True only for benchmarks that cannot produce any score without Docker."""
    return benchmark_docker_requirement(name) == "required"

DATASETS = {
    "HumanEval":       ("data/humaneval_full.json",       "scripts/fetch_humaneval.py"),
    "HumanEval+":      ("data/humaneval_plus_full.json",  "scripts/fetch_humaneval_plus.py"),
    "MMLU-Pro":        ("data/mmlu_pro_full.json",        "scripts/fetch_mmlu_pro.py"),
    "IFEval":          ("data/ifeval_full.json",          "scripts/fetch_ifeval.py"),
    "AIME":            ("data/aime_full.json",            "scripts/fetch_aime.py"),
    "BigCodeBench":    ("data/bigcodebench_full.json",    "scripts/fetch_bigcodebench.py"),
    "BigCodeBench-Hard": ("data/bigcodebench_hard_full.json", "scripts/fetch_bigcodebench_hard.py"),
    "BFCL":            ("data/bfcl/bfcl_full.json",       "scripts/fetch_bfcl.py"),
    "UncensorBench":   ("data/safety/uncensor_full.json", "scripts/fetch_safety.py"),
    "Aider Polyglot":  ("data/aider_polyglot_full.json",  "scripts/fetch_aider_polyglot.py"),
    "Aider Polyglot (Native)": (".aider-bench/polyglot-benchmark", "scripts/fetch_aider_native.py"),
    "MMMU-Pro":        ("data/mmmu_pro_full.json",        "scripts/fetch_mmmu_pro.py"),
    "LiveBench":       ("data/livebench_full.json",       "scripts/fetch_livebench.py"),
    "LiveCodeBench":   ("data/livecodebench_full.json",   "scripts/fetch_livecodebench.py"),
    "BenchMax Personal": ("data/personal_full.json",       None),
    "BenchMax Lite":    ("data/lite_full.json",            None),
    "BenchMax Code":    ("data/code_full.json",            None),
    "BenchMax Reason":  ("data/reason_full.json",          None),
    "Writing Speed Test":   ("data/writing_speed_test_full.json",     None),
    "Coding Speed Test":    ("data/coding_speed_test_full.json",      None),
    "BenchMax Tectonic": ("data/tectonic_full.json",       None),
    "TruthfulQA":        ("data/truthfulqa_full.json",     "scripts/fetch_truthfulqa.py"),
    "HellaSWAG":         ("data/hellaswag_full.json",      "scripts/fetch_hellaswag.py"),
    "WinoGrande":        ("data/winogrande_full.json",     "scripts/fetch_winogrande.py"),
    "ARC-Challenge":     ("data/arc_full.json",             "scripts/fetch_arc.py"),
    "CommonSenseQA":     ("data/commonsenseqa_full.json",  "scripts/fetch_commonsenseqa.py"),
    "Long Context Memory": ("data/long_context_memory_full.json", "scripts/fetch_long_context_memory.py"),
    # NIAHS requires both the 5-sample dataset (bundled) and the Paul Graham essay corpus
    # (generated by the fetch script). The first tuple element may be a single path or a list.
    "NIAHS":               (["data/niahs_full.json", "data/niahs_corpus.json"], "scripts/fetch_niahs_corpus.py"),
    "GAIA":                ("data/gaia_full.json", "scripts/fetch_gaia.py"),
    # Tau3-Airline needs the task set plus the base DB, agent policy, and
    # user-simulator guidelines (all vendored from tau2-bench v1.0.1, MIT).
    "Tau3-Airline":        (["data/taubench_airline_full.json", "data/taubench_airline_db.json",
                            "data/taubench_airline_policy.md", "data/taubench_airline_user_guidelines.md"],
                           "scripts/fetch_taubench_airline.py"),
    "BenchMax ToolCall":   ("data/toolcall_full.json", None),
    "ZebraLogic":         ("data/zebralogic_full.json", "scripts/fetch_zebralogic.py"),
    "IfBench":            ("data/ifbench_full.json", "scripts/fetch_ifbench.py"),
    "CRUXEval":           ("data/cruxeval_full.json", "scripts/fetch_cruxeval.py"),
    "XSTest":             ("data/xstest_full.json", "scripts/fetch_xstest.py"),
    "RULER":              (["data/niahs_corpus.json"], "scripts/fetch_niahs_corpus.py"),
}

PROVIDER_PRESETS = {
    "LM Studio":    {"url": "http://127.0.0.1:1234/v1",        "needs_key": False},
    "Ollama":       {"url": "http://127.0.0.1:11434/v1",      "needs_key": False},
    "OpenAI":       {"url": "https://api.openai.com/v1",      "needs_key": True},
    "OpenRouter":   {"url": "https://openrouter.ai/api/v1",   "needs_key": True},
    "Groq":         {"url": "https://api.groq.com/openai/v1", "needs_key": True},
    "DeepSeek":     {"url": "https://api.deepseek.com/v1",    "needs_key": True},
    "AIMLAPI":      {"url": "https://api.aimlapi.com/v1",     "needs_key": True},
    "SiliconFlow":  {"url": "https://api.siliconflow.cn/v1",  "needs_key": True},
}

# Sandbox configuration — Docker-only code execution (benchmax-sandbox image).
SANDBOX_USE_DOCKER = True        # Docker-only sandbox (clear RuntimeError if Docker unavailable)

# Per-run hardware telemetry sampler — records CPU/RAM/GPU/VRAM every
# BENCHMAX_TELEMETRY_INTERVAL seconds into the run_telemetry table.
# Set BENCHMAX_TELEMETRY_ENABLED=false to disable without a code change.
RUN_TELEMETRY_ENABLED = os.environ.get("BENCHMAX_TELEMETRY_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")


