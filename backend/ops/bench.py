"""Benchmark instantiation + client/async helpers (leaf module, no intra-ops deps)."""

import logging
import asyncio

from backend.config import BENCHMARKS, BENCHMARK_META, DATASETS, is_runtime_generated
from backend.lm_studio.client import _clamp_stream_opts




logger = logging.getLogger(__name__)

# HumanEval and HumanEval+ ask the model the same 164 questions. Selecting
# either starts one generation pass and grades the same completions with both
# suites (see backend.benchmarks.humaneval_shared). Keep this map as the single
# source of truth for which names form a pair.
HUMANEVAL_PAIR = {"HumanEval": "HumanEval+", "HumanEval+": "HumanEval"}


def expand_paired_benchmarks(names: list[str]) -> list[str]:
    """Expand a user selection so a HumanEval pair appears exactly once.

    The first selected member stays first (it is the run the user asked for);
    its companion follows immediately so batch/queue chaining can reuse the
    generations from that first pass. Repeating either member does not create
    a third or fourth run.
    """
    expanded: list[str] = []
    seen_pairs: set[frozenset[str]] = set()
    seen_others: set[str] = set()
    for name in names:
        if name in HUMANEVAL_PAIR:
            pair = frozenset((name, HUMANEVAL_PAIR[name]))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            expanded.append(name)
            expanded.append(HUMANEVAL_PAIR[name])
        elif name not in seen_others:
            seen_others.add(name)
            expanded.append(name)
    return expanded


def paired_role_map(names: list[str]) -> dict[str, str]:
    """Map each HumanEval pair member in ``names`` to ``primary``/``secondary``."""
    roles: dict[str, str] = {}
    for name in names:
        pair = HUMANEVAL_PAIR.get(name)
        # First member seen wins, so the user's choice stays the primary run.
        if pair and name not in roles and pair not in roles:
            roles[name] = "primary"
            roles[pair] = "secondary"
    return roles


BENCHMARK_CLASSES = {
    "HumanEval": ("backend.benchmarks.humaneval", "HumanEvalBenchmark"),
    "HumanEval+": ("backend.benchmarks.humaneval_plus", "HumanEvalPlusBenchmark"),
    "MMLU-Pro": ("backend.benchmarks.mmlu_pro", "MMLUProBenchmark"),
    "IFEval": ("backend.benchmarks.ifeval", "IFEvalBenchmark"),
    "AIME": ("backend.benchmarks.aime", "AIMEBenchmark"),
    "BigCodeBench": ("backend.benchmarks.bigcodebench", "BigCodeBenchBenchmark"),
    "BigCodeBench-Hard": ("backend.benchmarks.bigcodebench", "BigCodeBenchBenchmark"),
    "BFCL": ("backend.benchmarks.bfcl", "BFCLBenchmark"),
    "UncensorBench": ("backend.benchmarks.uncensor", "UncensorBenchBenchmark"),
    "Aider Polyglot": ("backend.benchmarks.aider_polyglot", "AiderPolyglotBenchmark"),
    "Aider Polyglot (Native)": ("backend.benchmarks.aider_native", "AiderNativeBenchmark"),
    "MMMU-Pro": ("backend.benchmarks.mmmu_pro", "MMMUProBenchmark"),
    "LiveBench": ("backend.benchmarks.livebench", "LiveBenchBenchmark"),
    "LiveCodeBench": ("backend.benchmarks.livecodebench", "LiveCodeBenchBenchmark"),
    "BenchMax Personal": ("backend.benchmarks.personal", "BenchMaxPersonalBenchmark"),
    "BenchMax Lite": ("backend.benchmarks.lite", "BenchMaxLiteBenchmark"),
    "BenchMax Code": ("backend.benchmarks.code_bench", "BenchMaxCodeBenchmark"),
    "BenchMax Reason": ("backend.benchmarks.reason_bench", "BenchMaxReasonBenchmark"),
    "Writing Speed Test": ("backend.benchmarks.speed_test", "WritingSpeedTestBenchmark"),
    "Coding Speed Test": ("backend.benchmarks.speed_test", "CodingSpeedTestBenchmark"),
    "BenchMax Tectonic": ("backend.benchmarks.tectonic", "BenchMaxTectonicBenchmark"),
    "TruthfulQA": ("backend.benchmarks.truthfulqa", "TruthfulQABenchmark"),
    "HellaSWAG": ("backend.benchmarks.hellaswag", "HellaSWAGBenchmark"),
    "WinoGrande": ("backend.benchmarks.winogrande", "WinoGrandeBenchmark"),
    "ARC-Challenge": ("backend.benchmarks.arc", "ARCBenchmark"),
    "CommonSenseQA": ("backend.benchmarks.commonsenseqa", "CommonSenseQABenchmark"),
    "Long Context Memory": ("backend.benchmarks.long_context_memory", "LongContextMemoryBenchmark"),
    "NIAHS": ("backend.benchmarks.niahs", "NIAHSBenchmark"),
    "GAIA": ("backend.benchmarks.gaia", "GAIABenchmark"),
    "Tau3-Airline": ("backend.benchmarks.taubench_airline", "Tau3AirlineBenchmark"),
    "BenchMax ToolCall": ("backend.benchmarks.toolcall", "BenchMaxToolCallBenchmark"),
    "ZebraLogic": ("backend.benchmarks.zebralogic", "ZebraLogicBenchmark"),
    "IfBench": ("backend.benchmarks.ifbench", "IFBenchBenchmark"),
    "CRUXEval": ("backend.benchmarks.cruxeval", "CRUXEvalBenchmark"),
    "XSTest": ("backend.benchmarks.xstest", "XSTestBenchmark"),
    "RULER": ("backend.benchmarks.ruler", "RULERBenchmark"),
}


def validate_registries() -> None:
    """Fail fast when the four built-in benchmark registries drift apart.

    ``BENCHMARKS`` (UI list), ``BENCHMARK_META`` (UI metadata), ``DATASETS``
    (dataset paths/installers) and ``BENCHMARK_CLASSES`` (implementation
    lookup) are keyed independently by benchmark name. A name added to one
    but not the others silently yields a benchmark that cannot be configured
    or run. This check does dict/set lookups only — no file I/O and no model
    imports — so it is cheap enough to run once at import time.

    Custom benchmarks are deliberately out of scope: they live in
    ``records/custom_benchmarks`` and are resolved at call time, never in
    these four static registries. Runtime-generated suites (NIAHS/RULER)
    need no installed dataset, so they are exempt from the DATASETS check.
    Variants such as ``HumanEval+`` and ``BigCodeBench-Hard`` are full
    registry keys in their own right — never canonicalize them away.
    """
    names = [entry[1] for entry in BENCHMARKS]
    name_set = set(names)
    problems: list[str] = []

    if len(name_set) != len(names):
        duplicates = sorted({name for name in names if names.count(name) > 1})
        problems.append(f"duplicate BENCHMARKS names: {duplicates}")

    for label, registry in (("BENCHMARK_META", BENCHMARK_META),
                            ("BENCHMARK_CLASSES", BENCHMARK_CLASSES)):
        missing = sorted(name_set - set(registry))
        if missing:
            problems.append(f"missing {label}: {missing}")

    dataset_names = {name for name in name_set if not is_runtime_generated(name)}
    missing_datasets = sorted(dataset_names - set(DATASETS))
    if missing_datasets:
        problems.append(f"missing DATASETS: {missing_datasets}")
    # An empty/malformed declaration is just as invisible a breakage as a
    # missing key: the dataset installer/loader would have nothing to open.
    malformed = []
    for name in sorted(dataset_names & set(DATASETS)):
        declaration = DATASETS[name]
        paths = declaration[0] if isinstance(declaration, (tuple, list)) else declaration
        if isinstance(paths, (tuple, list)):
            valid = bool(paths) and all(isinstance(p, str) and p.strip() for p in paths)
        else:
            valid = isinstance(paths, str) and bool(paths.strip())
        if not valid:
            malformed.append(name)
    if malformed:
        problems.append(f"empty DATASETS paths: {malformed}")

    if problems:
        raise RuntimeError("Benchmark registry drift: " + "; ".join(problems))


# Import-time invariant: catches a registry edit that forgot its siblings at
# the earliest possible moment (before any run is started against a broken
# benchmark). Tests can monkeypatch a registry and call this again.
validate_registries()


def _build_run_params(api_url, max_tokens, sys_prompt, temp, quick_test, disable_rep_detection, context_length=None,
                      stream_timeout=None, stream_retries=None):
    """Build the standard params dict stored in Run.parameters."""
    params = {"api_url": api_url, "max_completion_tokens": max_tokens, "system_prompt": sys_prompt}
    if temp is not None:
        params["temperature"] = temp
    params["quick_test"] = quick_test
    params["disable_repetition_detection"] = disable_rep_detection
    if context_length is not None:
        params["context_length"] = context_length
    timeout, retries = _clamp_stream_opts(stream_timeout, stream_retries)
    params["stream_timeout"] = timeout
    params["stream_retries"] = retries
    # Staged metadata: moved into Run.run_meta_json when the thread starts,
    # so it never pollutes the parameter contract exposed by resume/retry.
    from backend.ops.observability import environment_meta
    params["_run_meta"] = {
        **environment_meta(),
        "detection_off": bool(disable_rep_detection),
        "effective_config": {
            "api_url": api_url,
            "max_tokens": max_tokens,
            "temperature": temp,
            "system_prompt": sys_prompt,
            "quick_test": bool(quick_test),
            "context_length": context_length,
            "stream_timeout": timeout,
            "stream_retries": retries,
            "disable_repetition_detection": bool(disable_rep_detection),
        },
    }
    return params


def _make_client(api_url: str, api_key: str):
    from backend.lm_studio.client import LMStudioClient
    return LMStudioClient(base_url=api_url, api_key=api_key or None)


def _run_async(coro):
    """Run an async coroutine from sync code with a fresh event loop."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        try:
            # Finalize any generators a coroutine left suspended (e.g. early
            # breaks out of HTTP stream bodies) before the loop freezes —
            # otherwise Python schedules GC-time athrow tasks that can't
            # complete on a closed loop ("Task was destroyed but it is pending").
            loop.run_until_complete(loop.shutdown_asyncgens())
        except Exception:
            pass
        try:
            loop.close()
        except RuntimeError:
            pass


def benchmark_exists(name: str) -> bool:
    """True for built-in classes and resolvable user-authored custom benchmarks."""
    if name in BENCHMARK_CLASSES:
        return True
    try:
        from backend.ops.custom import slug_for_name
        return bool(slug_for_name(name))
    except Exception:
        return False


def _instantiate_benchmark(benchmark_name: str, db, client, quick_test=False, hard=False):
    import inspect as _inspect
    entry = BENCHMARK_CLASSES.get(benchmark_name)
    if not entry:
        # Custom-benchmark fallback: user-authored definitions map by display
        # name → slug (2s-cached directory scan). Built-ins always win.
        from backend.ops.custom import slug_for_name
        slug = slug_for_name(benchmark_name)
        if not slug:
            raise ValueError(f"Unknown benchmark: {benchmark_name}")
        from backend.benchmarks.custom import CustomBenchmark
        return CustomBenchmark(db, client, quick_test=quick_test, slug=slug)
    mod_path, cls_name = entry
    mod = __import__(mod_path, fromlist=[cls_name])
    cls = getattr(mod, cls_name)
    # hard=True comes from either the explicit flag or the "-Hard" preset name.
    # Only pass it when the benchmark class actually accepts it.
    wants_hard = bool(hard) or "hard" in benchmark_name.lower()
    kwargs = {}
    if wants_hard:
        try:
            params = _inspect.signature(cls.__init__).parameters
            if "hard" in params:
                kwargs["hard"] = True
        except (TypeError, ValueError):
            pass
    return cls(db, client, quick_test=quick_test, **kwargs)
