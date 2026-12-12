import asyncio
import functools
import inspect
import logging
import math
import os
import subprocess
import sys
from pathlib import Path
from fastapi import APIRouter, HTTPException, Query, Body, Request
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from pydantic import BaseModel
from typing import Optional

_EXPORT_MIME = {
    "CSV": "text/csv",
    "JSON": "application/json",
    "XLSX": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
from backend.telemetry.monitor import get_system_metrics  # noqa: E402
from backend.operations import (  # noqa: E402
    connect_lm_studio, trigger_run, start_batch, pause_run, resume_run, halt_run,
    list_queued_resumes, cancel_queued_resume, move_queued_resume,
    load_history, load_run_details, load_batch_summary,
    load_leaderboard, delete_leaderboard_entry, delete_runs,
    clear_all_history, load_cross_comparison, export_results, export_batch_results,
    export_all_history, generate_diff,
    export_leaderboard, export_comparison, export_run_markdown,
    export_all_history_markdown,
    _scan_datasets, install_dataset, install_all_missing,
    _load_hf_token, _save_hf_token,
    save_lb_api_key, load_lb_settings, sync_to_online_leaderboard,
    poll,
    start_model_queue, get_model_queue_state, halt_model_queue, skip_current_model,
    resume_model_queue,
    check_benchmark_readiness,
    build_docker_image, get_docker_status,
    build_trusted_card, export_selected_runs,
    get_run_status, get_run_meta, update_run_notes, get_depth_results,
    get_run_telemetry,
    build_poll_payload,
    retry_failed_samples, get_retry_summary,
    get_anti_loop,
    get_version_info,
    get_mcp_info,
    install_mcp_configs,
    get_default_provider, set_default_provider,
    resolve_api_url, check_provider_health, list_provider_models,
    register_webhook, list_webhooks, delete_webhook,
)
from backend.config import BENCHMARKS  # noqa: E402
from backend.ops.bench import expand_paired_benchmarks  # noqa: E402
from backend.ops.datasets import mask_secret  # noqa: E402
from backend.ops.webhooks import mask_webhook_url  # noqa: E402
from backend.ops.errors import normalize_run_control_result  # noqa: E402
logger = logging.getLogger(__name__)


def sanitize_for_json(obj):
    """Recursively replace non-JSON-compliant floats (NaN/Inf) with 0.0.

    Starlette's JSONResponse renders with allow_nan=False, so a single NaN
    anywhere in a response dict crashes the request with
    "ValueError: Out of range float values are not JSON compliant".
    Sources are transient and hard to trace (external telemetry counters,
    LM Studio metadata passthrough), so every JSON response is sanitized
    at the render boundary instead of auditing 40+ endpoints.
    """
    if isinstance(obj, dict):
        return {k: sanitize_for_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_for_json(v) for v in obj]
    if isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj)):
        return 0.0
    return obj


class SafeJSONResponse(JSONResponse):
    """JSONResponse that can never crash on NaN/Inf payloads."""

    def render(self, content) -> bytes:
        return super().render(sanitize_for_json(content))


router = APIRouter(default_response_class=SafeJSONResponse)

class ConnectRequest(BaseModel):
    api_url: str
    api_key: str = ""

class BaseRunParams(BaseModel):
    api_url: str = ""
    api_key: str = ""
    temperature: Optional[float] = None
    max_tokens: int = 2048
    system_prompt: str = ""
    quick_test: bool = False
    disable_repetition_detection: bool = False
    context_length: Optional[int] = None
    stream_timeout: Optional[float] = None
    stream_retries: Optional[int] = None


class RunRequest(BaseRunParams):
    model: str
    benchmark: str

class BatchRequest(BaseRunParams):
    model: str
    benchmarks: list[str]

class ModelQueueRequest(BaseRunParams):
    models: list[str]
    benchmarks: list[str]

class ModelQueueResumeRequest(BaseModel):
    api_key: str = ""

class ResumeRequest(BaseRunParams):
    api_url: str = ""
    api_key: str = ""
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None
    system_prompt: str = ""
    quick_test: Optional[bool] = None
    disable_repetition_detection: Optional[bool] = None
    context_length: Optional[int] = None
    stream_timeout: Optional[float] = None
    stream_retries: Optional[int] = None

class ConfirmClear(BaseModel):
    confirm_text: str

class RetryFailedRequest(BaseModel):
    # Provider keys are never persisted, so a cloud-backed parent loses its
    # key — pass one here (or let the child fall back to the stored/default URL).
    api_url: str = ""
    api_key: str = ""
    only_skipped: bool = False  # retry only Docker-unavailable skipped samples
    # Retry only these failure classes (valid values: backend.ops.failures.FAILURE_TYPES,
    # e.g. ["repetition"]). None/[] = every failed sample (back-compat).
    failure_types: list[str] | None = None
    # Optional one-shot generation budget for the retry pass (e.g. give
    # truncated no-answer samples more room). Restored after the pass.
    max_completion_tokens: int | None = None

class MoveResumeQueueRequest(BaseModel):
    direction: str  # "up" (sooner) or "down" (later)


class RescoreRequest(BaseModel):
    dry_run: bool = False
    max_samples: int | None = None
    include_skipped: bool = False


class MaintenanceRequest(BaseModel):
    # None = let each action use its own default (exports keep 50, backups 1).
    keep: int | None = None
    confirm: bool = False
    dry_run: bool = True
    keep_incomplete: bool = True


class ScheduleCreateRequest(BaseModel):
    name: str | None = None
    model: str
    benchmark: str
    cron: str
    tz: str = "UTC"
    enabled: bool = True
    params: dict = {}


class ScheduleUpdateRequest(BaseModel):
    name: str | None = None
    cron: str | None = None
    tz: str | None = None
    enabled: bool | None = None
    params: dict | None = None
    model: str | None = None
    benchmark: str | None = None


class WebhookEventsRequest(BaseModel):
    events: list[str]


class ApiKeyRequest(BaseModel):
    api_key: str

class HfTokenRequest(BaseModel):
    token: str = ""

class InstallRequest(BaseModel):
    hf_token: str = ""

def _df_to_dict(df):
    if df is None or df.empty:
        return []
    return df.to_dict(orient="records")


def _handle_api_error(msg: str):
    # Log the full traceback server-side; return a generic detail so raw
    # exception text (paths, API key fragments) never leaks to the client.
    logger.error(msg, exc_info=True)
    raise HTTPException(status_code=500, detail="Internal server error")


def _map_service_error(exc: Exception):
    """Map typed service-layer errors (backend/ops/errors.py) to HTTP codes.

    RunNotFoundError/NothingToExportError → 404, RunStateError → 409,
    NoValidIdsError → 400. Returns None when the exception is unmapped.
    """
    from backend.ops.errors import (
        NoValidIdsError,
        NothingToExportError,
        RunNotFoundError,
        RunStateError,
        ScheduleNotFoundError,
        ScheduleStateError,
    )

    if isinstance(exc, (RunNotFoundError, NothingToExportError, ScheduleNotFoundError)):
        raise HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, (RunStateError, ScheduleStateError)):
        raise HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, NoValidIdsError):
        raise HTTPException(status_code=400, detail=str(exc))
    return None


def _provider_url_or_400(explicit: str = "") -> str:
    """Resolve + SSRF-check a caller-supplied provider URL for an endpoint.

    ``resolve_api_url`` raises ValueError only from URL normalization/SSRF
    validation. Map just that class to 400 here; unrelated ValueErrors raised
    by service code still take the generic 500 path in ``handle_api_errors``.
    """
    try:
        return resolve_api_url(explicit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _page_params_or_400(offset: int, limit: int, max_limit: int = 0) -> tuple[int, int]:
    """Validate list/detail pagination and map bad input to HTTP 400.

    FastAPI's ``Query(ge=0)`` would answer 422; the API contract for these
    endpoints is 400. ``limit=0`` means unlimited, so only a positive limit
    is subject to the per-page cap.
    """
    if offset < 0 or limit < 0:
        raise HTTPException(status_code=400, detail="offset and limit must be non-negative")
    if max_limit and limit > max_limit:
        raise HTTPException(status_code=400, detail=f"limit must be <= {max_limit}")
    return offset, limit


def handle_api_errors(_func=None, *, operation=None):
    """Decorator replacing per-endpoint try/except _handle_api_error blocks.

    Wraps sync and async handlers: HTTPException passes through untouched,
    typed service errors map to 404/409/400 via _map_service_error(), and
    any other exception is logged (with traceback) and converted to a
    generic 500 via _handle_api_error(). The operation label defaults to
    "<func_name> failed" so call sites no longer hand-maintain strings.
    """
    def decorator(func):
        op = operation or f"{func.__name__} failed"
        if inspect.iscoroutinefunction(func):
            @functools.wraps(func)
            async def async_wrapper(*args, **kwargs):
                try:
                    return await func(*args, **kwargs)
                except HTTPException:
                    raise
                except Exception as e:
                    _map_service_error(e)
                    _handle_api_error(op)
            return async_wrapper

        @functools.wraps(func)
        def sync_wrapper(*args, **kwargs):
            try:
                return func(*args, **kwargs)
            except HTTPException:
                raise
            except Exception as e:
                _map_service_error(e)
                _handle_api_error(op)
        return sync_wrapper

    if _func is not None and callable(_func):
        return decorator(_func)
    return decorator


def _queue_control_error(status: str):
    """Map no-op model-queue commands to 409 instead of a cheerful HTTP 200."""
    if status.startswith("No active model queue") or status.startswith("Model queue is already halting"):
        raise HTTPException(status_code=409, detail=status)
    return {"status": status}


def _export_file_or_404(file_path, status: str, export_format: str, markdown: bool = False):
    """Shared export responder: file download on success, 404 otherwise.

    Previously each of the 8 export endpoints inlined its own
    ``if file_path: FileResponse … else: 200-JSON`` branch, so an empty
    export downloaded a bogus ``{"status": …, "file": null}`` JSON file.
    """
    if file_path:
        media = "text/markdown" if markdown else _EXPORT_MIME.get(export_format, "application/octet-stream")
        return FileResponse(file_path, filename=Path(file_path).name, media_type=media)
    raise HTTPException(status_code=404, detail=status or "Nothing to export")


@router.post("/connect")
@handle_api_errors
async def api_connect(req: ConnectRequest):
    """Connect to an LM Studio instance and list available models."""
    status_str, models_df, model_choices, metadata = await connect_lm_studio(
        _provider_url_or_400(req.api_url), req.api_key
    )
    models = _df_to_dict(models_df)
    choices = model_choices if isinstance(model_choices, list) else []
    selected = choices[0] if choices else None
    # metadata/models come straight from LM Studio's JSON — sanitize
    # external floats (NaN context lengths etc.) before returning.
    return sanitize_for_json({
        "status": status_str,
        "models": models,
        "choices": choices,
        "selected": selected,
        "metadata": metadata,
    })

class ProviderBody(BaseModel):
    url: str = ""
    api_key: str = ""  # probe-only: verifies the endpoint, never stored


@router.get("/provider")
@handle_api_errors
def api_get_provider():
    """Server-side default LLM provider (URL only — keys are memory-only)."""
    return get_default_provider()


@router.post("/provider")
@handle_api_errors
async def api_set_provider(body: ProviderBody):
    """Set the default provider endpoint. The URL is validated (needs an
    http(s) scheme), probed for reachability, and persisted; runs without
    an explicit api_url fall back to it. The api_key is probe-only."""
    try:
        return await set_default_provider(body.url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/provider/health")
@handle_api_errors
async def api_provider_health(api_url: str = ""):
    """Is the LLM backend serving? Times GET <url>/models (explicit URL or
    saved default) and counts loaded models. Never 500s."""
    return await check_provider_health(_provider_url_or_400(api_url))


@router.get("/models")
@handle_api_errors
async def api_list_models(api_url: str = ""):
    """Model IDs currently loaded at the provider (explicit URL or default)."""
    return await list_provider_models(_provider_url_or_400(api_url))


@router.get("/datasets")
@handle_api_errors
def api_scan_datasets():
    """Scan the data/ directory and report which datasets are installed."""
    df = _scan_datasets()
    return {"datasets": _df_to_dict(df)}

@router.post("/datasets/install/{bench_name}")
@handle_api_errors
async def api_install_dataset(bench_name: str, req: InstallRequest = Body(default=InstallRequest())):
    """Download and install the full dataset for a given benchmark."""
    status = await install_dataset(bench_name, req.hf_token)
    return {"status": status}

@router.post("/datasets/install-all")
@handle_api_errors
async def api_install_all(req: InstallRequest = Body(default=InstallRequest())):
    """Install all missing datasets at once."""
    result = await install_all_missing(req.hf_token)
    return {"status": result}

@router.get("/hf-token")
@handle_api_errors
def api_get_hf_token():
    """Return the stored HuggingFace API token (masked for UI display)."""
    masked = mask_secret(_load_hf_token())
    # Keep the historical shape: empty string when no token is stored.
    return {"token": masked["token"] if masked["set"] else ""}


@router.post("/hf-token")
@handle_api_errors
def api_set_hf_token(req: HfTokenRequest):
    """Save a HuggingFace API token for dataset downloads."""
    return {"status": _save_hf_token(req.token)}


@router.post("/run/start", status_code=201)
@handle_api_errors
def api_trigger_run(req: RunRequest):
    """Start a single benchmark run with the given model and parameters.

    Args:
        req: RunRequest with model, benchmark, and optional temperature/max_tokens/system_prompt.

    Returns:
        dict: {"run_id": int, "message": str} on success.

    Raises:
        HTTPException: 500 if the run cannot be started.
    """
    run_id, msg = trigger_run(
        req.model, req.benchmark, _provider_url_or_400(req.api_url), req.api_key,
        req.temperature, req.max_tokens, req.system_prompt, req.quick_test,
        req.disable_repetition_detection, req.context_length,
        req.stream_timeout, req.stream_retries,
    )
    if run_id is None and msg.startswith("Unknown benchmark"):
        raise HTTPException(status_code=400, detail=msg)
    if run_id is None:
        raise HTTPException(status_code=400, detail={"message": msg})
    return {"run_id": run_id, "message": msg}


@router.post("/batch/start", status_code=201)
@handle_api_errors
def api_start_batch(req: BatchRequest):
    """Start a batch of benchmarks (multiple benchmarks, single model)."""
    first_run_id, batch_id, msg, summary_df, batch_id_display = start_batch(
        req.model, req.benchmarks, _provider_url_or_400(req.api_url), req.api_key,
        req.temperature, req.max_tokens, req.system_prompt, req.quick_test,
        req.disable_repetition_detection, req.context_length,
        req.stream_timeout, req.stream_retries,
    )
    if first_run_id is None:
        # Empty selection or unknown benchmark(s) — nothing was created.
        raise HTTPException(status_code=400, detail={"message": msg})
    return {
        "run_id": first_run_id,
        "batch_id": batch_id,
        "message": msg,
        "summary": _df_to_dict(summary_df),
        "batch_id_display": batch_id_display,
    }


@router.post("/model-queue/start", status_code=201)
@handle_api_errors
def api_start_model_queue(req: ModelQueueRequest):
    """Start a model queue run (multiple models, multiple benchmarks, sequential)."""
    model_benchmarks = [(m, req.benchmarks) for m in req.models]
    queue_id, msg = start_model_queue(
        model_benchmarks, _provider_url_or_400(req.api_url), req.api_key,
        req.temperature, req.max_tokens, req.system_prompt, req.quick_test,
        req.disable_repetition_detection, req.context_length,
        req.stream_timeout, req.stream_retries,
    )
    if not queue_id:
        if "already running" in msg:
            raise HTTPException(status_code=409, detail={"message": msg})
        raise HTTPException(status_code=400, detail={"message": msg})
    return {"queue_id": queue_id, "message": msg}


class RunCheckRequest(BaseRunParams):
    benchmarks: list[str]

@router.post("/run/check")
@handle_api_errors
def api_check_run_readiness(req: RunCheckRequest):
    """Check whether the selected benchmark(s) are ready to run (datasets/runtime installed)."""
    issues = []
    seen_runtime: set = set()
    # A paired HumanEval/+ start needs both datasets and the Docker runtime;
    # report both up front instead of failing the companion mid-chain. The
    # Docker prerequisite is shared, so keep only one runtime issue per
    # severity instead of repeating it for each member of the pair.
    for bn in expand_paired_benchmarks(req.benchmarks):
        for issue in check_benchmark_readiness(bn, req.quick_test):
            if issue.get("kind") == "runtime":
                key = (issue.get("severity"), issue.get("action"))
                if key in seen_runtime:
                    continue
                seen_runtime.add(key)
            issues.append(issue)
    blocking = [i for i in issues if i.get("severity", "blocking") == "blocking"]
    warnings = [i for i in issues if i.get("severity") == "warning"]
    return {"ok": len(blocking) == 0, "issues": blocking, "warnings": warnings}


@router.get("/model-queue/active")
@handle_api_errors
def api_active_model_queue():
    """Get the current state of the model queue (if active)."""
    state = get_model_queue_state()
    return state


@router.post("/model-queue/halt")
@handle_api_errors
def api_halt_model_queue():
    """Halt the currently running model queue and unload the active model."""
    status = halt_model_queue()
    return _queue_control_error(status)


@router.post("/model-queue/skip")
@handle_api_errors
def api_skip_model_queue():
    """Skip the currently running model and advance to the next in the queue."""
    status = skip_current_model()
    return _queue_control_error(status)


@router.post("/model-queue/resume")
@handle_api_errors
def api_resume_model_queue(req: Optional[ModelQueueResumeRequest] = None):
    """Resume an interrupted model queue from its persisted checkpoint."""
    queue_id, msg = resume_model_queue((req.api_key if req else "") or "")
    if not queue_id:
        raise HTTPException(status_code=409, detail={"message": msg})
    return {"queue_id": queue_id, "message": msg}


@router.post("/run/{run_id}/pause")
@handle_api_errors
def api_pause_run(run_id: int):
    """Pause an active benchmark run. Can be resumed later."""
    return {"status": normalize_run_control_result(pause_run(run_id), run_id)}


@router.post("/run/{run_id}/resume")
@handle_api_errors
def api_resume_run(run_id: int, req: ResumeRequest):
    """Resume a paused/halted/failed (or shutdown-interrupted) benchmark run from its saved position. Uses the run's stored settings when present."""
    status = resume_run(run_id, _provider_url_or_400(req.api_url), req.api_key, req.temperature, req.max_tokens, req.system_prompt, req.quick_test, req.disable_repetition_detection, req.context_length, req.stream_timeout, req.stream_retries)
    return {"status": normalize_run_control_result(status, run_id)}


@router.post("/run/{run_id}/halt")
@handle_api_errors
def api_halt_run(run_id: int):
    """Halt (terminate) a benchmark run. Cannot be resumed."""
    return {"status": normalize_run_control_result(halt_run(run_id), run_id)}


@router.get("/resume-queue")
@handle_api_errors
def api_resume_queue():
    """List benchmark runs queued to resume, FIFO. Queued runs are PENDING and
    start automatically, one at a time, when the active run finishes."""
    return {"queue": list_queued_resumes()}


@router.post("/run/{run_id}/cancel-resume")
@handle_api_errors
def api_cancel_resume(run_id: int):
    """Cancel a queued run — remove it from the queue so it never auto-starts.
    The run goes back to a visible, resumable status (PAUSED/HALTED/FAILED —
    PAUSED if it was never started) so it shows up in history with a Resume
    button. 404 missing run, 409 not queued."""
    return {"status": cancel_queued_resume(run_id)}


@router.post("/resume-queue/{run_id}/move")
@handle_api_errors
def api_move_resume_queue(run_id: int, req: MoveResumeQueueRequest):
    """Move a queued run up or down in the FIFO queue. ``direction`` is
    ``"up"`` (starts sooner) or ``"down"`` (later). 409 not queued / already
    at the edge, 422 for a missing direction."""
    return {"status": move_queued_resume(run_id, req.direction)}


@router.post("/run/{run_id}/retry-failed", status_code=201)
@handle_api_errors
def api_retry_failed_samples(run_id: int, req: Optional[RetryFailedRequest] = None):
    """Re-score only the failed samples of ``run_id``, in place.

    The run itself is re-opened for just the failed task_ids and re-scored —
    no child run is created; history, leaderboard and stats all reflect the
    retry automatically (in-place retries carry cumulative ``retry_count`` in
    parameters; legacy child runs still merge via the retry chain).

    ``failure_types`` narrows the retry to one or more failure classes
    (``repetition``, ``skipped``, ``no_answer``, ``extraction``,
    ``execution``, ``wrong_answer``, ``other``); omitting it retries every
    failed sample. ``only_skipped`` is the legacy shorthand for
    ``failure_types=["skipped"]``. 404 missing run, 409 wrong state (active
    run / no failures / unknown failure type / runtime-generated benchmark).
    """
    req = req or RetryFailedRequest()
    if req.max_completion_tokens is not None and req.max_completion_tokens < 1:
        raise HTTPException(status_code=400, detail="max_completion_tokens must be >= 1")
    # A caller-supplied URL must pass the same SSRF gate as run/start before
    # an api_key is attached to it (lifecycle re-validates as defense in depth).
    return retry_failed_samples(
        run_id, api_url=_provider_url_or_400(req.api_url), api_key=req.api_key,
        only_skipped=req.only_skipped, failure_types=req.failure_types,
        max_completion_tokens=req.max_completion_tokens,
    )


# --- Re-score finished runs -------------------------------------------------
# Re-grading replays each stored raw_response through the benchmark's own
# scorer (no model calls). It is deliberately a separate verb from retry-failed:
# retry re-generates answers, rescore only re-applies today's grading rules.

@router.get("/run/{run_id}/rescore-preview")
@handle_api_errors
def api_rescore_preview(run_id: int):
    """Report whether a finished run can be re-graded with current scorers."""
    from backend.ops.rescore import list_rescoreable
    return list_rescoreable(run_id)


@router.post("/run/{run_id}/rescore")
@handle_api_errors
def api_rescore_run(run_id: int, req: Optional[RescoreRequest] = None):
    """Re-grade stored samples with current scorers, without calling the model.

    ``dry_run=True`` returns the before/after diff without writing anything.
    404 missing run, 409 active run or unsupported benchmark.
    """
    from backend.ops.rescore import rescore_run
    req = req or RescoreRequest()
    if req.max_samples is not None and req.max_samples < 1:
        raise HTTPException(status_code=400, detail="max_samples must be >= 1")
    return rescore_run(run_id, dry_run=req.dry_run, max_samples=req.max_samples,
                       include_skipped=req.include_skipped)


@router.get("/runs/{run_id}/samples/{task_id:path}")
@handle_api_errors
def api_sample_detail(run_id: int, task_id: str):
    """Full stored detail for one sample — powers the History sample inspector.

    Unlike the list view, this returns untruncated prompt/raw_response plus the
    parsed ``scoring_details`` and ``sample_meta_json`` blobs.
    """
    import json
    from backend.database import Result, get_db
    with get_db() as db:
        row = db.query(Result).filter(
            Result.run_id == run_id, Result.task_id == task_id).first()
        if row is None:
            raise HTTPException(status_code=404, detail=f"Sample {task_id!r} not found in run {run_id}.")
        try:
            scoring = json.loads(row.scoring_details or "{}")
        except (ValueError, TypeError):
            scoring = {"_invalid": True, "raw": str(row.scoring_details or "")}
        try:
            meta = row.get_meta()
        except (ValueError, TypeError):
            meta = {"_invalid": True, "raw": str(row.sample_meta_json or "")}
        return {
            "id": row.id,
            "run_id": row.run_id,
            "task_id": row.task_id,
            "correct": bool(row.correct),
            "prompt": row.prompt or "",
            "raw_response": row.raw_response or "",
            "extracted_code": row.extracted_code or "",
            "error_message": row.error_message or "",
            "error_category": row.error_category or "",
            "finish_reason": row.finish_reason or "",
            "elapsed_time": row.elapsed_time or 0.0,
            "tps": row.tps or 0.0,
            "ttft": row.ttft or 0.0,
            "thinking_tokens": row.thinking_tokens or 0,
            "response_tokens": row.response_tokens or 0,
            "prompt_tokens": row.prompt_tokens or 0,
            "scoring_details": scoring,
            "sample_meta": meta,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }


@router.get("/runs/{run_id}/samples/{sample_id}/meta")
@handle_api_errors
def api_sample_meta_by_id(run_id: int, sample_id: int):
    """Full stored detail for one sample by its Result id (sample inspector)."""
    import json
    from backend.database import Result, get_db
    with get_db() as db:
        row = db.query(Result).filter(
            Result.id == sample_id, Result.run_id == run_id).first()
        if row is None:
            raise HTTPException(
                status_code=404, detail=f"Sample {sample_id} not found in run {run_id}.")
        try:
            meta = row.get_meta()
        except (ValueError, TypeError):
            meta = {"_invalid": True, "raw": str(row.sample_meta_json or "")}
        try:
            scoring = json.loads(row.scoring_details or "{}")
        except (ValueError, TypeError):
            scoring = {"_invalid": True, "raw": str(row.scoring_details or "")}
        return {
            "run_id": run_id, "sample_id": row.id, "task_id": row.task_id,
            "sample_meta": meta, "scoring_details": scoring,
            "finish_reason": row.finish_reason or "",
            "error_category": row.error_category or "",
            "attempt_index": row.attempt_index or 0,
            "retried_task_ids": row.retried_task_ids or None,
            "correct": bool(row.correct),
            "error_message": row.error_message or "",
        }


@router.get("/run/{run_id}/status")
@handle_api_errors
def api_run_status(run_id: int):
    """Get live status and aggregated metrics for a benchmark run.

    Args:
        run_id: The run's primary key.

    Returns:
        dict: run_id, model_name, benchmark_name, status, current_index,
              total_samples, avg_tps, avg_ttft, accuracy, token stats, etc.
    """
    return get_run_status(run_id)


@router.get("/runs")
@handle_api_errors
def api_load_history(offset: int = Query(0), limit: int = Query(0)):
    """Load the run history (paginated; ``limit=0`` returns all, capped at 500 per page)."""
    offset, limit = _page_params_or_400(offset, limit, max_limit=500)
    df, total = load_history(offset=offset, limit=limit)
    return {"runs": _df_to_dict(df), "total": total, "offset": offset, "limit": limit}


@router.get("/runs/{run_id}")
@handle_api_errors
def api_load_run_details(
    run_id: int,
    offset: int = Query(0),
    limit: int = Query(0),
    sample_offset: Optional[int] = Query(None),
    sample_limit: Optional[int] = Query(None),
):
    """Load detailed results, token charts, and histograms for a single run.

    ``offset``/``limit`` paginate the per-sample table only (``limit=0``
    returns all samples — the previous default). The historical
    ``sample_offset``/``sample_limit`` spellings are kept as aliases so the
    existing History tab and CLI keep working; when both are given, the
    legacy names win. Summary, failure list and charts still cover every
    sample in the run.
    """
    if sample_offset is not None:
        offset = sample_offset
    if sample_limit is not None:
        limit = sample_limit
    offset, limit = _page_params_or_400(offset, limit, max_limit=2000)
    summary, samples_df, failed_choices, token_df, ttft_hist, tps_hist, cat_chart = load_run_details(
        str(run_id), offset=offset, limit=limit
    )
    meta = get_run_meta(run_id)
    retry = get_retry_summary(run_id)
    samples = _df_to_dict(samples_df)
    total_samples = samples_df.attrs.get("total_samples", len(samples))
    return {
        "summary": summary,
        "benchmark_name": meta["benchmark_name"],
        "context_length": meta["context_length"],
        "detection_off": bool(meta.get("detection_off", False)),
        "termination_reason": meta.get("termination_reason"),
        "started_at": meta.get("started_at"),
        "ended_at": meta.get("ended_at"),
        "error_class": meta.get("error_class"),
        "failed_at_index": meta.get("failed_at_index"),
        "run_meta": meta.get("run_meta", {}),
        "samples": samples,
        "samples_total": total_samples,
        "sample_offset": offset,
        "sample_limit": limit,
        "failed_tasks": failed_choices if isinstance(failed_choices, list) else [],
        "selected_failed": failed_choices[0] if (isinstance(failed_choices, list) and failed_choices) else None,
        "token_chart": _df_to_dict(token_df),
        "ttft_histogram": _df_to_dict(ttft_hist),
        "tps_histogram": _df_to_dict(tps_hist),
        "category_chart": _df_to_dict(cat_chart),
        # Effective-accuracy chain (retry_of/retry_count None/0 when un-retried)
        **retry,
        "anti_loop": get_anti_loop(run_id),
    }


@router.get("/runs/{run_id}/card")
@handle_api_errors
def api_trusted_card(run_id: int):
    """Build a copy-paste Trusted Card block for a single run."""
    return sanitize_for_json(build_trusted_card(run_id))


@router.get("/runs/{run_id}/telemetry")
@handle_api_errors
def api_run_telemetry(run_id: int, max_points: int = Query(600, ge=0, le=2000)):
    """Per-run hardware telemetry series + peak/derived summary.

    ``max_points=0`` returns the raw rows (hard cap 20,000); otherwise the
    series is bucket-averaged down to at most ``max_points`` points (50-2000).
    Summary peaks are computed from the raw rows. Derived metrics are
    documented in ``ops/stats.get_run_telemetry`` — ``tokens_per_gb_vram`` and
    ``avg_tps_per_gb_vram`` are derived, not official vendor numbers.
    """
    return sanitize_for_json(get_run_telemetry(run_id, max_points))



@router.get("/runs/{run_id}/diff/{task_id:path}")
@handle_api_errors
def api_generate_diff(run_id: int, task_id: str):
    """Generate a unified diff between the expected answer and model output for a specific task."""
    html = generate_diff(str(run_id), task_id)
    return {"html": html}


class NotesBody(BaseModel):
    notes: str = ""


@router.patch("/runs/{run_id}/notes")
@handle_api_errors
def api_update_notes(run_id: int, body: NotesBody = Body(...)):
    """Update the notes field for a run."""
    notes = update_run_notes(run_id, body.notes)
    return {"status": "ok", "notes": notes}


@router.get("/runs/{run_id}/depth-results")
@handle_api_errors
def api_depth_results(run_id: int):
    """Get per-sample correctness and depth for NIAHS depth analysis chart.

    Supports both legacy single-needle schema (one depth per Result) and the
    new multi-needle schema (5 depths per Result via per_depth_correct).
    """
    return {"results": get_depth_results(run_id)}


@router.get("/batch/{batch_id}")
@handle_api_errors
def api_batch_summary(batch_id: str):
    """Get the summary, accuracy chart, and latency chart for a batch."""
    summary_df, chart_df, latency_df = load_batch_summary(batch_id)
    return {
        "summary": _df_to_dict(summary_df),
        "chart": _df_to_dict(chart_df),
        "latency_chart": _df_to_dict(latency_df),
    }


@router.get("/export/runs/{run_id}")
@handle_api_errors
def api_export_results(run_id: int, export_format: str = Query("CSV", alias="format")):
    """Export a single run's results as CSV, JSON, or Excel file download."""
    file_path, status = export_results(str(run_id), export_format)
    return _export_file_or_404(file_path, status, export_format)


@router.get("/export/batch/{batch_id}")
@handle_api_errors
def api_export_batch(batch_id: str, export_format: str = Query("CSV", alias="format")):
    """Export results for an entire batch as CSV, JSON, or Excel file download."""
    file_path, status = export_batch_results(batch_id, export_format)
    return _export_file_or_404(file_path, status, export_format)


@router.get("/export/history")
@handle_api_errors
def api_export_history(export_format: str = Query("CSV", alias="format")):
    """Export all run history as a CSV, JSON, or Excel file download."""
    file_path, status = export_all_history(export_format)
    return _export_file_or_404(file_path, status, export_format)


@router.get("/export/selected")
@handle_api_errors
def api_export_selected(run_ids: str = Query(""), export_format: str = Query("CSV", alias="format")):
    """Export per-run summaries for selected run IDs as CSV, JSON, or Excel file download."""
    file_path, status = export_selected_runs(run_ids, export_format)
    return _export_file_or_404(file_path, status, export_format)


@router.get("/export/history/markdown")
@handle_api_errors
def api_export_history_markdown():
    """Export all run history as a Markdown summary table."""
    file_path, status = export_all_history_markdown()
    return _export_file_or_404(file_path, status, "", markdown=True)


@router.get("/export/leaderboard")
@handle_api_errors
def api_export_leaderboard(export_format: str = Query("CSV", alias="format")):
    """Export the leaderboard as CSV, JSON, or Excel file download."""
    file_path, status = export_leaderboard(export_format)
    return _export_file_or_404(file_path, status, export_format)


@router.get("/export/comparison")
@handle_api_errors
def api_export_comparison(run_ids: str = Query(""), export_format: str = Query("CSV", alias="format")):
    """Export cross-run comparison as CSV, JSON, or Excel file download."""
    file_path, status = export_comparison(run_ids, export_format)
    return _export_file_or_404(file_path, status, export_format)


@router.get("/export/runs/{run_id}/markdown")
@handle_api_errors
def api_export_run_markdown(run_id: int):
    """Export a single run as a Markdown report."""
    file_path, status = export_run_markdown(str(run_id))
    return _export_file_or_404(file_path, status, "", markdown=True)


@router.get("/comparison")
@handle_api_errors
def api_comparison(run_ids: str = Query("")):
    """Compare accuracy, latency, and tokens across multiple runs by comma-separated IDs."""
    acc_df, latency_df, token_df = load_cross_comparison(run_ids)
    return {
        "accuracy": _df_to_dict(acc_df),
        "latency": _df_to_dict(latency_df),
        "tokens": _df_to_dict(token_df),
    }


@router.get("/leaderboard")
@handle_api_errors
def api_leaderboard():
    """Get the local leaderboard with all completed runs."""
    df = load_leaderboard()
    return {"leaderboard": _df_to_dict(df)}


@router.delete("/runs")
@handle_api_errors
def api_delete_runs_canonical(run_ids: str = Query("")):
    """Delete multiple runs by comma-separated IDs (canonical resource path)."""
    if not run_ids.strip():
        raise HTTPException(status_code=400, detail="No valid run IDs provided.")
    lb_df, status = delete_runs(run_ids)
    if status == "No valid run IDs provided.":
        raise HTTPException(status_code=400, detail=status)
    return {"leaderboard": _df_to_dict(lb_df), "status": status}

@router.delete("/leaderboard")
@handle_api_errors
def api_delete_runs(run_ids: str = Query("")):
    """Delete multiple runs by comma-separated IDs.

    Deprecated alias of ``DELETE /api/runs`` — kept so the History tab,
    CLI, and existing scripts keep working.
    """
    if not run_ids.strip():
        raise HTTPException(status_code=400, detail="No valid run IDs provided.")
    lb_df, status = delete_runs(run_ids)
    if status == "No valid run IDs provided.":
        raise HTTPException(status_code=400, detail=status)
    return {"leaderboard": _df_to_dict(lb_df), "status": status}

@router.delete("/leaderboard/{run_id}")
@handle_api_errors
def api_delete_leaderboard(run_id: int):
    """Delete a single entry from the leaderboard by run ID.

    Deprecated alias of ``DELETE /api/runs?run_ids={id}`` — kept for back-compat.
    """
    lb_df, status = delete_leaderboard_entry(str(run_id))
    return {"leaderboard": _df_to_dict(lb_df), "status": status}


@router.post("/leaderboard/clear")
@handle_api_errors
def api_clear_leaderboard(req: ConfirmClear):
    """Clear the entire run history and leaderboard (requires confirmation text)."""
    history_df, lb_df, status = clear_all_history(req.confirm_text)
    return {
        "history": _df_to_dict(history_df),
        "leaderboard": _df_to_dict(lb_df),
        "status": status,
    }


@router.get("/leaderboard/settings")
@handle_api_errors
def api_lb_settings():
    """Get the stored online leaderboard sync API key (masked for UI display)."""
    masked = mask_secret(load_lb_settings())
    # Keep the historical shape: empty string when no key is stored.
    return {"api_key": masked["token"] if masked["set"] else ""}


@router.post("/leaderboard/settings")
@handle_api_errors
def api_save_lb_settings(req: ApiKeyRequest):
    """Save the online leaderboard sync API key."""
    return {"status": save_lb_api_key(req.api_key)}


@router.post("/leaderboard/sync")
@handle_api_errors
async def api_sync_leaderboard(req: ApiKeyRequest = Body(default=ApiKeyRequest(api_key=""))):
    """Sync the local leaderboard to the configured online endpoint."""
    status = await sync_to_online_leaderboard(1, api_key=req.api_key)
    return {"status": status}


@router.get("/telemetry")
@handle_api_errors
def api_telemetry():
    """Get the latest system telemetry snapshot (CPU, RAM, GPU, VRAM). Used by HardwareTab for live monitoring."""
    metrics = get_system_metrics()
    return metrics



@router.get("/poll")
@handle_api_errors
def api_poll(active_run_id: int = Query(default=0)):
    """Combined polling endpoint: returns telemetry, run progress, and batch progress in one call.

    Args:
        active_run_id: ID of the currently active run (0 or omitted for no active run).

    Returns:
        dict: telemetry (cpu/ram/gpu), run_progress (accuracy, tps, ttft, tokens),
              batch_progress (summary, ETA, per-benchmark chart data).
    """
    return build_poll_payload(poll(active_run_id or None))


@router.get("/poll/stream")
async def api_poll_stream(active_run_id: int = Query(default=0)):
    """SSE stream alternative to GET /poll — pushes same JSON every 3s via text/event-stream."""
    import orjson

    async def gen():
        yield "retry: 3000\n\n"
        while True:
            try:
                result = await asyncio.to_thread(poll, active_run_id or None)
                payload = build_poll_payload(result)
                # Match GET /api/poll: NaN/Inf from external telemetry must
                # become 0.0 before serialization (orjson emits null otherwise).
                data = orjson.dumps(sanitize_for_json(payload)).decode()
                yield f"data: {data}\n\n"
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("poll/stream iteration failed")
                yield 'event: error\ndata: {"error":"poll failed"}\n\n'
            await asyncio.sleep(3)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@router.get("/benchmarks")
@handle_api_errors
def api_benchmarks():
    """Return the list of all available benchmarks with display labels and internal names."""
    from backend.config import BENCHMARK_META
    benchmarks = []
    for label, name in BENCHMARKS:
        meta = BENCHMARK_META.get(name, {})
        benchmarks.append({
            "label": label,
            "name": name,
            "category": meta.get("category", "Other"),
            "docker": bool(meta.get("docker")),
            "docker_partial": bool(meta.get("docker_partial", False)),
            "runtime_generated": bool(meta.get("runtime_generated", False)),
            "vision": bool(meta.get("vision", False)),
            "samples": meta.get("samples", 0),
            "short": meta.get("short", ""),
        })
    # User-authored custom benchmarks appear right after the built-ins —
    # additive "custom": True flag; other keys match built-in entries so the
    # Run tab needs no type changes. Corrupt files are skipped by the scan.
    from backend.ops.custom import custom_benchmark_names
    for name, meta in custom_benchmark_names().items():
        benchmarks.append({
            "label": f"{name} — Custom, {meta['samples']} questions",
            "name": name,
            "category": meta.get("category") or "Custom",
            "docker": False,
            "docker_partial": False,
            "runtime_generated": False,
            "vision": bool(meta.get("vision", False)),
            "samples": meta["samples"],
            "short": meta.get("description") or "User-authored benchmark",
            "custom": True,
        })
    return {"benchmarks": benchmarks}


# --- Custom benchmarks (user-authored JSON definitions) ---------------------

class CustomBenchmarkBody(BaseModel):
    """Free-form document — validation lives in backend.ops.custom.validate_definition."""
    model_config = {"extra": "allow"}
    schema_version: int = 1
    name: str = ""
    slug: Optional[str] = None
    description: str = ""
    category: str = ""
    samples: list = []


def _custom_validation_http_error(e) -> HTTPException:
    """Shape a ValidationError into a 400 that lists every problem found."""
    return HTTPException(status_code=400, detail={"errors": e.errors})


@router.get("/custom-benchmarks")
@handle_api_errors
def api_list_custom_benchmarks():
    """List user-authored custom benchmarks (metadata only)."""
    from backend.ops.custom import list_custom_benchmarks
    return {"benchmarks": list_custom_benchmarks()}


@router.post("/custom-benchmarks", status_code=201)
@handle_api_errors
def api_create_custom_benchmark(body: CustomBenchmarkBody):
    """Create a custom benchmark definition. Invalid documents → 400 with an errors list."""
    from backend.ops.custom import save_custom_benchmark, ValidationError
    try:
        doc = save_custom_benchmark(body.model_dump(exclude_none=True, exclude_unset=True))
    except ValidationError as e:
        raise _custom_validation_http_error(e)
    return {"status": "created", "benchmark": doc}


@router.post("/custom-benchmarks/validate")
@handle_api_errors
def api_validate_custom_benchmark(body: CustomBenchmarkBody):
    """Validate a definition without writing anything."""
    from backend.ops.custom import validate_definition
    normalized, errors = validate_definition(body.model_dump(exclude_none=True, exclude_unset=True))
    return {"ok": not errors, "errors": errors, "samples": len(normalized.get("samples") or [])}


@router.get("/custom-benchmarks/{slug}")
@handle_api_errors
def api_get_custom_benchmark(slug: str):
    """Full JSON document for one custom benchmark."""
    from backend.ops.custom import get_custom_benchmark
    doc = get_custom_benchmark(slug)
    if doc is None:
        raise HTTPException(status_code=404, detail=f"Unknown custom benchmark '{slug}'.")
    return doc


@router.put("/custom-benchmarks/{slug}")
@handle_api_errors
def api_update_custom_benchmark(slug: str, body: CustomBenchmarkBody):
    """Update one custom benchmark. The URL slug wins over any slug in the body."""
    from backend.ops.custom import get_custom_benchmark, save_custom_benchmark, ValidationError
    if get_custom_benchmark(slug) is None:
        raise HTTPException(status_code=404, detail=f"Unknown custom benchmark '{slug}'.")
    doc_in = body.model_dump(exclude_none=True, exclude_unset=True)
    doc_in["slug"] = slug
    try:
        doc = save_custom_benchmark(doc_in)
    except ValidationError as e:
        raise _custom_validation_http_error(e)
    return {"status": "updated", "benchmark": doc}


@router.delete("/custom-benchmarks/{slug}")
@handle_api_errors
def api_delete_custom_benchmark(slug: str):
    """Delete a custom benchmark definition (run history is untouched)."""
    from backend.ops.custom import delete_custom_benchmark
    if not delete_custom_benchmark(slug):
        raise HTTPException(status_code=404, detail=f"Unknown custom benchmark '{slug}'.")
    return {"status": "deleted"}


@router.post("/docker/build")
@handle_api_errors
async def api_build_docker():
    """Build the benchmax-sandbox Docker image with all runtimes."""
    status = await build_docker_image()
    return {"status": status}



@router.get("/docker/status")
@handle_api_errors
async def api_docker_status():
    """Check Docker availability and image status."""
    return await get_docker_status()


@router.get("/version")
def api_version(refresh: bool = Query(default=False)):
    """App version + GitHub-release update status. Never 500s: offline or
    rate-limited checks return latest=None so the UI fails silent."""
    return get_version_info(refresh=refresh)


@router.get("/mcp/info")
def api_mcp_info():
    """MCP access info (endpoint, tools, stdio command) for the Settings
    tab. Never 500s: a missing mcp package yields mounted=False."""
    return get_mcp_info()


@router.get("/storage/locations")
def api_storage_locations():
    """Resolved dataset/benchmark storage locations for the Settings tab.

    Paths come from backend.paths (frozen-aware), so a source checkout and the
    standalone .exe each report the folders that are actually used at runtime.
    """
    from backend.paths import storage_locations
    return storage_locations()


class StorageOpenBody(BaseModel):
    key: str


@router.post("/storage/open")
def api_storage_open(request: Request, body: StorageOpenBody):
    """Open one of the reported storage folders in the OS file manager.

    The client sends a location *key*, never a path, so this cannot be used to
    open arbitrary folders. Loopback only: a LAN visitor must not pop windows
    open on the server machine (same rule as POST /api/mcp/install).
    """
    from backend import auth as lan_auth
    from backend.paths import openable_dir
    if not lan_auth.is_loopback_request(request):
        raise HTTPException(status_code=403, detail="Open folders from the server machine itself.")
    target = openable_dir(body.key)
    if target is None:
        raise HTTPException(status_code=400, detail="That storage folder is not available on this machine.")
    try:
        if sys.platform == "win32":
            os.startfile(str(target))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target)])
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Could not open folder: {e}")
    return {"status": "ok", "path": str(target)}


class McpInstallBody(BaseModel):
    clients: list[str] = ["all"]
    url: str = ""
    remote: bool = False
    uninstall: bool = False


@router.post("/mcp/install")
async def api_mcp_install(request: Request, body: McpInstallBody):
    """Write/remove the benchmax entry in MCP client configs on the server
    machine. Localhost only — a LAN visitor must not rewrite the owner's
    app configs (same rule as POST /api/auth/setup)."""
    from backend import auth as lan_auth
    if not lan_auth.is_loopback_request(request):
        raise HTTPException(status_code=403, detail="Install MCP from the server machine itself.")
    try:
        wrote = install_mcp_configs(body.url, clients=body.clients,
                                    remote=body.remote, uninstall=body.uninstall)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    action = "removed from" if body.uninstall else "written to"
    return {"status": "ok", "action": action, "configs": wrote}


class WebhookBody(BaseModel):
    url: str = ""
    events: list[str] | None = None


@router.post("/webhooks", status_code=201)
@handle_api_errors
def api_register_webhook(body: WebhookBody):
    """Register a webhook. Default events = completion (legacy behavior)."""
    try:
        return register_webhook(body.url, events=body.events)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/webhooks/events")
@handle_api_errors
def api_webhook_events():
    """Catalog of subscribable webhook events for the settings UI."""
    from backend.ops.webhooks import WEBHOOK_EVENTS
    return {"events": [
        {"id": e, "label": e.replace("run.", "").replace(".", " ").title()}
        for e in sorted(WEBHOOK_EVENTS)
    ]}


@router.get("/webhooks")
@handle_api_errors
def api_list_webhooks():
    """List registered webhooks (URLs display-masked)."""
    # list_webhooks() already masks; re-apply at the response boundary so a
    # future change in the storage layer cannot accidentally leak a secret.
    return {"webhooks": [
        {**hook, "url": mask_webhook_url(hook.get("url", ""))}
        for hook in list_webhooks()
    ]}


@router.patch("/webhooks/{hook_id}")
@handle_api_errors
def api_set_webhook_events(hook_id: str, body: WebhookEventsRequest):
    """Change which events a webhook subscribes to."""
    from backend.ops.webhooks import set_webhook_events
    try:
        ok = set_webhook_events(hook_id, body.events)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not ok:
        raise HTTPException(status_code=404, detail=f"Unknown webhook {hook_id}.")
    return {"status": "updated", "events": body.events}


@router.delete("/webhooks/{hook_id}")
@handle_api_errors
def api_delete_webhook(hook_id: str):
    """Remove a webhook."""
    if not delete_webhook(hook_id):
        raise HTTPException(status_code=404, detail=f"Unknown webhook {hook_id}.")
    return {"status": "deleted"}


# --- Data maintenance -------------------------------------------------------
# All destructive actions are preview-first: pass confirm=true to actually
# delete. Nothing here touches benchmark data or the live database rows.

@router.get("/maintenance/overview")
@handle_api_errors
def api_maintenance_overview():
    """Read-only storage footprint overview for the Settings maintenance panel."""
    from backend.ops.maintenance import storage_overview
    return storage_overview()


@router.post("/maintenance/{action}")
@handle_api_errors
def api_run_maintenance(action: str, body: Optional[MaintenanceRequest] = None):
    """Preview or run one maintenance action.

    ``action``: vacuum | prune_exports | prune_backups | hf_prune |
    looplab_cleanup. Destructive forms require ``confirm=true``.
    """
    from backend.ops.maintenance import run_maintenance
    body = body or MaintenanceRequest()
    kwargs = {
        "confirm": body.confirm,
        "dry_run": body.dry_run,
        "keep_incomplete": body.keep_incomplete,
    }
    if body.keep is not None:
        kwargs["keep"] = body.keep
    try:
        return run_maintenance(action, **kwargs)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))


# --- Scheduled runs ---------------------------------------------------------

def _schedule_service():
    from backend.ops import scheduler
    return scheduler


def _schedule_call(fn, *args, **kwargs):
    """Run a scheduler service call with its ValueError contract mapped to HTTP.

    The scheduler defines its own ScheduleNotFoundError (ValueError subclass);
    translate it here so a missing id is 404 rather than a generic 500.
    """
    from backend.ops.scheduler import ScheduleNotFoundError
    try:
        return fn(*args, **kwargs)
    except ScheduleNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except (ValueError, TypeError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post("/schedules", status_code=201)
@handle_api_errors
def api_create_schedule(body: ScheduleCreateRequest):
    """Create a cron-scheduled benchmark run. API keys are never stored."""
    svc = _schedule_service()
    params = dict(body.params or {})
    params.update({
        "model": body.model,
        "benchmark": body.benchmark,
        "temperature": params.get("temperature", 0.0),
    })
    return _schedule_call(
        svc.create_schedule,
        name=body.name, model_name=body.model, benchmark_name=body.benchmark,
        params=params, cron=body.cron, tz=body.tz, enabled=body.enabled,
    )


@router.get("/schedules")
@handle_api_errors
def api_list_schedules():
    """List all scheduled runs with human-readable cron descriptions."""
    return {"schedules": _schedule_service().list_schedules()}


@router.get("/schedules/{schedule_id}")
@handle_api_errors
def api_get_schedule(schedule_id: int):
    return _schedule_call(_schedule_service().get_schedule, schedule_id)


@router.patch("/schedules/{schedule_id}")
@handle_api_errors
def api_update_schedule(schedule_id: int, body: ScheduleUpdateRequest):
    changes = {k: v for k, v in body.model_dump(exclude_none=True).items()
               if k not in ("model", "benchmark")}
    if body.model is not None:
        changes["model_name"] = body.model
    if body.benchmark is not None:
        changes["benchmark_name"] = body.benchmark
    return _schedule_call(_schedule_service().update_schedule, schedule_id, **changes)


@router.delete("/schedules/{schedule_id}")
@handle_api_errors
def api_delete_schedule(schedule_id: int):
    if not _schedule_service().delete_schedule(schedule_id):
        raise HTTPException(status_code=404, detail=f"Unknown schedule {schedule_id}.")
    return {"status": "deleted"}


@router.post("/schedules/{schedule_id}/run-now")
@handle_api_errors
def api_run_schedule_now(schedule_id: int):
    """Trigger a schedule immediately without changing its cron timing."""
    return _schedule_call(_schedule_service().run_schedule_now, schedule_id)



class LanEnabledBody(BaseModel):
    enabled: bool = True


@router.get("/lan")
def api_get_lan(request: Request):
    """LAN access switch state (loopback only — the owner manages it)."""
    from backend import auth as lan_auth
    if not lan_auth.is_loopback_request(request):
        raise HTTPException(status_code=403, detail="Manage LAN access from the server machine itself.")
    return {"enabled": lan_auth.lan_enabled(), "password_set": lan_auth.password_is_set()}


@router.post("/lan")
def api_set_lan(request: Request, body: LanEnabledBody):
    """Flip the LAN access switch. Off refuses ALL non-loopback requests,
    even with a valid Bearer token — no restart needed. Loopback only."""
    from backend import auth as lan_auth
    if not lan_auth.is_loopback_request(request):
        raise HTTPException(status_code=403, detail="Manage LAN access from the server machine itself.")
    lan_auth.set_lan_enabled(body.enabled)
    return {"status": "saved", "enabled": lan_auth.lan_enabled()}


class LanPasswordBody(BaseModel):
    password: str = ""


@router.get("/auth/status")
def api_auth_status(request: Request):
    """LAN gate state for the login screen. Never requires auth itself."""
    from backend import auth as lan_auth
    loopback = lan_auth.is_loopback_request(request)
    authed = lan_auth.lan_request_allowed(request)
    return {
        "lan_required": not loopback,
        "password_set": lan_auth.password_is_set(),
        "authenticated": authed,
        "lan_enabled": lan_auth.lan_enabled(),
    }


@router.post("/auth/setup")
async def api_auth_setup(request: Request, body: LanPasswordBody):
    """Set (or replace) the LAN password. Localhost only — LAN callers
    can never set the password, so a stranger can't claim an unset server."""
    from backend import auth as lan_auth
    if not lan_auth.is_loopback_request(request):
        raise HTTPException(status_code=403, detail="Set the password from the server machine first.")
    try:
        lan_auth.set_password(body.password)
        return {"status": "saved"}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/auth/login")
async def api_auth_login(request: Request, body: LanPasswordBody):
    """Verify the LAN password and issue a Bearer token.

    Per-client-IP brute-force limiter: 5 consecutive failures lock the IP out
    for 60 s; each subsequent failure doubles the lock (cap 15 min). Locked-out
    attempts are refused with 429 before the PBKDF2 check runs.
    """
    from backend import auth as lan_auth
    ip = lan_auth._client_ip(request)
    remaining = lan_auth.login_lock_remaining(ip)
    if remaining > 0:
        # Counts as a failure, so repeated hits extend the lockout.
        lan_auth.record_login_failure(ip)
        raise HTTPException(status_code=429,
                            detail=f"Too many failed logins — try again in {int(remaining)}s.")
    if not lan_auth.password_is_set():
        raise HTTPException(status_code=409, detail="No LAN password set yet — ask the server owner to set one.")
    if not lan_auth.verify_password(body.password or ""):
        lan_auth.record_login_failure(ip)
        raise HTTPException(status_code=401, detail="Wrong password.")
    lan_auth.record_login_success(ip)
    token, _ = lan_auth.issue_token()
    return {"token": token}
