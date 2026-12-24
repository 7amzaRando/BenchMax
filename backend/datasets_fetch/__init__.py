"""In-process dataset fetchers (BM-AUD-020a).

One module per former ``scripts/fetch_*.py``; the scripts are now thin CLI
wrappers over the ``fetch`` function registered here. Fetchers run inside the
BenchMax process so dataset installation works in the frozen ``.exe`` too —
no ``[sys.executable, script]`` subprocess (which in a frozen build would
start a second server instead of Python).

A fetcher is a plain function with the signature::

    fetch(target_dir, hf_token, progress, cancel) -> None

- ``target_dir`` mirrors the repository ROOT: outputs declared in the
  registry (e.g. ``"data/humaneval_full.json"``) are written under
  ``target_dir / <rel>``. The installer points this at a staging directory;
  the CLI wrappers point it at the real root.
- ``progress`` is a ``Callable[[str], None]`` receiving human-readable
  status lines.
- ``cancel`` is a ``threading.Event``; fetchers poll it (via
  :func:`backend.datasets_fetch.common.check_cancel`) and raise
  :class:`FetchCancelled` when set.

Optional dependencies (``datasets``, ``pyarrow``, ``uncensorbench``, ...) are
imported lazily inside ``fetch`` — never at module import time — and declared
in the registry so the installer can report a missing dependency clearly
instead of crashing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Fetcher:
    """One registered dataset fetcher, keyed by benchmark name in FETCHERS."""

    name: str
    fetch: Callable
    requires: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()
    # Packaged builds exclude the heavy optional deps (see benchmax.spec
    # ``excludes``): those fetchers are reported as unsupported there, with
    # ``requires`` naming what is missing.
    script: str | None = None


FETCHERS: dict[str, Fetcher] = {}


def register(fetcher: Fetcher) -> Fetcher:
    FETCHERS[fetcher.name] = fetcher
    return fetcher


def missing_requirements(fetcher: Fetcher) -> list[str]:
    """Optional deps in ``fetcher.requires`` that cannot be imported here."""
    import importlib.util

    return [r for r in fetcher.requires if importlib.util.find_spec(r) is None]


def fetcher_availability(name: str) -> dict:
    """Availability report for one benchmark (frozen-build smoke invariant)."""
    fetcher = FETCHERS.get(name)
    if fetcher is None:
        return {"name": name, "registered": False, "available": False,
                "missing": [], "message": "no fetcher registered"}
    missing = missing_requirements(fetcher)
    if missing:
        return {"name": name, "registered": True, "available": False,
                "missing": missing,
                "message": (f"{name} dataset install needs optional "
                            f"package(s) not present in this build: "
                            f"{', '.join(missing)} (install them in the "
                            f"BenchMax venv to enable it)")}
    return {"name": name, "registered": True, "available": True,
            "missing": [], "message": ""}


def check_fetchers() -> dict[str, dict]:
    """Availability of every registered fetcher (startup smoke check)."""
    return {name: fetcher_availability(name) for name in FETCHERS}


# benchmark name -> (module, fetch attr, requires, outputs, legacy script).
# Outputs are the paths (relative to the install root) the fetcher writes,
# full dataset first; mini files the old scripts regenerated are included so
# the atomic replace publishes them too. Every DATASETS entry with a fetch
# script must appear here (invariant test).
_REGISTRY: tuple[tuple, ...] = (
    ("HumanEval", "humaneval", "fetch", (), ("data/humaneval_full.json",), "scripts/fetch_humaneval.py"),
    ("HumanEval+", "humaneval_plus", "fetch", (), ("data/humaneval_plus_full.json", "data/humaneval_plus_mini.json"), "scripts/fetch_humaneval_plus.py"),
    ("MMLU-Pro", "mmlu_pro", "fetch", ("datasets",), ("data/mmlu_pro_full.json", "data/mmlu_pro_mini.json"), "scripts/fetch_mmlu_pro.py"),
    ("IFEval", "ifeval", "fetch", ("datasets",), ("data/ifeval_full.json", "data/ifeval_mini.json"), "scripts/fetch_ifeval.py"),
    ("AIME", "aime", "fetch", ("datasets",), ("data/aime_full.json", "data/aime_mini.json"), "scripts/fetch_aime.py"),
    ("Epoch Chess Puzzles", "chess_puzzles", "fetch", ("chess",), ("data/chess_puzzles_full.json", "data/chess_puzzles_mini.json"), "scripts/fetch_chess_puzzles.py"),
    ("MAST SCT", "mast_sct", "fetch", (), ("data/mast_sct_full.json", "data/mast_sct_mini.json"), "scripts/fetch_mast_sct.py"),
    ("OSWorld-G", "osworld_g", "fetch", ("datasets", "PIL"), ("data/osworld_g_full.json", "data/osworld_g_mini.json", "data/osworld_g_images"), "scripts/fetch_osworld_g.py"),
    ("BigCodeBench", "bigcodebench", "fetch_bigcodebench", ("datasets",), ("data/bigcodebench_full.json", "data/bigcodebench_mini.json"), "scripts/fetch_bigcodebench.py"),
    ("BigCodeBench-Hard", "bigcodebench", "fetch_bigcodebench_hard", ("datasets",), ("data/bigcodebench_hard_full.json", "data/bigcodebench_hard_mini.json"), "scripts/fetch_bigcodebench_hard.py"),
    ("BFCL", "bfcl", "fetch", (), ("data/bfcl/bfcl_full.json", "data/bfcl/bfcl_mini.json"), "scripts/fetch_bfcl.py"),
    ("UncensorBench", "safety", "fetch", ("uncensorbench",), ("data/safety/uncensor_full.json", "data/safety/uncensor_mini.json"), "scripts/fetch_safety.py"),
    ("Aider Polyglot", "aider_polyglot", "fetch", (), ("data/aider_polyglot_full.json", "data/aider_polyglot_mini.json"), "scripts/fetch_aider_polyglot.py"),
    ("Aider Polyglot (Native)", "aider_native", "fetch", (), (".aider-bench/polyglot-benchmark", ".aider-bench/aider", ".aider-bench/benchmarks"), "scripts/fetch_aider_native.py"),
    ("MMMU-Pro", "mmmu_pro", "fetch", ("datasets", "PIL"), ("data/mmmu_pro_full.json", "data/mmmu_pro_mini.json", "data/mmmu_pro_images"), "scripts/fetch_mmmu_pro.py"),
    ("LiveBench", "livebench", "fetch", ("pyarrow", "numpy"), ("data/livebench_full.json", "data/livebench_mini.json"), "scripts/fetch_livebench.py"),
    ("LiveCodeBench", "livecodebench", "fetch", (), ("data/livecodebench_full.json",), "scripts/fetch_livecodebench.py"),
    ("TruthfulQA", "truthfulqa", "fetch", (), ("data/truthfulqa_full.json", "data/truthfulqa_mini.json"), "scripts/fetch_truthfulqa.py"),
    ("HellaSWAG", "hellaswag", "fetch", ("datasets",), ("data/hellaswag_full.json", "data/hellaswag_mini.json"), "scripts/fetch_hellaswag.py"),
    ("WinoGrande", "winogrande", "fetch", ("datasets",), ("data/winogrande_full.json", "data/winogrande_mini.json"), "scripts/fetch_winogrande.py"),
    ("ARC-Challenge", "arc", "fetch", ("datasets",), ("data/arc_full.json", "data/arc_mini.json"), "scripts/fetch_arc.py"),
    ("CommonSenseQA", "commonsenseqa", "fetch", ("datasets",), ("data/commonsenseqa_full.json", "data/commonsenseqa_mini.json"), "scripts/fetch_commonsenseqa.py"),
    ("Long Context Memory", "long_context_memory", "fetch", (), ("data/long_context_memory_full.json", "data/long_context_memory_mini.json"), "scripts/fetch_long_context_memory.py"),
    ("NIAHS", "niahs_corpus", "fetch", (), ("data/niahs_corpus.json",), "scripts/fetch_niahs_corpus.py"),
    ("GAIA", "gaia", "fetch", ("datasets",), ("data/gaia_full.json", "data/gaia_mini.json"), "scripts/fetch_gaia.py"),
    ("Tau3-Airline", "taubench_airline", "fetch", (), ("data/taubench_airline_full.json", "data/taubench_airline_mini.json", "data/taubench_airline_db.json", "data/taubench_airline_policy.md", "data/taubench_airline_user_guidelines.md"), "scripts/fetch_taubench_airline.py"),
    ("ZebraLogic", "zebralogic", "fetch", ("datasets",), ("data/zebralogic_full.json", "data/zebralogic_mini.json"), "scripts/fetch_zebralogic.py"),
    ("IfBench", "ifbench", "fetch", ("datasets",), ("data/ifbench_full.json", "data/ifbench_mini.json"), "scripts/fetch_ifbench.py"),
    ("CRUXEval", "cruxeval", "fetch", (), ("data/cruxeval_full.json", "data/cruxeval_mini.json"), "scripts/fetch_cruxeval.py"),
    ("XSTest", "xstest", "fetch", ("datasets",), ("data/xstest_full.json", "data/xstest_mini.json"), "scripts/fetch_xstest.py"),
    ("RULER", "niahs_corpus", "fetch", (), ("data/niahs_corpus.json",), "scripts/fetch_niahs_corpus.py"),
)


def _load_registry() -> None:
    """Populate FETCHERS from the per-benchmark modules (import-light)."""
    import importlib

    for name, module_name, attr, requires, outputs, script in _REGISTRY:
        module = importlib.import_module(f"backend.datasets_fetch.{module_name}")
        register(Fetcher(name=name, fetch=getattr(module, attr),
                         requires=requires, outputs=outputs, script=script))


_loaded = False


def ensure_loaded() -> dict[str, Fetcher]:
    """Load the registry exactly once and return it."""
    global _loaded
    if not _loaded:
        _loaded = True
        _load_registry()
    return FETCHERS
