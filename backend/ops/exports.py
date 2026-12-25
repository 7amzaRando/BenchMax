"""File exports (CSV/JSON/XLSX/markdown), Trusted Cards, and diffs."""

import csv
import html as html_mod
import json
import logging
import os
import re
import statistics
import time
from contextlib import contextmanager

import pandas as pd
from sqlalchemy import or_
from sqlalchemy.orm import joinedload

from backend.config import AGGREGATE_TASK_IDS, ROOT
from backend.database import Run, Result, get_db
from backend.telemetry.monitor import get_system_metrics
from backend.version import __version__


from backend.ops.bench import _instantiate_benchmark, _make_client, _run_async
from backend.ops.stats import (
    _add_scoring_columns,
    _compute_result_stats,
    _compute_run_stats_sql,
    get_anti_loop,
)
from backend.ops.history import load_cross_comparison, load_history, load_leaderboard

logger = logging.getLogger(__name__)

# The card is stamped with the app version that produced it, so it can never
# go stale after a release (it used to be a hardcoded "2.0").
CARD_VERSION = __version__

# Spreadsheet formula-injection prefixes — cells starting with these are
# evaluated as formulas by Excel/LibreOffice when a CSV is opened.
_CSV_INJECTION_PREFIXES = ("=", "+", "-", "@")
# openpyxl's IllegalCharacterError class — control chars XML 1.0 forbids.
_XLSX_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_XLSX_MAX_CELL = 32767  # Excel's hard per-cell character limit
_XLSX_TRUNC_MARKER = "\u2026[truncated]"


def _csv_safe_cell(value):
    """Prefix a leading formula character with an apostrophe (CSV injection)."""
    if isinstance(value, str) and value and value[0] in _CSV_INJECTION_PREFIXES:
        return "'" + value
    return value


def _xlsx_safe_cell(value):
    """Strip XML-illegal control chars and cap at Excel's 32,767-char limit.

    The truncation marker is included inside the Excel cell limit so openpyxl
    does not silently re-truncate it away.
    """
    if not isinstance(value, str):
        return value
    v = _XLSX_ILLEGAL_RE.sub("", value)
    if len(v) > _XLSX_MAX_CELL:
        keep = _XLSX_MAX_CELL - len(_XLSX_TRUNC_MARKER)
        v = v[:keep] + _XLSX_TRUNC_MARKER
    return v


def _md_cell(value) -> str:
    """Escape a value for a Markdown table cell: pipe-escape + newline flatten."""
    s = str(value if value is not None else "")
    return _flatten_md(s).replace("|", "\\|")


def _md_code(value) -> str:
    """Escape a value for an inline-code span inside a Markdown table."""
    s = str(value if value is not None else "")
    return _flatten_md(s).replace("`", "'").replace("|", "\\|")


def _md_line(value) -> str:
    """Flatten a value for a single Markdown prose line (no pipe concern)."""
    return _flatten_md(str(value if value is not None else ""))


def _flatten_md(s: str) -> str:
    return s.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


def _md_fence(content: str) -> str:
    """Return a code fence long enough to hold content verbatim (``` or ````)."""
    content = content or ""
    longest = max((len(m.group(0)) for m in re.finditer(r"`+", content)), default=0)
    return "`" * max(3, longest + 1)


def _run_params_for_export(run) -> dict:
    """Flatten a Run's stored parameters into export-friendly columns."""
    try:
        params = run.get_parameters() if run is not None else {}
    except Exception:
        logger.debug("Export param decode failed, using defaults", exc_info=True)
        params = {}
    if not isinstance(params, dict):
        params = {}
    quick_test = params.get("quick_test")
    if quick_test is None and run is not None:
        quick_test = (run.total_samples or 0) <= 10
    return {
        "model": run.model_name if run is not None else "",
        "benchmark": run.benchmark_name if run is not None else "",
        "run_status": run.status if run is not None else "",
        "temperature": params.get("temperature", ""),
        "max_tokens": params.get("max_completion_tokens", params.get("max_tokens", "")),
        "system_prompt": params.get("system_prompt") or "",
        "quick_test": bool(quick_test),
        "repetition_detection_off": bool(params.get("disable_repetition_detection", False)),
        "context_length": params.get("context_length", ""),
        "api_url": params.get("api_url", ""),
        "batch_id": run.batch_id if run is not None and run.batch_id else "",
        "detection_off": bool(getattr(run, "detection_off", False)) if run is not None else False,
        "queued_at": getattr(run, "queued_at", None),
        "started_at": getattr(run, "started_at", None),
        "ended_at": getattr(run, "ended_at", None),
        "termination_reason": (getattr(run, "termination_reason", None) or ""),
        "failed_at_index": getattr(run, "failed_at_index", None),
        "error_class": (getattr(run, "error_class", None) or ""),
        "run_meta": json.dumps(run.get_meta(), default=str)
        if run is not None and hasattr(run, "get_meta") else "{}",
    }


# Aggregate pseudo-rows (BenchMax Personal/Lite/Tectonic BMS rollups) are not
# graded samples — they must never appear as "✅ sample" rows in exports.
_AGGREGATE_TASK_IDS = AGGREGATE_TASK_IDS


def _export_sample_meta(r) -> str:
    """sample_meta JSON for exports, without the duplicated request payload.

    ``request_messages`` repeats the prompt/response text that already has its
    own columns and dominates the blob's size (an agentic run embeds its whole
    tool history), so it is replaced by an explicit marker; the full value
    stays in ``results.sample_meta_json`` and the Sample Inspector.
    """
    meta = getattr(r, "get_meta", lambda: {})()
    if isinstance(meta, dict):
        meta = dict(meta)
        messages = meta.get("request_messages")
        if messages:
            meta["request_messages"] = (
                f"[omitted from export: {len(messages)} message(s); "
                "see results.sample_meta_json or the Sample Inspector]"
            )
    return json.dumps(meta, default=str)


def _result_to_export_dict(r, run=None) -> dict:
    row = {
        "run_id": r.run_id,
        "task_id": r.task_id,
        "correct": r.correct,
        "elapsed_time": r.elapsed_time,
        "tps": r.tps,
        "ttft": r.ttft,
        "prompt_tokens": r.prompt_tokens,
        "thinking_tokens": r.thinking_tokens,
        "response_tokens": r.response_tokens,
        "error_message": r.error_message,
        "prompt": r.prompt,
        "raw_response": r.raw_response,
        "extracted_code": r.extracted_code,
        "finish_reason": getattr(r, "finish_reason", None) or "",
        "error_category": getattr(r, "error_category", None) or "",
        "attempt_index": getattr(r, "attempt_index", 0) or 0,
        "sample_meta": _export_sample_meta(r),
    }
    if run is not None:
        row.update(_run_params_for_export(run))
    return _add_scoring_columns(row, r)


_EXPORT_FILE_RE = re.compile(
    r"^(run_|batch_|all_history|selected_runs|leaderboard_|comparison_|export_)[\w]*\.(csv|json|xlsx|md)$",
    re.IGNORECASE,
)
_EXPORT_KEEP = 50


def prune_old_exports(keep: int = _EXPORT_KEEP) -> int:
    """Keep the newest ``keep`` generated export files in records/; delete older ones.

    Exports accumulate one timestamped file per call with no upper bound; a
    bounded prune keeps the directory tidy without ever touching user data
    (only files matching the generated-export naming pattern are considered).
    Returns the number of files deleted.
    """
    records = ROOT / "records"
    if not records.is_dir():
        return 0
    candidates = [
        p for p in records.iterdir()
        if p.is_file() and _EXPORT_FILE_RE.match(p.name)
    ]
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    removed = 0
    for p in candidates[keep:]:
        try:
            p.unlink()
            removed += 1
        except OSError:
            logger.debug("prune_old_exports: failed to remove %s", p)
    if removed:
        logger.info("Pruned %d old export file(s) from records/ (kept %d).", removed, keep)
    return removed


def _prune_after_write() -> None:
    """Reap old exports after every write, not only at startup.

    A long-lived server would otherwise accumulate files without bound.
    Pruning must never fail the export that triggered it.
    """
    try:
        prune_old_exports()
    except Exception:
        logger.debug("Post-export prune failed", exc_info=True)


@contextmanager
def _atomic_write(path):
    """Write ``path`` atomically through a sibling ``.part`` file.

    The ``.part`` suffix deliberately does not match ``_EXPORT_FILE_RE``, so a
    crash or a disk-full failure mid-write can never leave a truncated file
    that the pruner or the storage overview mistakes for a finished export.
    """
    tmp = path.with_name(path.name + ".part")
    try:
        yield tmp
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _xlsx_cell_value(value):
    """Convert one cell to a type openpyxl can write (native Python scalars).

    Row-by-row conversion avoids the second full DataFrame the old
    ``df.map(_xlsx_safe_cell)`` built. NumPy/pandas scalars are unwrapped to
    their Python equivalents; missing values become empty cells (None).
    """
    value = _xlsx_safe_cell(value)
    if value is None or value is pd.NaT:
        return None
    if isinstance(value, pd.Timestamp):
        return value.to_pydatetime()
    item = getattr(value, "item", None)  # NumPy scalar -> Python scalar
    if callable(item) and not isinstance(value, (str, bytes)):
        try:
            value = item()
        except (ValueError, AttributeError):
            pass
    if isinstance(value, float) and pd.isna(value):
        return None
    return value


def _xlsx_append(ws, values) -> None:
    """Append one row to a write-only sheet, forcing formula-like text to strings.

    openpyxl turns any string starting with ``=`` into a live formula cell and
    Excel also evaluates leading ``+ - @`` on some paths. CSV exports prefix
    these cells; XLSX keeps the literal value by forcing ``data_type='s'``.
    """
    from openpyxl.cell import WriteOnlyCell

    out = []
    for value in values:
        v = _xlsx_cell_value(value)
        if isinstance(v, str) and v and v[0] in _CSV_INJECTION_PREFIXES:
            cell = WriteOnlyCell(ws, value=v)
            cell.data_type = "s"
            out.append(cell)
        else:
            out.append(v)
    ws.append(out)


def _write_xlsx(path, df: pd.DataFrame) -> None:
    """Stream ``df`` into ``path`` in openpyxl write-only mode.

    Write-only mode keeps only the current row in memory, so very large
    exports do not pay for a full sanitized copy of the frame plus the whole
    workbook at once.
    """
    from openpyxl import Workbook

    wb = Workbook(write_only=True)
    ws = wb.create_sheet()
    _xlsx_append(ws, [str(col) for col in df.columns])
    for row in df.itertuples(index=False, name=None):
        _xlsx_append(ws, row)
    wb.save(path)


def _export_dataframe(df: pd.DataFrame, prefix: str, fmt: str) -> tuple[str | None, str]:
    if df.empty:
        return None, "No history to export."
    records = ROOT / "records"
    os.makedirs(records, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    if fmt == "CSV":
        path = records / f"{prefix}_{ts}.csv"
        with _atomic_write(path) as tmp:
            df.map(_csv_safe_cell).to_csv(tmp, index=False)
    elif fmt == "JSON":
        path = records / f"{prefix}_{ts}.json"
        with _atomic_write(path) as tmp:
            df.to_json(tmp, orient="records", indent=2)
    elif fmt == "XLSX":
        path = records / f"{prefix}_{ts}.xlsx"
        try:
            with _atomic_write(path) as tmp:
                _write_xlsx(tmp, df)
        except Exception as e:
            from openpyxl.utils.exceptions import IllegalCharacterError
            if not isinstance(e, IllegalCharacterError):
                raise
            # Pre-strip should make this unreachable — degrade to CSV rather
            # than 500 the export.
            logger.warning("XLSX export hit an illegal character after sanitizing; falling back to CSV", exc_info=True)
            path = records / f"{prefix}_{ts}.csv"
            with _atomic_write(path) as tmp:
                df.map(_csv_safe_cell).to_csv(tmp, index=False)
            _prune_after_write()
            return str(path), f"XLSX failed (illegal characters) — exported CSV as {path.name}"
    else:
        return None, f"Unsupported format: {fmt}"
    _prune_after_write()
    return str(path), f"Exported to {path.name}"


_EXPORT_PAGE = 200  # rows fetched per batch while streaming an export
_EXPORT_HEADER_SAMPLE = 1000  # rows scanned to discover scoring_details keys


def _export_result_query(db, run_ids):
    """Result rows for export in stored order, aggregate rows excluded.

    NULL task ids are kept (the old in-Python filter did), so the SQL filter
    is the exact equivalent of ``r.task_id not in _AGGREGATE_TASK_IDS``.
    """
    query = db.query(Result).filter(Result.run_id.in_(run_ids))
    query = (query.order_by(Result.id) if len(run_ids) == 1
             else query.order_by(Result.run_id, Result.id))
    return query.filter(
        or_(Result.task_id.is_(None), Result.task_id.notin_(_AGGREGATE_TASK_IDS))
    )


# Fixed row shape of _result_to_export_dict (before run-level and scoring
# columns). Kept adjacent to that function; a regression test pins the order.
_RESULT_EXPORT_BASE_COLUMNS = (
    "run_id", "task_id", "correct", "elapsed_time", "tps", "ttft",
    "prompt_tokens", "thinking_tokens", "response_tokens", "error_message",
    "prompt", "raw_response", "extracted_code", "finish_reason",
    "error_category", "attempt_index", "sample_meta",
)
_RUN_EXPORT_PARAM_COLUMNS = (
    "model", "benchmark", "run_status", "temperature", "max_tokens",
    "system_prompt", "quick_test", "repetition_detection_off",
    "context_length", "api_url", "batch_id", "detection_off", "queued_at",
    "started_at", "ended_at", "termination_reason", "failed_at_index",
    "error_class", "run_meta",
)


def _scoring_keys(details) -> tuple:
    """Keys of a stored scoring_details value (JSON text or dict)."""
    if isinstance(details, str):
        try:
            details = json.loads(details)
        except ValueError:
            return ()
    return tuple(details) if isinstance(details, dict) else ()


def _result_export_columns(query) -> list[str]:
    """Header order for a streamed result export.

    Mirrors what ``pd.DataFrame(rows)`` produced: the fixed row shape first,
    then each scoring_details key on first appearance. Only the small
    scoring_details column is read here, never prompt/response text, and only
    the first ``_EXPORT_HEADER_SAMPLE`` rows: a scoring key that first appears
    later is missed in the CSV header by design (JSON rows stay complete) so
    header discovery stays bounded on 10k-sample runs.
    """
    columns = list(_RESULT_EXPORT_BASE_COLUMNS) + list(_RUN_EXPORT_PARAM_COLUMNS)
    seen = set(columns)
    for (details,) in (query.with_entities(Result.scoring_details)
                       .limit(_EXPORT_HEADER_SAMPLE).yield_per(1000)):
        for key in _scoring_keys(details):
            if key not in seen:
                seen.add(key)
                columns.append(key)
    return columns


def _write_csv_rows(fh, columns, rows) -> int:
    writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    count = 0
    for row in rows:
        writer.writerow({c: _csv_safe_cell(row.get(c)) for c in columns})
        count += 1
    return count


def _write_json_rows(fh, rows) -> int:
    from backend.observability import json_safe
    fh.write("[\n")
    count = 0
    for row in rows:
        if count:
            fh.write(",\n")
        # allow_nan=False: a NaN run parameter used to be written as bare
        # NaN/Infinity, which is not valid JSON (the API layer sanitizes,
        # file exports bypass it).
        fh.write("  " + json.dumps(json_safe(row), default=str,
                                  ensure_ascii=False, allow_nan=False))
        count += 1
    fh.write("\n]\n")
    return count


def _export_result_stream(db, run_ids, run_by_id, prefix, fmt) -> tuple[str | None, str]:
    """Stream one run's/batch's result rows straight to disk (CSV/JSON/XLSX).

    A full Result row can carry a megabyte of prompt/response text; loading
    every row into a list and then a DataFrame held the whole run in memory.
    Here only one row (plus the discovered header) is alive at a time.
    """
    if fmt not in ("CSV", "JSON", "XLSX"):
        return None, f"Unsupported format: {fmt}"
    query = _export_result_query(db, run_ids)
    columns = _result_export_columns(query)
    # No COUNT() pre-pass: peek the first row of the same streaming query.
    # An empty export returns before any directory/file is created.
    row_iter = iter(query.yield_per(_EXPORT_PAGE))
    first = next(row_iter, None)
    if first is None:
        return None, "No results to export."
    records = ROOT / "records"
    os.makedirs(records, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    path = records / f"{prefix}_{ts}.{fmt.lower()}"

    def _rows():
        yield _result_to_export_dict(first, run_by_id.get(first.run_id))
        for r in row_iter:
            yield _result_to_export_dict(r, run_by_id.get(r.run_id))

    with _atomic_write(path) as tmp:
        if fmt == "XLSX":
            from openpyxl import Workbook

            wb = Workbook(write_only=True)
            ws = wb.create_sheet()
            _xlsx_append(ws, columns)
            for row in _rows():
                _xlsx_append(ws, [row.get(c) for c in columns])
            wb.save(tmp)
        else:
            with open(tmp, "w", encoding="utf-8", newline="") as fh:
                if fmt == "CSV":
                    _write_csv_rows(fh, columns, _rows())
                else:
                    _write_json_rows(fh, _rows())
    _prune_after_write()
    return str(path), f"Exported to {path.name}"


def export_results(run_id_str: str, format_type: str) -> tuple[str | None, str]:
    """Exports a single run's results as CSV, JSON or Excel. One row per sample with
    full prompt/response text, timing, tokens, errors, benchmark extras, plus
    run-level columns (model, benchmark, status, temperature, max tokens,
    system prompt, quick-test flag, API URL, batch)."""
    with get_db() as db:
        run_id = int(run_id_str)
        run = db.query(Run).filter(Run.id == run_id).first()
        if not run:
            return None, "Run not found."
        return _export_result_stream(db, [run_id], {run_id: run}, f"run_{run_id}", format_type)


def export_batch_results(batch_id: str, format_type: str) -> tuple[str | None, str]:
    """Exports all results across a batch as CSV, JSON or Excel. Same per-sample detail
    as export_results (full prompt/response text + run-level columns),
    stacked across every run in the batch."""
    with get_db() as db:
        runs = db.query(Run).filter(Run.batch_id == batch_id).order_by(Run.id).all()
        if not runs:
            return None, "Batch not found."
        run_by_id = {r.id: r for r in runs}
        safe_bid = "".join(ch for ch in batch_id[:8] if ch.isalnum() or ch in ("-", "_")) or "batch"
        return _export_result_stream(db, list(run_by_id), run_by_id, f"batch_{safe_bid}", format_type)


def export_all_history(format_type: str = "CSV") -> tuple[str | None, str]:
    """Exports all completed/failed runs as CSV or JSON via load_history(). Includes per-run summary metrics."""
    df = load_history().runs
    if df.empty:
        return None, "No history to export."
    return _export_dataframe(df, "all_history", format_type)


def export_selected_runs(run_ids_csv: str, format_type: str = "CSV") -> tuple[str | None, str]:
    """Exports per-run summaries for the given comma-separated run IDs (same columns as history export)."""
    wanted = [int(x) for x in (run_ids_csv or "").split(",") if x.strip().isdigit()]
    if not wanted:
        return None, "No run IDs provided."
    # Push the id filter into SQL: only the selected runs are aggregated.
    df = load_history(run_ids=wanted).runs
    if df.empty:
        return None, "No history to export."
    sel = df[df["Run ID"].isin(wanted)].copy()
    if sel.empty:
        return None, "No matching runs found."
    sel["__ord"] = sel["Run ID"].apply(lambda v: wanted.index(v) if v in wanted else len(wanted))
    sel = sel.sort_values("__ord").drop(columns="__ord")
    return _export_dataframe(sel, "selected_runs", format_type)


def export_leaderboard(format_type: str = "CSV") -> tuple[str | None, str]:
    """Exports the leaderboard as CSV, JSON, or Excel."""
    df = load_leaderboard()
    if df.empty:
        return None, "No leaderboard data to export."
    return _export_dataframe(df, "leaderboard", format_type)


def export_comparison(run_ids_csv: str, format_type: str = "CSV") -> tuple[str | None, str]:
    """Exports cross-run comparison (accuracy, latency, tokens) as CSV, JSON, or Excel."""
    acc_df, lat_df, tok_df = load_cross_comparison(run_ids_csv)
    if acc_df.empty:
        return None, "No comparison data to export."
    # Token counts are already self-describing ("Total Tokens") — merge on the
    # shared identity columns so nothing gets duplicate Model_x/Model_y/_x/_y
    # suffixes. Accuracy's sample count stays "Total".
    merged = (
        acc_df.merge(lat_df, on=["Run ID", "Run", "Model", "Benchmark"], how="outer")
        .merge(tok_df, on=["Run ID", "Run", "Model", "Benchmark"], how="outer")
    )
    return _export_dataframe(merged, "comparison", format_type)


def export_run_markdown(run_id_str: str) -> tuple[str | None, str]:
    """Generates a detailed Markdown report for a single run: summary stats,
    full configuration (temperature, max tokens, system prompt, flags, API URL,
    context, batch), a compact table of every sample, and the complete
    prompt + model response + error for every failed sample."""
    with get_db() as db:
        run_id = int(run_id_str)
        run = db.query(Run).filter(Run.id == run_id).first()
        if not run:
            return None, "Run not found."
        results = [r for r in db.query(Result).filter(Result.run_id == run_id).order_by(Result.id).all()
                   if r.task_id not in _AGGREGATE_TASK_IDS]
        stats = _compute_result_stats(results)
        n = stats["total"]
        ok = stats["correct"]
        accuracy = stats["accuracy"]
        cfg = _run_params_for_export(run)

        duration_str = "—"
        # Execution window, not created_at→updated_at: notes edits and
        # resumes bump updated_at and would inflate an old run's duration
        # by days (history.py uses the same rule).
        _started = run.started_at or run.created_at
        _ended = run.ended_at
        if run.status in ("COMPLETED", "FAILED", "HALTED") and _started and _ended:
            diff_sec = int((_ended - _started).total_seconds())
            if diff_sec >= 3600:
                duration_str = f"{diff_sec // 3600}h {(diff_sec % 3600) // 60}m"
            elif diff_sec >= 60:
                duration_str = f"{diff_sec // 60}m {diff_sec % 60}s"
            else:
                duration_str = f"{diff_sec}s"

        failed = [r for r in results if not r.correct]
        errors = [r for r in results if r.error_message]

        lines = [
            f"# BenchMax Report — {_md_line(run.benchmark_name)}",
            "",
            "| Metric | Value |",
            "|--------|-------|",
            f"| Model | `{_md_code(run.model_name)}` |",
            f"| Benchmark | {_md_cell(run.benchmark_name)} |",
            f"| Status | {_md_cell(run.status)} |",
            f"| Accuracy | **{accuracy}%** ({ok}/{n}) |",
            f"| Avg TPS | {stats['avg_tps']} |",
            f"| Avg TTFT | {stats['avg_ttft']}s |",
            f"| Avg Prompt TPS | {stats['avg_prompt_tps']} |",
            f"| Total Tokens | {stats['total_tk']:,} |",
            f"| Thinking Tokens | {stats['think_tk']:,} |",
            f"| Response Tokens | {stats['resp_tk']:,} |",
            f"| Duration | {duration_str} |",
            f"| Run ID | #{run.id} |",
            f"| Date | {run.created_at.strftime('%Y-%m-%d %H:%M') if run.created_at else '—'} |",
            "",
            "## Configuration",
            "",
            "| Setting | Value |",
            "|---------|-------|",
            f"| Temperature | {_md_cell(cfg['temperature']) if cfg['temperature'] != '' else 'default'} |",
            f"| Max Tokens | {_md_cell(cfg['max_tokens']) if cfg['max_tokens'] != '' else 'default'} |",
            f"| System Prompt | {_md_cell(cfg['system_prompt']) if cfg['system_prompt'] else '—'} |",
            f"| Quick Test | {_md_cell(cfg['quick_test'])} |",
            f"| Repetition Detection Off | {_md_cell(cfg['repetition_detection_off'])} |",
            f"| Anti-loop Rejected | {get_anti_loop(run.id)['rejected']} |",
            f"| Anti-loop Tokens Saved | {get_anti_loop(run.id)['tokens_saved']} |",
            f"| Anti-loop Time Saved (s) | {get_anti_loop(run.id)['time_saved_s']} |",
            f"| Context Length | {_md_cell(cfg['context_length']) if cfg['context_length'] != '' else '—'} |",
            f"| API URL | `{_md_code(cfg['api_url'] or '—')}` |",
            f"| Batch | `{_md_code(cfg['batch_id'] or '—')}` |",
            "",
        ]

        lines.append("## All Samples")
        lines.append("")
        lines.append("| Task | Correct | TPS | TTFT (s) | Think | Resp | Error |")
        lines.append("|------|---------|-----|----------|-------|------|-------|")
        for r in results:
            err = _md_cell((r.error_message or "")[:120])
            mark = "PASS" if r.correct else "FAIL"
            lines.append(
                f"| {_md_cell(r.task_id or 'unknown')} | {mark} | {r.tps or 0} | "
                f"{r.ttft or 0} | {r.thinking_tokens or 0} | "
                f"{r.response_tokens or 0} | {err} |"
            )
        lines.append("")

        if failed:
            lines.append(f"## Failed Samples — Full Detail ({len(failed)})")
            lines.append("")
            for r in failed:
                task = _md_line(r.task_id or "unknown")
                lines.append(f"### {task}")
                lines.append("")
                if r.error_message:
                    lines.append(f"**Error:** {_md_line(r.error_message)}")
                    lines.append("")
                for label, content in (("**Prompt:**", r.prompt),
                                       ("**Model Response:**", r.raw_response),
                                       ("**Extracted Code:**", r.extracted_code)):
                    if label == "**Extracted Code:**" and not r.extracted_code:
                        continue
                    fence = _md_fence(content or "")
                    lines.append(label)
                    lines.append("")
                    lines.append(fence)
                    lines.append(content or "")
                    lines.append(fence)
                    lines.append("")

        if errors and len(errors) != len(failed):
            err_only = [r for r in errors if r.correct]
            if err_only:
                lines.append(f"## Errors (correct but with warnings) ({len(err_only)})")
                lines.append("")
                for r in err_only[:10]:
                    lines.append(f"- **{_md_line(r.task_id)}**: {_md_line((r.error_message or '')[:120])}")
                lines.append("")

        if run.notes:
            lines.append("## Notes")
            lines.append("")
            lines.append(_md_line(run.notes))
            lines.append("")

        lines.append("---")
        lines.append("*Generated by BenchMax*")

        md_content = "\n".join(lines)
        os.makedirs(ROOT / "records", exist_ok=True)
        ts = time.strftime("%Y%m%d_%H%M%S")
        path = ROOT / "records" / f"run_{run_id}_{ts}.md"
        with _atomic_write(path) as tmp:
            tmp.write_text(md_content, encoding="utf-8")
        _prune_after_write()
        return str(path), f"Exported to {path.name}"


def export_all_history_markdown() -> tuple[str | None, str]:
    """Generates a detailed Markdown report of all runs: a full summary table
    plus a per-run section with stats, configuration, notes, and failed-sample
    errors for every run in history."""
    df = load_history().runs
    if df.empty:
        return None, "No history to export."

    lines = [
        "# BenchMax — All Runs Summary",
        "",
        f"*Generated {time.strftime('%Y-%m-%d %H:%M')}*",
        "",
        f"**{len(df)} runs total**",
        "",
        "| Run ID | Model | Benchmark | Status | Correct | Total | Accuracy | Avg TPS | Avg TTFT | Avg Prompt TPS | Total Tokens | Think | Resp | Duration | Date | Notes |",
        "|--------|-------|-----------|--------|---------|-------|----------|---------|----------|----------------|--------------|-------|------|----------|------|-------|",
    ]

    for _, row in df.iterrows():
        rid = _md_cell(row.get("Run ID", ""))
        model = _md_cell(row.get("Model", ""))
        bench = _md_cell(row.get("Benchmark", ""))
        status = _md_cell(row.get("Status", ""))
        correct = _md_cell(row.get("Correct", ""))
        total = _md_cell(row.get("Total", ""))
        acc = _md_cell(row.get("Accuracy", ""))
        tps = _md_cell(row.get("Avg TPS", ""))
        ttft = _md_cell(row.get("Avg TTFT", ""))
        prompt_tps = _md_cell(row.get("Avg Prompt TPS", ""))
        tokens = _md_cell(row.get("Total Tokens", ""))
        think = _md_cell(row.get("Thinking Tokens", ""))
        resp = _md_cell(row.get("Response Tokens", ""))
        duration = _md_cell(row.get("Duration", ""))
        date = _md_cell(row.get("Created", ""))
        notes = _md_cell(row.get("Notes", ""))
        lines.append(
            f"| {rid} | {model} | {bench} | {status} | {correct} | {total} | "
            f"{acc} | {tps} | {ttft} | {prompt_tps} | {tokens} | {think} | "
            f"{resp} | {duration} | {date} | {notes} |"
        )

    os.makedirs(ROOT / "records", exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    path = ROOT / "records" / f"all_history_{ts}.md"
    ordered_ids = []
    for _, row in df.iterrows():
        try:
            ordered_ids.append(int(row.get("Run ID")))
        except (TypeError, ValueError):
            continue
    with _atomic_write(path) as tmp:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n\n")
            with get_db() as db:
                # One joined query for every run + the columns the sections
                # read. The old loop re-queried the Run row and ALL Result rows
                # (full prompt/response text included) once per run while the
                # file was being written. Nothing here reads the big TEXT
                # columns, so load_only covers the failed-sample error lines
                # and the stats pass with no full-text fetch at all.
                detail_runs = {}
                if ordered_ids:
                    for run in db.query(Run).options(joinedload(Run.results).load_only(
                            Result.id, Result.task_id, Result.correct,
                            Result.error_message, Result.tps, Result.ttft,
                            Result.thinking_tokens, Result.response_tokens,
                            Result.prompt_tokens, Result.scoring_details,
                    )).filter(Run.id.in_(ordered_ids)).all():
                        detail_runs[run.id] = run
                for rid in ordered_ids:
                    run = detail_runs.get(rid)
                    if not run:
                        continue
                    cfg = _run_params_for_export(run)
                    results = sorted(
                        (r for r in run.results if r.task_id not in _AGGREGATE_TASK_IDS),
                        key=lambda r: r.id,
                    )
                    stats = _compute_result_stats(results)
                    failed = [r for r in results if not r.correct]
                    # One run's section at a time -- never the whole history.
                    section = [
                        f"## Run #{_md_line(rid)} — {_md_line(run.model_name)} / {_md_line(run.benchmark_name)}",
                        "",
                        (
                            f"Status `{run.status}` · Accuracy **{stats['accuracy']}%** "
                            f"({stats['correct']}/{stats['total']}) · Avg TPS {stats['avg_tps']} · "
                            f"Avg TTFT {stats['avg_ttft']}s · Avg Prompt TPS {stats['avg_prompt_tps']} · "
                            f"Tokens {stats['total_tk']:,} (think {stats['think_tk']:,}, "
                            f"resp {stats['resp_tk']:,})"
                        ),
                        "",
                        (
                            f"Temperature `{_md_line(cfg['temperature']) if cfg['temperature'] != '' else 'default'}` · "
                            f"Max tokens `{_md_line(cfg['max_tokens']) if cfg['max_tokens'] != '' else 'default'}` · "
                            f"Quick test `{_md_line(cfg['quick_test'])}` · "
                            f"Repetition detection off `{_md_line(cfg['repetition_detection_off'])}` · "
                            f"Context `{_md_line(cfg['context_length']) if cfg['context_length'] != '' else '—'}` · "
                            f"Batch `{_md_line(cfg['batch_id'] or '—')}`"
                        ),
                        "",
                    ]
                    if cfg["system_prompt"]:
                        section.append(f"System prompt: {_md_line(cfg['system_prompt'])}")
                        section.append("")
                    if run.notes:
                        section.append(f"Notes: {_md_line(run.notes)}")
                        section.append("")
                    if failed:
                        section.append(f"Failed samples ({len(failed)}):")
                        section.append("")
                        for r in failed:
                            err = _md_line((r.error_message or "wrong answer")[:200])
                            section.append(f"- **{_md_line(r.task_id or 'unknown')}**: {err}")
                        section.append("")
                    fh.write("\n".join(section) + "\n")
            fh.write("---\n*Generated by BenchMax*\n")
    _prune_after_write()
    return str(path), f"Exported to {path.name}"


def _fmt_ctx_k(n) -> str:
    """Format a context length as '262k' (rounded thousands)."""
    try:
        return f"{int(round(int(n) / 1000))}k"
    except Exception:
        return "?"


def _card_quant(value) -> str:
    """Normalize LM Studio quantization: v0 string or v1 {name, bits} object."""
    if isinstance(value, dict):
        value = value.get("name")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return ""


async def _query_card_model_info(client, model_id: str) -> tuple[dict, dict]:
    """Fetch /api/v0 metadata + /api/v1 native entry for a model id."""
    v0: dict = {}
    v1entry: dict = {}
    try:
        meta = await client.get_models_metadata()
        if isinstance(meta, dict):
            v0 = meta.get(model_id, {}) or {}
    except Exception as e:
        logger.debug(f"card v0 metadata failed: {e}")
    try:
        base = client.base_url.rsplit("/v1", 1)[0] if "/v1" in client.base_url else client.base_url
        resp = await client._get_client().get(f"{base}/api/v1/models", timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            entries = data.get("models", data.get("data", []))
            for e in entries:
                if isinstance(e, dict) and (e.get("key") == model_id or e.get("id") == model_id):
                    v1entry = e
                    break
    except Exception as e:
        logger.debug(f"card v1 metadata failed: {e}")
    return v0, v1entry


def build_trusted_card(run_id: int) -> dict:
    """Build a copy-paste Trusted Card block for a single run.

    Model specs are queried live from LM Studio (best effort — falls back
    to '?' when offline), except quantization: the value captured at run
    start wins so a historical card stays accurate after a model is
    unloaded or re-quantized. Score/timing come from stored results;
    hardware is this machine's current telemetry + OS string.
    """
    from backend.ops.errors import RunNotFoundError

    with get_db() as db:
        run = db.query(Run).filter(Run.id == run_id).first()
        if not run:
            raise RunNotFoundError(run_id)
        stats = _compute_run_stats_sql(db, run_id)
        stored_meta = run.get_meta() or {}
        params = run.get_parameters()
        api_url = params.get("api_url") or "http://127.0.0.1:1234/v1"
        api_key = params.get("api_key") or ""
        model_id = run.model_name
        benchmark = run.benchmark_name or "?"
        date_str = run.created_at.strftime("%Y-%m-%d") if run.created_at else "?"
        acc = stats.get("accuracy", 0.0)
        tps = stats.get("avg_tps", 0.0)
        prompt_tps = stats.get("avg_prompt_tps", 0.0)
        correct = stats.get("correct", 0)
        total = stats.get("total", 0)
        status = run.status or ""
        qt = params.get("quick_test")
        quick_test = bool(qt) if qt is not None else (run.total_samples or 0) <= 10
        # Precise per-sample token/TTFT means (unrounded — _compute_batch_stats_sql
        # rounds ttft to 1dp), over the same graded rows as the headline stats.
        from backend.ops.stats_common import sql_row_predicates
        _skipped_pred, _aggregate_pred, graded = sql_row_predicates(
            Result.task_id, Result.scoring_details)
        rows = (db.query(Result.thinking_tokens, Result.response_tokens, Result.ttft)
                .filter(Result.run_id == run_id, graded).all())
        n = len(rows) or 1
        think_sum = sum((r[0] or 0) for r in rows)
        resp_sum = sum((r[1] or 0) for r in rows)
        token_vals = [(r[0] or 0) + (r[1] or 0) for r in rows]
        ttfts = [r[2] for r in rows if r[2]]
        avg_tok = round((think_sum + resp_sum) / n, 1)
        med_tok = round(statistics.median(token_vals), 1) if token_vals else 0
        avg_ttft = round(sum(ttfts) / len(ttfts), 3) if ttfts else 0.0

    # Live model specs (best effort)
    display_name, publisher, arch = model_id, "?", "?"
    size_gb, max_ctx, loaded_ctx = "?", None, None
    v0, v1e = {}, None
    try:
        client = _make_client(api_url, api_key)

        async def _gather():
            try:
                return await _query_card_model_info(client, model_id)
            finally:
                await client.aclose()

        v0, v1e = _run_async(_gather())
        if v1e:
            display_name = v1e.get("display_name") or model_id
            publisher = v1e.get("publisher") or v0.get("publisher", "?") or "?"
            arch = v1e.get("architecture") or v0.get("arch", "?") or "?"
            sb = v1e.get("size_bytes")
            if sb:
                try:
                    size_gb = f"{float(sb) / (1024 ** 3):.2f}"
                except Exception:
                    size_gb = "?"
            max_ctx = v1e.get("max_context_length") or v0.get("max_context_length")
            for inst in v1e.get("loaded_instances", []) or []:
                cfg = (inst or {}).get("config", {}) or {}
                if cfg.get("context_length"):
                    loaded_ctx = cfg["context_length"]
                    break
        elif v0:
            publisher = v0.get("publisher", "?") or "?"
            arch = v0.get("arch", "?") or "?"
            max_ctx = v0.get("max_context_length")
    except Exception as e:
        logger.debug(f"card model lookup failed: {e}")
    # Stored value first: it describes the file actually used by this run.
    quant = (_card_quant(stored_meta.get("model_quantization"))
             or _card_quant((v1e or {}).get("quantization"))
             or _card_quant(v0.get("quantization")) or "?")
    if loaded_ctx is None:
        loaded_ctx = (v0.get("loaded_context_length")
                      or stored_meta.get("context_length_loaded") or max_ctx)

    # Hardware (current machine)
    try:
        m = get_system_metrics()
    except Exception:
        logger.debug("Trusted card: telemetry unavailable, using CPU fallback", exc_info=True)
        m = {}
    gpu = (m.get("gpu_name") or "CPU").strip()
    try:
        vram_gb = int(round(float(m.get("vram_total_mb", 0)) / 1024)) if m.get("vram_total_mb") else 0
    except Exception:
        logger.debug("Trusted card: unparsable vram_total_mb %r", m.get("vram_total_mb"), exc_info=True)
        vram_gb = 0
    try:
        ram_gb = int(round(float(m.get("ram_total_gb", 0)))) if m.get("ram_total_gb") else 0
    except Exception:
        logger.debug("Trusted card: unparsable ram_total_gb %r", m.get("ram_total_gb"), exc_info=True)
        ram_gb = 0
    gpu_part = f"{gpu} {vram_gb}GB" if vram_gb else gpu
    hw_str = f"{gpu_part} | {ram_gb}GB RAM"
    acc_str = f"{acc:g}"
    tps_str = f"{tps:g}"
    tok_total = think_sum + resp_sum
    think_pct = round(think_sum * 100 / tok_total) if tok_total else 0
    resp_pct = 100 - think_pct if tok_total else 0
    flags = ""
    if quick_test:
        flags += " [quick-test]"
    if status and status not in ("COMPLETED",):
        flags += f" [{status}]"
    kv_k, kv_v = stored_meta.get("kv_cache_k_quant"), stored_meta.get("kv_cache_v_quant")
    kv_line = f"KV cache: K {kv_k or '?'} / V {kv_v or '?'}\n" if (kv_k or kv_v) else ""
    text = (
        f"BenchMax Trusted Card v{CARD_VERSION} | {date_str}\n"
        f"Model: {display_name} ({publisher}/{model_id})\n"
        f"Config: {arch} | {quant} | {size_gb} GB\n"
        f"{kv_line}"
        f"Context: {_fmt_ctx_k(max_ctx)} max / {_fmt_ctx_k(loaded_ctx)} loaded\n"
        f"Hardware: {hw_str}\n"
        f"Benchmark: Run #{run_id} {benchmark} \u2014 {acc_str}% ({correct}/{total}, {tps_str} tps){flags}\n"
        f"Tokens: {avg_tok} avg / {med_tok} med (think {think_pct}% \u00b7 resp {resp_pct}%) | TTFT avg {avg_ttft:.3f}s | Prompt {f'{prompt_tps:g} t/s' if prompt_tps else 'n/a'}"
    )
    return {
        "run_id": run_id,
        "text": text,
        "display_name": display_name,
        "publisher": publisher,
        "model_id": model_id,
        "arch": arch,
        "quant": quant,
        "size_gb": size_gb,
        "max_context": max_ctx,
        "loaded_context": loaded_ctx,
        "hardware": hw_str,
        "date": date_str,
        "benchmark": benchmark,
        "accuracy": acc,
        "correct": correct,
        "total": total,
        "status": status,
        "quick_test": quick_test,
        "avg_tps": tps,
        "avg_prompt_tps": prompt_tps,
        "avg_tokens": avg_tok,
        "median_tokens": med_tok,
        "think_pct": think_pct,
        "resp_pct": resp_pct,
        "avg_ttft": avg_ttft,
    }


def generate_diff(run_id_str: str, task_id: str) -> str:
    """Generate a side-by-side HTML diff between the expected answer and model output.

    Loads the benchmark dataset to find the ground-truth answer, fetches the
    model's response from the Result row, and produces a unified diff using
    ``difflib.HtmlDiff``. Works for all benchmark types (code, MCQ, text).
    """
    with get_db() as db:
        try:
            run_id = int(run_id_str)
            run = db.query(Run).filter(Run.id == run_id).first()
            if not run:
                return "<p>Run not found.</p>"
            result = db.query(Result).filter(
                Result.run_id == run_id, Result.task_id == task_id
            ).first()
            if not result:
                safe_task_id = html_mod.escape(task_id)
                return f"<p>Result for {safe_task_id} not found.</p>"
            result_data = {
                "extracted_code": result.extracted_code or "",
                "raw_response": result.raw_response or "",
                "prompt": result.prompt or "",
            }
            try:
                bench = _instantiate_benchmark(run.benchmark_name, db, None)
            except ValueError:
                # Removed/renamed benchmark (e.g. MCP-Bench, Speed Test):
                # class and dataset are gone, but old Result rows remain.
                # Fall back to stored model output instead of
                # "Error: Unknown benchmark: ...".
                safe_bench = html_mod.escape(run.benchmark_name)
                prompt = html_mod.escape((result.prompt or "")[:2000])
                extracted = html_mod.escape((result.extracted_code or "")[:2000])
                raw = html_mod.escape((result.raw_response or "")[:4000])
                return (
                    '<div class="diff-panel">'
                    f'<div class="diff-caption">'
                    f'Benchmark <b>{safe_bench}</b> is no longer available (removed or renamed) — '
                    'showing stored model output without expected answer.</div>'
                    '<div class="diff-label">Prompt</div>'
                    f'<pre class="diff-code" style="max-height:200px;margin-bottom:12px">{prompt}</pre>'
                    '<div class="diff-label">Model Answer</div>'
                    f'<pre class="diff-code">{extracted or raw}</pre>'
                    '</div>'
                )
            try:
                dataset = bench.load_dataset()
            except Exception:
                # Dataset file gone (e.g. old NIAHS single-needle stubs after
                # redesign) — still show stored question + model answer.
                logger.warning("generate_diff: dataset unavailable for %s, using stored output",
                               run.benchmark_name)
                return bench._generate_question_answer_diff({}, result_data)
            sample = next((s for s in dataset if s.get("task_id") == task_id), None)
            if not sample:
                m = re.match(r"sample_(\d+)", task_id)
                if m:
                    idx = int(m.group(1))
                    if 0 <= idx < len(dataset):
                        sample = dataset[idx]
                # Also try question_id (LiveCodeBench) and key (IFEval) lookups.
                if not sample:
                    sample = next(
                        (s for s in dataset
                         if s.get("question_id") == task_id or s.get("key") == task_id),
                        None,
                    )
                if not sample:
                    # Stale task_id (dataset regenerated since the run, e.g.
                    # NIAHS redesign, brutal rewrites) — show stored output.
                    logger.warning("generate_diff: dataset record %s not found for %s, using stored output",
                                   task_id, run.benchmark_name)
                    return bench._generate_question_answer_diff({}, result_data)
            html = bench.generate_diff(sample, result_data)
            return html
        except Exception as e:
            logger.error(f"generate_diff error: {e}", exc_info=True)
            safe_err = html_mod.escape(str(e))
            return f"<p>Error: {safe_err}</p>"
