"""Per-run hardware telemetry (RunTelemetry) tests.

Covers the sampler lifecycle (idempotence, flush, never-raise), the decimated
read path (bucket averaging + raw-row summary peaks), the cascade delete
behaviour, and the API endpoint.
"""
import time
from unittest.mock import patch

import pytest


def _seed_run(status="COMPLETED", benchmark="MMLU-Pro", model="m", total=100):
    from backend.database import Run, get_db
    with get_db() as db:
        run = Run(model_name=model, benchmark_name=benchmark, status=status,
                  current_index=total, total_samples=total,
                  parameters='{"quick_test": true}')
        db.add(run)
        db.commit()
        db.refresh(run)
        return run.id


def _seed_telemetry(run_id, rows):
    from backend.database import RunTelemetry, get_db
    with get_db() as db:
        db.add_all([RunTelemetry(**row) for row in rows])
        db.commit()


def _fixed_metrics(**overrides):
    m = {
        "cpu_percent": 25.0, "ram_used_gb": 8.0, "ram_total_gb": 16.0, "ram_percent": 50.0,
        "gpu_available": True, "gpu_name": "Test GPU", "gpu_load": 80.0,
        "vram_used_mb": 4096.0, "vram_total_mb": 8192.0, "vram_percent": 50.0,
        "gpu_temp_c": 65.0,
    }
    m.update(overrides)
    return m


class _ManualStopEvent:
    """Drives the sampler loop without wall-clock sleeps.

    ``wait()`` returns immediately and flips the stop flag after the requested
    number of ticks, so a test can assert an exact number of samples.
    """

    def __init__(self, ticks):
        self._set = False
        self._ticks = ticks
        self.waits = 0

    def is_set(self):
        return self._set

    def set(self):
        self._set = True

    def wait(self, timeout=None):
        self.waits += 1
        if self.waits >= self._ticks:
            self._set = True
        return self._set


def _drive_sampler(run_id, *, ticks=3, metrics=None):
    """Run one sampler pass synchronously with a fake clock and manual ticks."""
    from types import SimpleNamespace
    from backend.telemetry import run_sampler

    clock = [1000.0]

    def monotonic():
        clock[0] += 5.0
        return clock[0]

    ev = _ManualStopEvent(ticks)
    # Patch the module's time reference (not the global module) so nothing else
    # in the process observes the fake clock.
    with patch.object(run_sampler, "time", SimpleNamespace(monotonic=monotonic)), \
         patch("backend.telemetry.monitor.get_system_metrics",
               return_value=_fixed_metrics() if metrics is None else metrics):
        run_sampler._run_sampler(run_id, ev)
    return ev


class TestSamplerLifecycle:
    def test_start_is_idempotent(self):
        from backend.telemetry import run_sampler
        with patch("backend.telemetry.monitor.get_system_metrics", return_value=_fixed_metrics()):
            try:
                assert run_sampler.start_run_sampler(4242) is True
                assert run_sampler.start_run_sampler(4242) is False
                assert run_sampler.active_sampler_ids() == [4242]
            finally:
                run_sampler.stop_run_sampler(4242)
        assert run_sampler.active_sampler_ids() == []

    def test_disabled_flag_prevents_start(self, monkeypatch):
        from backend.telemetry import run_sampler
        monkeypatch.setattr(run_sampler, "RUN_TELEMETRY_ENABLED", False)
        assert run_sampler.start_run_sampler(4243) is False
        assert run_sampler.active_sampler_ids() == []

    def test_zero_interval_disables(self, monkeypatch):
        from backend.telemetry import run_sampler
        monkeypatch.setattr(run_sampler, "SAMPLER_INTERVAL", 0)
        assert run_sampler.start_run_sampler(4244) is False

    def test_sampler_writes_rows(self, monkeypatch):
        from backend.telemetry import run_sampler
        monkeypatch.setattr(run_sampler, "FLUSH_EVERY", 1)
        run_id = _seed_run()
        ev = _drive_sampler(run_id, ticks=3)
        assert ev.waits == 3
        from backend.database import RunTelemetry, get_db
        with get_db() as db:
            from sqlalchemy import func as sa_func
            n = db.query(sa_func.count(RunTelemetry.id)).filter(RunTelemetry.run_id == run_id).scalar()
            first = db.query(RunTelemetry).filter(RunTelemetry.run_id == run_id).order_by(RunTelemetry.id).first()
        assert n == 3
        assert first.t_offset >= 0.0
        assert first.cpu_percent == 25.0

    def test_sampler_clamps_impossible_gpu_load(self, monkeypatch):
        from backend.database import RunTelemetry, get_db
        from backend.telemetry import run_sampler
        monkeypatch.setattr(run_sampler, "SAMPLER_INTERVAL", 0.05)
        monkeypatch.setattr(run_sampler, "FLUSH_EVERY", 1)
        run_id = _seed_run()
        with patch("backend.telemetry.monitor.get_system_metrics",
                   return_value=_fixed_metrics(gpu_load=960368266954486.8)):
            assert run_sampler.start_run_sampler(run_id) is True
            time.sleep(0.2)
            run_sampler.stop_run_sampler(run_id, wait_seconds=2.0)
        with get_db() as db:
            values = [r.gpu_load for r in db.query(RunTelemetry)
                      .filter(RunTelemetry.run_id == run_id).all()]
        assert values
        assert max(values) == 100.0

    def test_sampler_clamp_with_fake_clock(self, monkeypatch):
        """Deterministic twin of the real-thread clamp test (no wall-clock sleep)."""
        from backend.database import RunTelemetry, get_db
        from backend.telemetry import run_sampler
        monkeypatch.setattr(run_sampler, "FLUSH_EVERY", 1)
        run_id = _seed_run()
        _drive_sampler(run_id, ticks=2, metrics=_fixed_metrics(gpu_load=960368266954486.8))
        with get_db() as db:
            values = [r.gpu_load for r in db.query(RunTelemetry)
                      .filter(RunTelemetry.run_id == run_id).all()]
        assert len(values) == 2
        assert max(values) == 100.0

    def test_sampler_survives_raising_metrics(self, monkeypatch):
        from types import SimpleNamespace
        from backend.telemetry import run_sampler
        monkeypatch.setattr(run_sampler, "FLUSH_EVERY", 1)
        run_id = _seed_run()
        ev = _ManualStopEvent(ticks=3)
        clock = [1000.0]

        def monotonic():
            clock[0] += 5.0
            return clock[0]

        with patch.object(run_sampler, "time", SimpleNamespace(monotonic=monotonic)), \
             patch("backend.telemetry.monitor.get_system_metrics", side_effect=RuntimeError("boom")):
            run_sampler._run_sampler(run_id, ev)
        assert ev.waits == 3
        assert run_sampler.active_sampler_ids() == []


class TestReadPath:
    def _seed_1000_rows(self, run_id):
        rows = []
        for i in range(1000):
            rows.append({
                "run_id": run_id,
                "t_offset": float(i * 5),
                "cpu_percent": 99.0 if i == 42 else float(i % 100),
                "ram_used_mb": float(10000 + i),
                "ram_percent": float(40 + i % 30),
                "gpu_load": float(i % 100),
                "gpu_temp_c": 60.0 if i != 7 else None,
                "vram_used_mb": float(4000 + i),
                "vram_percent": float(50 + i % 20),
            })
        _seed_telemetry(run_id, rows)

    def test_decimation_buckets_and_raw_peak(self):
        from backend.ops.stats import get_run_telemetry
        run_id = _seed_run()
        self._seed_1000_rows(run_id)
        out = get_run_telemetry(run_id, max_points=100)
        assert len(out["series"]["t"]) == 100
        # Summary peak must be the raw max, not a bucket average.
        assert out["summary"]["peak_cpu_percent"] == 99.0
        assert out["summary"]["samples"] == 1000
        assert max(out["series"]["cpu_percent"]) <= 99.0

    def test_historical_gpu_load_over_100_is_clamped(self):
        """Old AMD rows recorded impossible utilization (>100); read paths must cap it."""
        from backend.ops.stats import get_run_telemetry
        run_id = _seed_run()
        rows = [{
            "run_id": run_id, "t_offset": float(i * 5), "cpu_percent": 20.0,
            "ram_used_mb": 10000.0, "ram_percent": 50.0,
            "gpu_load": 156.0 if i % 2 else 109.2, "gpu_temp_c": None,
            "vram_used_mb": 4000.0, "vram_percent": 50.0,
        } for i in range(60)]
        _seed_telemetry(run_id, rows)
        raw = get_run_telemetry(run_id, max_points=0)
        assert raw["summary"]["peak_gpu_load"] == 100.0
        assert raw["summary"]["avg_gpu_load"] == 100.0
        assert max(raw["series"]["gpu_load"]) == 100.0
        decimated = get_run_telemetry(run_id, max_points=50)
        assert max(decimated["series"]["gpu_load"]) == 100.0

    def test_raw_max_points_returns_all_rows(self):
        from backend.ops.stats import get_run_telemetry
        run_id = _seed_run()
        self._seed_1000_rows(run_id)
        out = get_run_telemetry(run_id, max_points=0)
        assert len(out["series"]["t"]) == 1000

    def test_max_points_clamped(self):
        from backend.ops.stats import get_run_telemetry
        run_id = _seed_run()
        self._seed_1000_rows(run_id)
        out_lo = get_run_telemetry(run_id, max_points=10)    # clamps to 50 → 50 buckets of 20 rows each
        assert len(out_lo["series"]["t"]) == 50
        out_hi = get_run_telemetry(run_id, max_points=5000)  # clamps to 2000 → raw (1000 ≤ 2000)
        assert len(out_hi["series"]["t"]) == 1000

    def test_no_rows_returns_enabled_empty(self):
        from backend.ops.stats import get_run_telemetry
        run_id = _seed_run()
        out = get_run_telemetry(run_id)
        assert out["enabled"] is True
        assert out["summary"]["samples"] == 0
        assert out["series"]["t"] == []

    def test_unknown_run_raises(self):
        from backend.ops.errors import RunNotFoundError
        from backend.ops.stats import get_run_telemetry
        with pytest.raises(RunNotFoundError):
            get_run_telemetry(999999)

    def test_tokens_per_gb_vram_arithmetic(self):
        from backend.database import Result, get_db
        from backend.ops.stats import get_run_telemetry
        run_id = _seed_run()
        with get_db() as db:
            db.add(Result(run_id=run_id, task_id="m/0", prompt="p", raw_response="x",
                          correct=True, tps=100.0, ttft=0.1,
                          prompt_tokens=60000, response_tokens=30000, thinking_tokens=10000))
            db.add(Result(run_id=run_id, task_id="m/1", prompt="p", raw_response="x",
                          correct=True, tps=60.0, ttft=0.1,
                          prompt_tokens=0, response_tokens=0, thinking_tokens=0))
            db.commit()
        _seed_telemetry(run_id, [{
            "run_id": run_id, "t_offset": 0.0, "cpu_percent": 10.0, "ram_used_mb": 1000.0,
            "ram_percent": 25.0, "gpu_load": 50.0, "gpu_temp_c": None,
            "vram_used_mb": 8192.0, "vram_percent": 100.0,
        }])
        out = get_run_telemetry(run_id)
        assert out["summary"]["tokens_total"] == 100000
        # 8192 MB peak = 8 GB → 100,000 / 8 = 12,500 tokens per GB.
        assert out["summary"]["tokens_per_gb_vram"] == 12500.0
        # avg TPS over tps > 0 rows = 80 → 80 / 8 = 10.0 tokens/s per GB.
        assert out["summary"]["avg_tps_per_gb_vram"] == 10.0

    def test_gpu_temp_none_survives_serialization(self):
        import json
        from backend.ops.stats import get_run_telemetry
        run_id = _seed_run()
        _seed_telemetry(run_id, [{
            "run_id": run_id, "t_offset": 0.0, "cpu_percent": 10.0, "ram_used_mb": 1000.0,
            "ram_percent": 25.0, "gpu_load": 50.0, "gpu_temp_c": None,
            "vram_used_mb": 1024.0, "vram_percent": 50.0,
        }])
        out = get_run_telemetry(run_id)
        assert out["series"]["gpu_temp_c"] == [None]
        assert out["summary"]["peak_gpu_temp_c"] is None
        json.dumps(out)  # must not raise


class TestDeleteCascades:
    def test_delete_runs_removes_telemetry(self):
        from backend.database import RunTelemetry, get_db
        from backend.ops.reads import delete_runs
        run_id = _seed_run()
        _seed_telemetry(run_id, [{
            "run_id": run_id, "t_offset": 0.0, "cpu_percent": 10.0, "ram_used_mb": 1000.0,
            "ram_percent": 25.0, "gpu_load": 50.0, "gpu_temp_c": 55.0,
            "vram_used_mb": 1024.0, "vram_percent": 50.0,
        }])
        delete_runs(str(run_id))
        with get_db() as db:
            from sqlalchemy import func as sa_func
            assert db.query(sa_func.count(RunTelemetry.id)).filter(RunTelemetry.run_id == run_id).scalar() == 0

    def test_clear_all_history_removes_telemetry(self):
        from backend.database import RunTelemetry, get_db
        from backend.ops.reads import clear_all_history
        run_id = _seed_run()
        _seed_telemetry(run_id, [{
            "run_id": run_id, "t_offset": 0.0, "cpu_percent": 10.0, "ram_used_mb": 1000.0,
            "ram_percent": 25.0, "gpu_load": 50.0, "gpu_temp_c": 55.0,
            "vram_used_mb": 1024.0, "vram_percent": 50.0,
        }])
        clear_all_history("CONFIRM")
        with get_db() as db:
            from sqlalchemy import func as sa_func
            assert db.query(sa_func.count(RunTelemetry.id)).scalar() == 0


class TestApiEndpoint:
    def test_telemetry_endpoint_shape_and_404(self):
        from httpx import AsyncClient, ASGITransport
        from backend.main import app
        import asyncio

        run_id = _seed_run()

        async def _go():
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
                ok = await c.get(f"/api/runs/{run_id}/telemetry")
                missing = await c.get("/api/runs/2147483647/telemetry")
                return ok, missing

        ok, missing = asyncio.run(_go())
        assert missing.status_code == 404
        assert ok.status_code == 200
        body = ok.json()
        assert body["enabled"] is True
        assert "summary" in body and "series" in body
