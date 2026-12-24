"""Benchmark readiness + Docker status, re-exporting the dataset/provider ops.

This module used to hold everything. It was split on 2026-12-16 into:

- ``backend.ops.providers``       — provider connect, URL validation, model listing
- ``backend.ops.dataset_install``  — dataset scan/install, HuggingFace token storage

What stays here is the composition point: benchmark readiness (dataset presence
+ Docker runtimes) and the Docker image build/status endpoints. Every name the
old module exposed is re-exported below, so ``from backend.ops.datasets import
X`` keeps working for ``backend/operations.py``, ``api.py``, ``gaia.py``,
``webhooks.py``, ``scripts/`` and the test suite.
"""

import asyncio
import logging
from typing import List

from backend.config import DATASETS
from backend.ops.state import _docker_daemon_running


logger = logging.getLogger(__name__)

# Docker-only benchmarks (benchmax-sandbox image + running daemon). These BLOCK a run
# without Docker because every sample needs the sandbox. Kept at module level so the
# invariant test can pin it against BENCHMARK_META["docker"] — a new Docker benchmark
# must be added here too, or readiness silently reports "ready" and the whole run skips.
_DOCKER_BENCHMARKS = {
    "Aider Polyglot", "Aider Polyglot (Native)", "HumanEval", "HumanEval+",
    "BigCodeBench", "BigCodeBench-Hard", "LiveCodeBench",
}
# Partial-Docker benchmarks: only one slice needs the sandbox (LiveBench coding,
# CRUXEval input generation). These WARN but never block.
_DOCKER_PARTIAL_BENCHMARKS = {"LiveBench", "CRUXEval"}


def _docker_runtime_issues(benchmark_name: str, blocking: bool) -> List[dict]:
    """Probe Docker daemon + benchmax-sandbox image, return readiness issues.

    Args:
        benchmark_name: Benchmark being checked.
        blocking: True → severity "blocking" (run cannot start); False →
            severity "warning" (run starts anyway, affected slice degraded).

    Returns:
        Empty list when Docker is fully usable (or Docker checks disabled).
    """
    from backend.config import SANDBOX_USE_DOCKER
    if not SANDBOX_USE_DOCKER:
        return []
    native = benchmark_name == "Aider Polyglot (Native)"
    if native:
        from backend.sandbox.aider_native_runner import image_available
        probe = image_available
    else:
        from backend.sandbox.docker_executor import _image_exists
        probe = _image_exists
    daemon_running = _docker_daemon_running()
    try:
        image_built = probe()
    except Exception:
        image_built = False
    if daemon_running and image_built:
        return []
    severity = "blocking" if blocking else "warning"
    if blocking:
        if not daemon_running:
            message = f"{benchmark_name} needs Docker running (start Docker Desktop first)."
        elif native:
            message = (f"{benchmark_name} needs the benchmax-aider-bench image "
                       "(run: python scripts/aider_native.py build).")
        else:
            message = f"{benchmark_name} needs Docker image (click Build Docker Image)."
    else:
        missing = "Docker running" if not daemon_running else "Docker image"
        message = (
            f"{benchmark_name} coding questions need {missing} "
            f"({'start Docker Desktop' if not daemon_running else 'click Build Docker Image'}) — "
            "they will be skipped without it, other categories run normally."
        )
    return [{
        "benchmark": benchmark_name,
        "kind": "runtime",
        "severity": severity,
        "message": message,
        "action": "download_runtime",
    }]


def check_benchmark_readiness(benchmark_name: str, quick_test: bool = False) -> List[dict]:
    """Return a list of readiness issues for a benchmark.

    An empty list means the benchmark is ready to start. Each issue has keys:
    benchmark, kind (``dataset`` | ``runtime``), severity (``blocking`` |
    ``warning``), message, action (``install_dataset`` | ``download_runtime``).
    ``blocking`` issues prevent the run; ``warning`` issues (partial-Docker
    benchmarks like LiveBench) still allow it, with degraded slices.
    """
    issues: List[dict] = []

    # Custom benchmarks carry their samples in records/custom_benchmarks —
    # no data/ datasets and no Docker runtimes apply.
    from backend.ops.custom import is_custom_benchmark
    if is_custom_benchmark(benchmark_name):
        return []

    # Datasets are only required for full runs; quick_test uses the bundled mini set.
    if not quick_test:
        # An install job staging this benchmark means its files are in flux:
        # report not-ready until the atomic replace lands (BM-AUD-020b).
        from backend.ops.state import active_install_benchmarks
        if benchmark_name in active_install_benchmarks():
            issues.append({
                "benchmark": benchmark_name,
                "kind": "dataset",
                "severity": "blocking",
                "message": f"The {benchmark_name} dataset install is in progress.",
                "action": "install_dataset",
            })
            return issues
        entry = DATASETS.get(benchmark_name)
        if entry:
            rel_path, _ = entry
            missing = []
            for f in _dataset_files(rel_path):
                if _resolve_dataset_file(f) is None:
                    missing.append(f)
            if missing:
                issues.append({
                    "benchmark": benchmark_name,
                    "kind": "dataset",
                    "severity": "blocking",
                    "message": f"The {benchmark_name} dataset is not installed (missing: {', '.join(missing)}).",
                    "action": "install_dataset",
                })

    if benchmark_name in _DOCKER_BENCHMARKS:
        issues.extend(_docker_runtime_issues(benchmark_name, blocking=True))
    elif benchmark_name in _DOCKER_PARTIAL_BENCHMARKS:
        issues.extend(_docker_runtime_issues(benchmark_name, blocking=False))

    return issues


async def build_docker_image() -> str:
    """Build the benchmax-sandbox Docker image with all runtimes.

    Returns:
        str: Status message with success/error details.
    """
    from backend.sandbox.docker_executor import build_image, _docker_available, _image_exists

    if not _docker_available():
        return "Docker is not available or not running. Install Docker Desktop and try again."

    if _image_exists():
        return "Docker image already built. Ready to run benchmarks."

    # Run build in thread to avoid blocking the event loop
    result = await asyncio.to_thread(build_image)
    if result["success"]:
        return "Docker image built successfully. All runtimes ready."
    else:
        return f"Docker build failed: {result.get('error', 'unknown error')}"


async def get_docker_status() -> dict:
    """Check Docker availability and image status.

    Returns:
        dict with keys: available (bool), image_exists (bool), message (str).
    """
    from backend.sandbox.docker_executor import _docker_available, _image_exists

    available = _docker_available()
    if not available:
        return {"available": False, "image_exists": False,
                "message": "Docker is not installed or not running."}

    exists = _image_exists()
    if exists:
        return {"available": True, "image_exists": True,
                "message": "Docker image ready."}
    else:
        return {"available": True, "image_exists": False,
                "message": "Docker found but image not built yet. Click 'Build Image' to create it."}


# ── Re-export surface ────────────────────────────────────────────────────────
# Everything the pre-split module exposed, kept importable from here. The
# noqa: F401 list mirrors backend/operations.py's imports.
from backend.ops.providers import (  # noqa: E402,F401
    _is_public_address,
    _resolve_validated_target,
    _PinnedTransportMixin,
    _PinnedHTTPTransport,
    _PinnedAsyncHTTPTransport,
    _pinned_client,
    _pinned_async_client,
    _safe_url_for_log,
    _pinned_loaded_models,
    _pinned_models_metadata,
    connect_lm_studio,
    PROVIDER_FILE,
    DEFAULT_API_URL,
    normalize_provider_url,
    _LOOPBACK_HOST_ALLOWLIST,
    _is_loopback_literal,
    validate_provider_url,
    get_default_provider,
    set_default_provider,
    resolve_api_url,
    check_provider_health,
    list_provider_models,
)

from backend.ops.dataset_install import (  # noqa: E402,F401
    _dataset_scan_cache,
    _dataset_scan_cache_time,
    _DATASET_SCAN_CACHE_TTL,
    HF_TOKEN_FILE,
    _dataset_files,
    _path_size,
    format_dataset_size,
    _scan_datasets,
    _DEFAULT_FETCH_TIMEOUT,
    _JSON_FULL_CHECK_MAX_BYTES,
    _fetch_timeout,
    _resolve_dataset_file,
    _check_json_structure,
    _validate_installed_dataset,
    _validate_staged,
    _atomic_replace,
    sweep_stale_staging,
    install_dataset,
    install_all_missing,
    start_install_job,
    start_install_all_job,
    get_install_status,
    cancel_install_job,
    _load_hf_token,
    mask_secret,
    _save_hf_token,
    scan_datasets,
    load_hf_token,
    save_hf_token,
)

# Secret-at-rest helpers were module-level imports of the old file; api.py and
# operations.py still reach them through this module.
from backend.ops.secrets import (  # noqa: E402,F401
    _protect_secret,
    _read_secret,
    _harden_secret_file,
    _migrate_legacy_secret,
)
