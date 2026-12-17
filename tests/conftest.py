"""Shared fixtures for BenchMax tests.

Test-DB isolation: backend tests must never touch records/benchmax.db.
A session-scoped tmp SQLite file backs a patched SessionLocal; a
function-scoped autouse fixture wipes runs/results before each test.

Coverage map (which modules each test file covers):
- test_api.py ............ backend/main.py, backend/api.py (contract), sanitize_for_json
- test_run_lifecycle.py .. backend/operations.py (readiness/instantiate/params/poll/progress),
                           backend/benchmarks/base.py (live progress)
- test_scoring.py ........ backend/benchmarks/scoring.py (all scorers)
- test_benchmarks.py ..... mmlu_pro, humaneval, aime, truthfulqa, gaia, uncensor (via mocks)
- test_benchmark_sweep_fixes.py .. scoring fail-closed, mcq routing, livebench/bfcl/ifeval/mmmu/lcm/niahs guards
- test_bcb_polyglot_fixes.py .... bigcodebench, aider helpers, operations registration
- test_lcb_fixes.py ...... safe_executor livecodebench paths
- test_safe_executor.py .. backend/sandbox/safe_executor.py (INTEGRATION: real child procs)
- test_speed_test.py ..... speed_test benchmarks
- test_taubench.py ....... taubench_airline (tools, communicate match, gold replay, loop)
- test_client.py ......... backend/lm_studio/client.py (repetition, parsing, loop-switch)
- test_database.py ....... backend/database.py (models, params JSON, migrations)
- test_telemetry.py ...... backend/telemetry/monitor.py (sanitize, cache, metrics shape)
- test_bfcl_checker.py ... backend/sandbox/bfcl_checker.py (AST single/parallel/multiple)
- test_benchmark_smoke.py  all 39 benchmark registrations (dataset + evaluate_sample shape)
- test_ops_extended.py ... backend/operations.py (pause/halt/resume/delete/export/diff),
                           backend/benchmarks/base.py + multi_turn_base.py loops
"""
import subprocess
from unittest.mock import AsyncMock, MagicMock

import pytest

_docker_probe_cache: dict = {}


@pytest.fixture(scope="session")
def docker_image_available() -> bool:
    """True when the benchmax-sandbox Docker image is built locally.

    Probed at most once per session with a plain ``docker image inspect``
    subprocess (never at import/collection time).
    """
    if "value" not in _docker_probe_cache:
        try:
            result = subprocess.run(
                ["docker", "image", "inspect", "benchmax-sandbox:latest"],
                capture_output=True, timeout=10,
            )
            _docker_probe_cache["value"] = result.returncode == 0
        except Exception:
            _docker_probe_cache["value"] = False
    return _docker_probe_cache["value"]


@pytest.fixture(autouse=True)
def _skip_without_docker(request):
    """Skip ``@pytest.mark.docker`` tests when the sandbox image is missing.

    Single source for the four per-file copies of this guard. The probe is
    resolved lazily, only for docker-marked tests, so ordinary test files
    never pay for it.
    """
    if request.node.get_closest_marker("docker") is None:
        return
    if not request.getfixturevalue("docker_image_available"):
        pytest.skip("benchmax-sandbox Docker image not built")


@pytest.fixture(scope="session", autouse=True)
def _isolated_test_db(tmp_path_factory):
    """Redirect backend.database.SessionLocal to a tmp SQLite file.

    backend.main calls init_db() from its app lifespan (startup), not at
    import time, so importing the app in tests never touches the production
    DB. Every test-time get_db() call looks up SessionLocal as a module
    global, so patching it here steers ALL backend code (api.py,
    operations.py, benchmarks) to the tmp DB without touching production
    code.
    """
    import backend.database as dbmod
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    tmpdir = tmp_path_factory.mktemp("benchmax_test_db")
    test_path = tmpdir / "test_benchmax.db"
    test_url = f"sqlite:///{test_path}"
    test_engine = create_engine(test_url, connect_args={"check_same_thread": False, "timeout": 15})
    dbmod.Base.metadata.create_all(bind=test_engine)
    test_session_factory = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    orig_session_local = dbmod.SessionLocal
    dbmod.SessionLocal = test_session_factory
    # The HumanEval+ backfill worker must never run against the shared test
    # DB (it would grade historical rows in the background mid-test).
    import os
    orig_backfill = os.environ.get("BENCHMAX_PAIR_BACKFILL")
    os.environ["BENCHMAX_PAIR_BACKFILL"] = "false"
    try:
        yield test_path
    finally:
        dbmod.SessionLocal = orig_session_local
        if orig_backfill is None:
            os.environ.pop("BENCHMAX_PAIR_BACKFILL", None)
        else:
            os.environ["BENCHMAX_PAIR_BACKFILL"] = orig_backfill


@pytest.fixture(autouse=True)
def _clean_test_db(_isolated_test_db):
    """Wipe runs/results/telemetry/queues before each test so tests never see
    each other's rows. The v4 queue and schedule tables hold run intent and
    would otherwise survive a run row deletion and collide on reused rowids.
    """
    import backend.database as dbmod

    def _wipe():
        sess = dbmod.SessionLocal()
        try:
            sess.query(dbmod.RunQueue).delete()
            sess.query(dbmod.ScheduledRun).delete()
            sess.query(dbmod.ModelQueue).delete()
            sess.query(dbmod.RunTelemetry).delete()
            sess.query(dbmod.Result).delete()
            sess.query(dbmod.Run).delete()
            sess.commit()
        finally:
            sess.close()

    _wipe()
    yield
    _wipe()  # cleanup after too (keeps tmp DB small; no-op if already empty)


def _reset_extended_globals():
    """Reset process globals beyond the original fixture scope.

    Covers the caches/registries the audit flagged as leaking between tests:
    live-start stamps, telemetry GPU/cache state, run-sampler threads,
    the custom-benchmark dir cache and the update-check TTL cache.
    """
    from backend.benchmarks import base as _base
    from backend.telemetry import monitor as _monitor
    from backend.telemetry import run_sampler as _sampler
    from backend.ops import custom as _custom
    from backend.ops import update as _update

    with _base._live_started_lock:
        _base._live_started.clear()
    with _monitor._telemetry_cache_lock:
        _monitor._telemetry_cache.clear()
    # Last-known-good CPU sample feeds psutil's 0.0-artifact reuse; a leaked
    # value would leak a real reading into the next test's mocked sample.
    with _monitor._cpu_sample_lock:
        _monitor._last_cpu_sample["value"] = 0.0
        _monitor._last_cpu_sample["at"] = 0.0
    _monitor._wmi_static_cache = None
    # Stop any live sampler threads before clearing the registry so their
    # exit paths don't resurrect entries.
    for _rid in _sampler.active_sampler_ids():
        _sampler.stop_run_sampler(_rid)
    with _sampler._lock:
        _sampler._samplers.clear()
    _custom._dir_cache["ts"] = 0.0
    _custom._dir_cache["items"] = []
    _update.clear_version_cache()
    from backend.sandbox import docker_executor as _docker_executor
    _docker_executor.invalidate_docker_probe_cache()


@pytest.fixture(autouse=True)
def _reset_process_globals():
    """Reset process-global benchmark/run state before each test.

    DB isolation (above) covers SQLite rows, but run progress, live-turn
    slots, halt events, thread registry, batch markers, model-queue state,
    EMA smoothing and telemetry history live in module globals and would
    otherwise leak between tests (order-dependent failures). Dataset cache
    is intentionally preserved (content-addressed, expensive to reload).
    Run-slot semaphore is drained back to full capacity. Also resets the
    extended caches/registries via _reset_extended_globals().
    """
    from backend.ops import state as _state
    from backend.benchmarks import base as _base
    from backend.benchmarks import multi_turn_base as _mtb

    with _state._telemetry_lock:
        del _state.telemetry_history[:]
    _state.clear_active_batch()
    with _state._halt_events_lock:
        _state._halt_events.clear()
    with _state._pause_events_lock:
        _state._pause_events.clear()
    with _state._active_threads_lock:
        _state._active_threads.clear()
    with _state._resume_queue_lock:
        del _state._resume_queue[:]
    with _state._model_queue_lock:
        _state._model_queue_state.update({
            "queue_id": None, "models": [], "current_model_index": 0,
            "total_models": 0, "benchmarks_per_model": {},
            "current_benchmark": "", "status": "idle",
            "message": "", "skip_model": False,
        })
    _state._ema_state["cpu"] = 0.0
    _state._ema_state["gpu"] = 0.0
    # Drain semaphore back to full capacity (a leaked acquire in a prior
    # test would otherwise silently shrink capacity for the rest of session).
    acquired = 0
    while _state._run_slots.acquire(blocking=False):
        acquired += 1
    for _ in range(acquired):
        _state._run_slots.release()
    with _base._live_progress_lock:
        _base._live_progress.clear()
    with _base._live_stats_lock:
        _base._live_stats.clear()
    _mtb._live_turn_states.clear()
    _reset_extended_globals()
    yield
    with _base._live_progress_lock:
        _base._live_progress.clear()
    with _base._live_stats_lock:
        _base._live_stats.clear()
    _mtb._live_turn_states.clear()
    _reset_extended_globals()


# ── Production-shaped generation mocks (Audit Protocol Rule 28) ─────────────
# The historical blind spot was mocks where raw_response == answer_content and
# thinking was empty — the exact shape that let the runs-67/68 think-block
# scoring bug ship. These factories produce the shape the real streaming client
# emits for a reasoning model: the think block lives inside raw_response, the
# answer is split out, and raw != answer. ``plain_gen_dict`` preserves the old
# shape for explicit, parametrized "plain output" variants.

GEN_SHAPES = ("think", "plain")


def production_gen_dict(answer, thinking=None, tps=50.0, ttft=0.3):
    """A reasoning-model generation: non-empty think block, raw != answer, thinking_tokens > 0."""
    thinking = thinking if thinking is not None else (
        f"Working through the problem carefully before concluding with {answer}."
    )
    raw = f"<think>\n{thinking}\n</think>\n\n{answer}"
    gen = {
        "model_name": "test-model",
        "raw_response": raw,
        "thinking_content": thinking,
        "answer_content": answer,
        "elapsed_time": 1.5,
        "ttft": ttft,
        "tps": tps,
        "prompt_tokens": 100,
        "response_tokens": 20,
        "thinking_tokens": 120,
        "answer_tokens": 20,
        "stream_timed_out": False,
    }
    assert gen["raw_response"] != gen["answer_content"]
    assert gen["thinking_content"] and gen["thinking_tokens"] > 0
    return gen


def plain_gen_dict(answer, tps=50.0, ttft=0.3):
    """The legacy raw == answer shape, kept for explicit plain-response variants."""
    return {
        "model_name": "test-model",
        "raw_response": answer,
        "thinking_content": "",
        "answer_content": answer,
        "elapsed_time": 1.5,
        "ttft": ttft,
        "tps": tps,
        "prompt_tokens": 100,
        "response_tokens": 20,
        "thinking_tokens": 0,
        "answer_tokens": 20,
        "stream_timed_out": False,
    }


def make_gen(answer, shape="think", thinking=None, tps=50.0, ttft=0.3):
    """Build a generation dict of the requested shape ('think' or 'plain')."""
    if shape == "think":
        return production_gen_dict(answer, thinking=thinking, tps=tps, ttft=ttft)
    if shape == "plain":
        return plain_gen_dict(answer, tps=tps, ttft=ttft)
    raise ValueError(f"unknown gen shape: {shape}")


@pytest.fixture(params=GEN_SHAPES)
def gen_shape(request):
    """Parametrize a test over both production (think) and legacy (plain) gen shapes."""
    return request.param


@pytest.fixture
def thinking_gen():
    """Factory fixture for a production-shaped generation (raw != answer, think block)."""
    return production_gen_dict


@pytest.fixture
def mock_client():
    """A mock LMStudioClient returning a production-shaped generation by default."""
    client = MagicMock()
    client.generate_completion = AsyncMock(return_value=production_gen_dict("The answer is B."))
    client._rep_disabled = False
    client._repetition_detected = False
    return client


@pytest.fixture
def sample_dataset():
    """A minimal dataset for testing."""
    return [
        {"task_id": "test/0", "prompt": "What is 2+2?", "answer": "4", "category": "math"},
        {"task_id": "test/1", "prompt": "What is 3+3?", "answer": "6", "category": "math"},
    ]


@pytest.fixture
def tmp_dir(tmp_path):
    """A temporary directory that is cleaned up after the test."""
    yield str(tmp_path)


@pytest.fixture
def uuid_run_ids():
    """Unique run IDs per test — avoids live-progress collisions."""
    import uuid
    return [int(uuid.uuid4().int % 10**9) for _ in range(4)]
