"""Per-run hardware telemetry series for the run details view (split from ops/stats.py)."""

import logging

from sqlalchemy import case as sa_case, func as sa_func
from sqlalchemy.orm import load_only as sa_load_only

from backend.database import get_db

logger = logging.getLogger(__name__)


def get_run_telemetry(run_id: int, max_points: int = 600) -> dict:
    """Per-run hardware telemetry for the run-details view.

    Returns ``{"run_id", "enabled", "summary", "series"}``. ``series`` is
    column-oriented (``t`` plus one array per metric) and maps directly onto
    Recharts line charts.

    Rules:
      - ``max_points=0`` returns the raw rows (hard cap 20,000); otherwise it
        is clamped to 50-2000 (default 600).
      - Series are decimated: consecutive rows are bucketed into
        ``ceil(n / max_points)`` groups and **averaged** per bucket (temp
        averages only over non-null values). The summary always uses the raw
        rows, so peaks are never smoothed away.
      - Runs with no rows (pre-feature): ``enabled: True`` + empty series +
        zeroed summary. Not an error. Unknown run ids raise
        ``RunNotFoundError``.
      - ``gpu_name``/``vram_total_mb`` come from the current machine (local
        app — the benchmark runs on the host reporting these).
      - Derived metrics, documented as such (not official vendor numbers):
        ``tokens_per_gb_vram = tokens_total / (peak_vram_mb / 1024)`` and
        ``avg_tps_per_gb_vram`` = the run's average TPS over samples with
        tps > 0, divided by the same GB of peak VRAM. Both are ``None`` when
        no VRAM peak exists.
    """
    from backend.database import Run, Result, RunTelemetry
    from backend.ops.errors import RunNotFoundError

    try:
        max_points = int(max_points)
    except (TypeError, ValueError):
        max_points = 600
    if max_points != 0:
        max_points = min(max(max_points, 50), 2000)

    def _round1(v):
        try:
            return round(float(v), 1)
        except (TypeError, ValueError):
            return 0.0

    def _pct(v):
        # Older AMD telemetry rows can hold impossible values (>100) from the
        # unclamped PDH counter; keep them within the physical 0-100 range.
        return min(max(_round1(v), 0.0), 100.0)

    with get_db() as db:
        run = db.query(Run.id).filter(Run.id == run_id).first()
        if not run:
            raise RunNotFoundError(run_id)

        rows = (
            db.query(RunTelemetry)
            # Only the metric columns the series/summary read are fetched;
            # id/run_id/created_at stay deferred instead of riding along for
            # every one of potentially tens of thousands of rows.
            .options(sa_load_only(
                RunTelemetry.t_offset, RunTelemetry.cpu_percent,
                RunTelemetry.ram_used_mb, RunTelemetry.ram_percent,
                RunTelemetry.gpu_load, RunTelemetry.gpu_temp_c,
                RunTelemetry.vram_used_mb, RunTelemetry.vram_percent,
            ))
            .filter(RunTelemetry.run_id == run_id)
            .order_by(RunTelemetry.t_offset.asc(), RunTelemetry.id.asc())
            .limit(20_000 if max_points == 0 else 1_000_000_000)
            .all()
        )
        tokens_total = (
            db.query(sa_func.sum(sa_func.coalesce(Result.prompt_tokens, 0)
                                 + sa_func.coalesce(Result.response_tokens, 0)
                                 + sa_func.coalesce(Result.thinking_tokens, 0)))
            .filter(Result.run_id == run_id)
            .scalar()
        ) or 0
        avg_tps = (
            db.query(sa_func.avg(sa_case((Result.tps > 0, Result.tps), else_=None)))
            .filter(Result.run_id == run_id)
            .scalar()
        )

    def _avg(vals, default=0.0):
        vals = [v for v in vals if v is not None]
        return sum(vals) / len(vals) if vals else default

    def _series_from(rs):
        return {
            "t": [_round1(r.t_offset) for r in rs],
            "cpu_percent": [_round1(r.cpu_percent) for r in rs],
            "ram_used_mb": [_round1(r.ram_used_mb) for r in rs],
            "ram_percent": [_round1(r.ram_percent) for r in rs],
            "gpu_load": [_pct(r.gpu_load) for r in rs],
            "gpu_temp_c": [None if r.gpu_temp_c is None else _round1(r.gpu_temp_c) for r in rs],
            "vram_used_mb": [_round1(r.vram_used_mb) for r in rs],
            "vram_percent": [_round1(r.vram_percent) for r in rs],
        }

    def _current_machine():
        try:
            from backend.telemetry.monitor import get_cached_system_metrics
            m = get_cached_system_metrics()
            return m.get("gpu_name"), (_round1(m.get("vram_total_mb")) if m.get("vram_total_mb") else None)
        except Exception:
            logger.debug("Telemetry read of current metrics failed", exc_info=True)
            return None, None

    if not rows:
        gpu_name, vram_total_mb = _current_machine()
        return {
            "run_id": run_id,
            "enabled": True,
            "summary": {
                "samples": 0, "duration_s": 0.0,
                "avg_cpu_percent": 0.0, "peak_cpu_percent": 0.0,
                "avg_ram_mb": 0.0, "peak_ram_mb": 0.0,
                "avg_gpu_load": 0.0, "peak_gpu_load": 0.0,
                "peak_gpu_temp_c": None, "peak_vram_mb": 0.0, "peak_vram_percent": 0.0,
                "vram_total_mb": vram_total_mb,
                "tokens_total": int(tokens_total),
                "tokens_per_gb_vram": None,
                "avg_tps_per_gb_vram": None,
                "gpu_name": gpu_name,
            },
            "series": {k: [] for k in ("t", "cpu_percent", "ram_used_mb", "ram_percent",
                                       "gpu_load", "gpu_temp_c", "vram_used_mb", "vram_percent")},
        }

    # Summary from raw rows (peaks must not be smoothed away by decimation).
    duration_s = _round1(max(r.t_offset for r in rows) - min(r.t_offset for r in rows)) if len(rows) > 1 else 0.0
    non_null_t = [r.gpu_temp_c for r in rows if r.gpu_temp_c is not None]
    peak_vram_mb = max((r.vram_used_mb or 0.0) for r in rows)
    summary = {
        "samples": len(rows),
        "duration_s": duration_s,
        "avg_cpu_percent": _round1(_avg([r.cpu_percent for r in rows])),
        "peak_cpu_percent": _round1(max((r.cpu_percent or 0.0) for r in rows)),
        "avg_ram_mb": _round1(_avg([r.ram_used_mb for r in rows])),
        "peak_ram_mb": _round1(max((r.ram_used_mb or 0.0) for r in rows)),
        "avg_gpu_load": _round1(_avg([_pct(r.gpu_load) for r in rows])),
        "peak_gpu_load": max(_pct(r.gpu_load) for r in rows),
        "peak_gpu_temp_c": _round1(max(non_null_t)) if non_null_t else None,
        "peak_vram_mb": _round1(peak_vram_mb),
        "peak_vram_percent": _round1(max((r.vram_percent or 0.0) for r in rows)),
        "vram_total_mb": None,
        "tokens_total": int(tokens_total),
        "tokens_per_gb_vram": None,
        "avg_tps_per_gb_vram": None,
        "gpu_name": None,
    }
    gpu_name, vram_total_mb = _current_machine()
    summary["vram_total_mb"] = vram_total_mb
    summary["gpu_name"] = gpu_name
    gb_peak = peak_vram_mb / 1024.0
    if gb_peak > 0:
        summary["tokens_per_gb_vram"] = round(tokens_total / gb_peak, 2)
        if avg_tps:
            summary["avg_tps_per_gb_vram"] = round(float(avg_tps) / gb_peak, 2)

    # Decimate the series for the charts; bucket-average each column.
    if max_points == 0 or len(rows) <= max_points:
        series = _series_from(rows)
    else:
        bucket_n = -(-len(rows) // max_points)  # ceil
        t_series, cpu_series, ram_mb_series, ram_pct_series = [], [], [], []
        gpu_series, temp_series, vram_mb_series, vram_pct_series = [], [], [], []
        for i in range(0, len(rows), bucket_n):
            bucket = rows[i:i + bucket_n]
            t_series.append(_round1(_avg([r.t_offset for r in bucket])))
            cpu_series.append(_round1(_avg([r.cpu_percent for r in bucket])))
            ram_mb_series.append(_round1(_avg([r.ram_used_mb for r in bucket])))
            ram_pct_series.append(_round1(_avg([r.ram_percent for r in bucket])))
            gpu_series.append(_pct(_avg([r.gpu_load for r in bucket])))
            ntb = [r.gpu_temp_c for r in bucket if r.gpu_temp_c is not None]
            temp_series.append(_round1(_avg(ntb)) if ntb else None)
            vram_mb_series.append(_round1(_avg([r.vram_used_mb for r in bucket])))
            vram_pct_series.append(_round1(_avg([r.vram_percent for r in bucket])))
        series = {
            "t": t_series, "cpu_percent": cpu_series, "ram_used_mb": ram_mb_series,
            "ram_percent": ram_pct_series, "gpu_load": gpu_series, "gpu_temp_c": temp_series,
            "vram_used_mb": vram_mb_series, "vram_percent": vram_pct_series,
        }

    return {"run_id": run_id, "enabled": True, "summary": summary, "series": series}
