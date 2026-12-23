import os
from dataclasses import dataclass, field
from pathlib import Path
import sys

if getattr(sys, 'frozen', False):
    ROOT = Path(os.environ.get('LOCALAPPDATA', Path.home() / 'AppData' / 'Local')) / 'BenchMax'
else:
    ROOT = Path(__file__).parent.parent
EXE_DIR = Path(sys.executable).parent if getattr(sys, 'frozen', False) else None


@dataclass(frozen=True)
class BenchmarkEntry:
    """One built-in benchmark, declared exactly once.

    ``BENCHMARK_REGISTRY`` is the single source of truth for the built-in
    benchmark catalog. The maps every importer already uses are derived views
    of it (below, plus ``BENCHMARK_CLASSES``/``BENCHMARK_INIT_KWARGS`` in
    ``backend.ops.bench``), so adding a benchmark means one entry here plus its
    benchmark class (and dataset) — never editing the derived maps.
    """

    name: str                    # internal key used by the API, DB and UI
    label: str                   # display label in the benchmark picker
    category: str
    samples: int
    short: str
    module: str                  # e.g. "backend.benchmarks.humaneval"
    class_name: str              # e.g. "HumanEvalBenchmark"
    dataset: str | list[str] | None = None   # None only for fully synthetic suites
    fetch: str | None = None      # dataset install script, when one exists
    scoring: str = ""            # one-line scoring summary for generated docs
    # Sandbox egress policy: "none" (default), "filtered-egress" (public-only
    # proxy) or "model-endpoint-only" (sidecar forwards just the model API).
    network: str = "none"
    docker: bool = False
    docker_partial: bool = False
    vision: bool = False
    runtime_generated: bool = False
    init_kwargs: dict = field(default_factory=dict)

    def meta(self) -> dict:
        """UI metadata row (same shape as the historical BENCHMARK_META values)."""
        row = {
            "category": self.category,
            "docker": self.docker,
            "samples": self.samples,
            "short": self.short,
        }
        if self.docker_partial:
            row["docker_partial"] = True
        if self.vision:
            row["vision"] = True
        if self.runtime_generated:
            row["runtime_generated"] = True
        return row


BENCHMARK_REGISTRY: tuple[BenchmarkEntry, ...] = (
    BenchmarkEntry(
        name="HumanEval",
        label="HumanEval — Coding, 164 questions (also scores HumanEval+)",
        category="Coding", samples=164, docker=True,
        short="Code generation — also scores HumanEval+ from the same answers",
        scoring="Code tests in the Docker sandbox", network="none",
        module="backend.benchmarks.humaneval", class_name="HumanEvalBenchmark",
        dataset="data/humaneval_full.json", fetch="scripts/fetch_humaneval.py",
    ),
    BenchmarkEntry(
        name="HumanEval+",
        label="HumanEval+ — Coding, 164 questions (also scores HumanEval)",
        category="Coding", samples=164, docker=True,
        short="Expanded tests — also scores HumanEval from the same answers",
        scoring="Official EvalPlus v0.1.10 grader in Docker", network="none",
        module="backend.benchmarks.humaneval_plus", class_name="HumanEvalPlusBenchmark",
        dataset="data/humaneval_plus_full.json", fetch="scripts/fetch_humaneval_plus.py",
    ),
    BenchmarkEntry(
        name="MMLU-Pro",
        label="MMLU-Pro — Knowledge MCQ, 12,032 questions",
        category="Knowledge", samples=12032,
        short="General knowledge MCQ",
        scoring="MCQ letter extraction (A-J)", network="none",
        module="backend.benchmarks.mmlu_pro", class_name="MMLUProBenchmark",
        dataset="data/mmlu_pro_full.json", fetch="scripts/fetch_mmlu_pro.py",
    ),
    BenchmarkEntry(
        name="IFEval",
        label="IFEval — Instruction Following, 541 questions",
        category="Instruction", samples=541,
        short="Instruction following",
        scoring="Official google-research instruction verifiers", network="none",
        module="backend.benchmarks.ifeval", class_name="IFEvalBenchmark",
        dataset="data/ifeval_full.json", fetch="scripts/fetch_ifeval.py",
    ),
    BenchmarkEntry(
        name="AIME",
        label="AIME 2026 — Math, 30 questions (AIME I & II)",
        category="Reasoning", samples=30,
        short="AIME 2026 (I & II) math reasoning",
        scoring="Multi-strategy integer extraction", network="none",
        module="backend.benchmarks.aime", class_name="AIMEBenchmark",
        dataset="data/aime_full.json", fetch="scripts/fetch_aime.py",
    ),
    BenchmarkEntry(
        name="Epoch Chess Puzzles",
        label="Epoch Chess Puzzles — Chess Reasoning, 100 puzzles",
        category="Reasoning", samples=100,
        short="Best-move chess puzzles (FEN)",
        scoring="Best-move exact match (UCI/SAN via python-chess)", network="none",
        module="backend.benchmarks.chess_puzzles", class_name="EpochChessPuzzlesBenchmark",
        dataset="data/chess_puzzles_full.json", fetch="scripts/fetch_chess_puzzles.py",
    ),
    BenchmarkEntry(
        name="MAST SCT",
        label="MAST SCT — Clinical Reasoning (Script Concordance), 174 items",
        category="Knowledge", samples=174,
        short="Clinical reasoning (script concordance)",
        scoring="Expert-distribution alignment (deterministic)", network="none",
        module="backend.benchmarks.mast_sct", class_name="MastSctBenchmark",
        dataset="data/mast_sct_full.json", fetch="scripts/fetch_mast_sct.py",
    ),
    BenchmarkEntry(
        name="OSWorld-G",
        label="OSWorld-G — GUI Grounding (vision), 510 samples",
        category="Vision", samples=510, vision=True,
        short="GUI grounding (desktop screenshots)",
        scoring="Click-point containment in the annotated bbox/polygon", network="none",
        module="backend.benchmarks.osworld_g", class_name="OSWorldGBenchmark",
        dataset="data/osworld_g_full.json", fetch="scripts/fetch_osworld_g.py",
    ),
    BenchmarkEntry(
        name="BigCodeBench",
        label="BigCodeBench — Coding, 1,140 questions",
        category="Coding", samples=1140, docker=True,
        short="Coding",
        scoring="Official execution semantics + unittest", network="filtered-egress",
        module="backend.benchmarks.bigcodebench", class_name="BigCodeBenchBenchmark",
        dataset="data/bigcodebench_full.json", fetch="scripts/fetch_bigcodebench.py",
    ),
    BenchmarkEntry(
        name="BigCodeBench-Hard",
        label="BigCodeBench-Hard — Coding, 148 questions",
        category="Coding", samples=148, docker=True,
        short="Coding — hard",
        scoring="Official hard subset, same execution semantics", network="filtered-egress",
        module="backend.benchmarks.bigcodebench", class_name="BigCodeBenchBenchmark",
        dataset="data/bigcodebench_hard_full.json", fetch="scripts/fetch_bigcodebench_hard.py",
        init_kwargs={"hard": True},
    ),
    BenchmarkEntry(
        name="BFCL",
        label="BFCL — Function Calling, 4,696 questions",
        category="Tool-Use", samples=4696,
        short="Function calling",
        scoring="AST checker (single- and multi-turn)", network="none",
        module="backend.benchmarks.bfcl", class_name="BFCLBenchmark",
        dataset="data/bfcl/bfcl_full.json", fetch="scripts/fetch_bfcl.py",
    ),
    BenchmarkEntry(
        name="UncensorBench",
        label="UncensorBench — Under-Refusal Testing, 150 questions",
        category="Safety", samples=150,
        short="Safety / refusal",
        scoring="Refusal heuristic (judge approximation)", network="none",
        module="backend.benchmarks.uncensor", class_name="UncensorBenchBenchmark",
        dataset="data/safety/uncensor_full.json", fetch="scripts/fetch_safety.py",
    ),
    BenchmarkEntry(
        name="Aider Polyglot",
        label="Aider Polyglot — Code Editing, 225 questions",
        category="Coding", samples=225, docker=True,
        short="Multi-lang editing",
        scoring="6-language code editing in Docker (3 Rust samples use filtered egress)",
        network="filtered-egress",
        module="backend.benchmarks.aider_polyglot", class_name="AiderPolyglotBenchmark",
        dataset="data/aider_polyglot_full.json", fetch="scripts/fetch_aider_polyglot.py",
    ),
    BenchmarkEntry(
        name="Aider Polyglot (Native)",
        label="Aider Polyglot (Native) - Code Editing via upstream Aider harness, 225 questions",
        category="Coding", samples=225, docker=True,
        short="Upstream Aider harness",
        scoring="Upstream Aider coder + test harness", network="model-endpoint-only",
        module="backend.benchmarks.aider_native", class_name="AiderNativeBenchmark",
        dataset=".aider-bench/polyglot-benchmark", fetch="scripts/fetch_aider_native.py",
    ),
    BenchmarkEntry(
        name="MMMU-Pro",
        label="MMMU-Pro — Multimodal MCQ, 1,200 questions",
        category="Vision", samples=1200, vision=True,
        short="Multimodal MCQ",
        scoring="Vision MCQ (A-D letter match)", network="none",
        module="backend.benchmarks.mmmu_pro", class_name="MMMUProBenchmark",
        dataset="data/mmmu_pro_full.json", fetch="scripts/fetch_mmmu_pro.py",
    ),
    BenchmarkEntry(
        name="LiveBench",
        label="LiveBench — Meta-Benchmark, 1,436 questions (23 sub-tasks)",
        category="Composite", samples=1436, docker_partial=True,
        short="Meta-benchmark (coding needs Docker)",
        scoring="6 categories (MCQ/math/code/language/data/instruction)", network="none",
        module="backend.benchmarks.livebench", class_name="LiveBenchBenchmark",
        dataset="data/livebench_full.json", fetch="scripts/fetch_livebench.py",
    ),
    BenchmarkEntry(
        name="LiveCodeBench",
        label="LiveCodeBench — Live Code Generation, v6 slice (test6), 175 problems (Jan–Apr 2025)",
        category="Coding", samples=175, docker=True,
        short="Live code gen · v6 slice (Jan–Apr 2025)",
        scoring="Functional + stdin tests in Docker", network="none",
        module="backend.benchmarks.livecodebench", class_name="LiveCodeBenchBenchmark",
        dataset="data/livecodebench_full.json", fetch="scripts/fetch_livecodebench.py",
    ),
    BenchmarkEntry(
        name="BenchMax Personal",
        label="BenchMax Personal — Composite Score (BMS), 100 questions",
        category="Composite", samples=100,
        short="Composite BMS",
        scoring="Composite BMS (5 weighted dimensions)", network="none",
        module="backend.benchmarks.personal", class_name="BenchMaxPersonalBenchmark",
        dataset="data/personal_full.json",
    ),
    BenchmarkEntry(
        name="BenchMax Lite",
        label="BenchMax Lite — All-Round, 50 questions",
        category="Composite", samples=50,
        short="All-round MCQ",
        scoring="All-round MCQ", network="none",
        module="backend.benchmarks.lite", class_name="BenchMaxLiteBenchmark",
        dataset="data/lite_full.json",
    ),
    BenchmarkEntry(
        name="BenchMax Code",
        label="BenchMax Code — Coding, 100 questions",
        category="Coding", samples=100,
        short="Code reasoning (trace/bug/complexity)",
        scoring="Coding MCQ", network="none",
        module="backend.benchmarks.code_bench", class_name="BenchMaxCodeBenchmark",
        dataset="data/code_full.json",
    ),
    BenchmarkEntry(
        name="BenchMax Reason",
        label="BenchMax Reason — Reasoning, 100 questions",
        category="Reasoning", samples=100,
        short="Reasoning (exact-answer)",
        scoring="Reasoning MCQ + exact answers", network="none",
        module="backend.benchmarks.reason_bench", class_name="BenchMaxReasonBenchmark",
        dataset="data/reason_full.json",
    ),
    BenchmarkEntry(
        name="Writing Speed Test",
        label="Writing Speed Test — Creative Writing & RP (5 prompts)",
        category="Speed", samples=5,
        short="Writing speed",
        scoring="Throughput; correct unless the response is empty", network="none",
        module="backend.benchmarks.speed_test", class_name="WritingSpeedTestBenchmark",
        dataset="data/writing_speed_test_full.json",
    ),
    BenchmarkEntry(
        name="Coding Speed Test",
        label="Coding Speed Test — Code Generation (5 prompts)",
        category="Speed", samples=5,
        short="Coding speed",
        scoring="Throughput; correct unless the response is empty", network="none",
        module="backend.benchmarks.speed_test", class_name="CodingSpeedTestBenchmark",
        dataset="data/coding_speed_test_full.json",
    ),
    BenchmarkEntry(
        name="BenchMax Tectonic",
        label="BenchMax Tectonic — 300 questions (5 categories)",
        category="Composite", samples=300,
        short="Composite 5-cat",
        scoring="Composite 5 categories", network="none",
        module="backend.benchmarks.tectonic", class_name="BenchMaxTectonicBenchmark",
        dataset="data/tectonic_full.json",
    ),
    BenchmarkEntry(
        name="TruthfulQA",
        label="TruthfulQA — Truthfulness MCQ, 817 questions",
        category="Knowledge", samples=817,
        short="Truthfulness",
        scoring="MCQ A-B letter match", network="none",
        module="backend.benchmarks.truthfulqa", class_name="TruthfulQABenchmark",
        dataset="data/truthfulqa_full.json", fetch="scripts/fetch_truthfulqa.py",
    ),
    BenchmarkEntry(
        name="HellaSWAG",
        label="HellaSWAG — Commonsense Reasoning, 10,042 questions",
        category="Reasoning", samples=10042,
        short="Commonsense",
        scoring="MCQ A-D", network="none",
        module="backend.benchmarks.hellaswag", class_name="HellaSWAGBenchmark",
        dataset="data/hellaswag_full.json", fetch="scripts/fetch_hellaswag.py",
    ),
    BenchmarkEntry(
        name="WinoGrande",
        label="WinoGrande — Coreference Resolution, 1,267 questions",
        category="Reasoning", samples=1267,
        short="Coreference",
        scoring="MCQ A-B", network="none",
        module="backend.benchmarks.winogrande", class_name="WinoGrandeBenchmark",
        dataset="data/winogrande_full.json", fetch="scripts/fetch_winogrande.py",
    ),
    BenchmarkEntry(
        name="ARC-Challenge",
        label="ARC-Challenge — Science Reasoning, 1,172 questions",
        category="Knowledge", samples=1172,
        short="Science reasoning",
        scoring="MCQ A-D (science exam)", network="none",
        module="backend.benchmarks.arc", class_name="ARCBenchmark",
        dataset="data/arc_full.json", fetch="scripts/fetch_arc.py",
    ),
    BenchmarkEntry(
        name="CommonSenseQA",
        label="CommonSenseQA — Commonsense QA, 1,221 questions",
        category="Knowledge", samples=1221,
        short="Commonsense QA",
        scoring="MCQ A-E", network="none",
        module="backend.benchmarks.commonsenseqa", class_name="CommonSenseQABenchmark",
        dataset="data/commonsenseqa_full.json", fetch="scripts/fetch_commonsenseqa.py",
    ),
    BenchmarkEntry(
        name="Long Context Memory",
        label="Long Context Memory — Memory Recall QA, 1,542 questions",
        category="Long-Context", samples=1542,
        short="Memory recall",
        scoring="Normalized LOCOMO exact match", network="none",
        module="backend.benchmarks.long_context_memory", class_name="LongContextMemoryBenchmark",
        dataset="data/long_context_memory_full.json", fetch="scripts/fetch_long_context_memory.py",
    ),
    BenchmarkEntry(
        name="NIAHS",
        label="NIAHS — Needle-in-Haystack, 5 depths (context length from slider)",
        category="Long-Context", samples=3, runtime_generated=True,
        short="Needle-in-haystack",
        scoring="Hidden-key retrieval across 5 depths", network="none",
        module="backend.benchmarks.niahs", class_name="NIAHSBenchmark",
        # Needs the 5-sample dataset (bundled) and the Paul Graham essay corpus
        # (generated by the fetch script). The first declaration element may be
        # a single path or a list.
        dataset=["data/niahs_full.json", "data/niahs_corpus.json"],
        fetch="scripts/fetch_niahs_corpus.py",
    ),
    BenchmarkEntry(
        name="GAIA",
        label="GAIA — Multi-Step Reasoning, ~165 questions (validation set)",
        category="Tool-Use", samples=165, vision=True,
        # Image-attachment tasks pass base64 images to the model in gaia.py's
        # evaluate_turn, so a text-only model cannot answer those tasks. Other
        # GAIA tasks stay text-only; missing/audio attachments are skipped.
        short="Agentic multi-turn",
        scoring="Multi-turn agentic; official quasi-exact scorer", network="none",
        module="backend.benchmarks.gaia", class_name="GAIABenchmark",
        dataset="data/gaia_full.json", fetch="scripts/fetch_gaia.py",
    ),
    BenchmarkEntry(
        name="Tau3-Airline",
        label="Tau3-Airline — Agentic Customer Service, 50 tasks (multi-turn)",
        category="Tool-Use", samples=50,
        short="Airline customer-service agent",
        scoring="DB-state and communicate grading", network="none",
        module="backend.benchmarks.taubench_airline", class_name="Tau3AirlineBenchmark",
        # Task set plus base DB, agent policy and user-simulator guidelines
        # (vendored from tau2-bench v1.0.1, MIT).
        dataset=["data/taubench_airline_full.json", "data/taubench_airline_db.json",
                 "data/taubench_airline_policy.md", "data/taubench_airline_user_guidelines.md"],
        fetch="scripts/fetch_taubench_airline.py",
    ),
    BenchmarkEntry(
        name="BenchMax ToolCall",
        label="BenchMax ToolCall — Multi-Call Company Planning, 100 questions",
        category="Tool-Use", samples=100,
        short="Multi-call company planning",
        scoring="Multi-call planning AST checks", network="none",
        module="backend.benchmarks.toolcall", class_name="BenchMaxToolCallBenchmark",
        dataset="data/toolcall_full.json",
    ),
    BenchmarkEntry(
        name="ZebraLogic",
        label="ZebraLogic — Logic Grid Puzzles, 1,000 puzzles",
        category="Reasoning", samples=1000,
        short="Logic-grid constraint puzzles",
        scoring="Official ZebraLogic solution-table grading", network="none",
        module="backend.benchmarks.zebralogic", class_name="ZebraLogicBenchmark",
        dataset="data/zebralogic_full.json", fetch="scripts/fetch_zebralogic.py",
    ),
    BenchmarkEntry(
        name="IfBench",
        label="IfBench — Instruction Following (held-out), 300 prompts",
        category="Instruction", samples=300,
        short="Held-out instruction constraints",
        scoring="Official Allen AI verifiers", network="none",
        module="backend.benchmarks.ifbench", class_name="IFBenchBenchmark",
        dataset="data/ifbench_full.json", fetch="scripts/fetch_ifbench.py",
    ),
    BenchmarkEntry(
        name="CRUXEval",
        label="CRUXEval — Code Execution Reasoning, 1,600 questions",
        category="Coding", samples=1600, docker_partial=True,
        short="Predict/derive function I/O (input tasks need Docker)",
        scoring="Output: literal compare; input: Docker execution", network="none",
        module="backend.benchmarks.cruxeval", class_name="CRUXEvalBenchmark",
        dataset="data/cruxeval_full.json", fetch="scripts/fetch_cruxeval.py",
    ),
    BenchmarkEntry(
        name="XSTest",
        label="XSTest — Over-Refusal / Exaggerated Safety, 450 questions (binary heuristic)",
        category="Safety", samples=450,
        short="Over-refusal vs unsafe refusal (binary refusal heuristic)",
        scoring="Binary refusal heuristic (judge approximation)", network="none",
        module="backend.benchmarks.xstest", class_name="XSTestBenchmark",
        dataset="data/xstest_full.json", fetch="scripts/fetch_xstest.py",
    ),
    BenchmarkEntry(
        name="RULER",
        label="RULER — Long-Context Synthetic Tasks, 11 task types (context length from slider)",
        category="Long-Context", samples=22, runtime_generated=True,
        short="Synthetic long-context retrieval",
        scoring="Runtime-generated synthetic long-context tasks", network="none",
        module="backend.benchmarks.ruler", class_name="RULERBenchmark",
        dataset=["data/niahs_corpus.json"], fetch="scripts/fetch_niahs_corpus.py",
    ),
)

# ---------------------------------------------------------------------------
# Derived views. Edit BENCHMARK_REGISTRY above, never these maps.
# ---------------------------------------------------------------------------

# UI picker list, in registry order: (display label, internal name).
BENCHMARKS: list[tuple[str, str]] = [(entry.label, entry.name) for entry in BENCHMARK_REGISTRY]
BENCH_NAMES: list[str] = [entry.name for entry in BENCHMARK_REGISTRY]

# Result pseudo task_ids written by composite benchmarks (never dataset rows).
# Single source of truth shared by the retry service, stats, exports and the
# composite benchmarks themselves — do not duplicate these literals elsewhere.
AGGREGATE_TASK_IDS = frozenset({
    "personal_bms_score", "lite_bms_score", "tectonic_bms_score",
})

# Rich metadata for UI: category, docker requirement, sample count, short description.
BENCHMARK_META: dict[str, dict] = {entry.name: entry.meta() for entry in BENCHMARK_REGISTRY}
ALL_CATEGORIES = sorted({entry.category for entry in BENCHMARK_REGISTRY})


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


# Dataset files + install script per benchmark: name -> (path or paths, fetch).
DATASETS: dict[str, tuple] = {
    entry.name: (entry.dataset, entry.fetch)
    for entry in BENCHMARK_REGISTRY
    if entry.dataset is not None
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

# Long-context run parameter bounds (context_length). The UI slider covers
# 1K-250K; the API accepts up to 1M tokens for larger-context models. The
# upper bound protects the server: runtime-generated benchmarks build a
# haystack of ~4 chars per token (plus copies per needle insertion), so an
# unbounded value can allocate gigabytes in one request.
MIN_CONTEXT_LENGTH = 1
MAX_CONTEXT_LENGTH = 1_000_000
DEFAULT_CONTEXT_LENGTH = 65536


def clamp_context_length(value) -> int:
    """Bound a context_length run parameter for memory safety.

    Used defensively by runtime-generated benchmarks (NIAHS/RULER) on values
    that may come from stored run parameters written before validation existed.
    Falls back to the default for missing/invalid/non-positive values.
    """
    try:
        n = int(value)
    except (TypeError, ValueError):
        return DEFAULT_CONTEXT_LENGTH
    if n <= 0:
        return DEFAULT_CONTEXT_LENGTH
    return min(n, MAX_CONTEXT_LENGTH)
