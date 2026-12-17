"""Tests for backend/telemetry/monitor.py — sanitize, shape, cache (all mocked, no hardware)."""
import time
from contextlib import contextmanager
from unittest.mock import Mock, patch


@contextmanager
def _fake_hardware(cpu_percent):
    """Patch psutil and the GPU probes so metrics are deterministic on any machine."""
    from backend.telemetry import monitor
    with patch.object(monitor, "psutil") as ps, \
         patch.object(monitor.shutil, "which", return_value=None), \
         patch.object(monitor, "_get_wmi_gpu_static", return_value={}), \
         patch.object(monitor, "_get_gpu_counters_typeperf", return_value={}):
        ps.cpu_percent.return_value = cpu_percent
        ps.virtual_memory.return_value = type("V", (), {
            "used": 4 * 2**30, "total": 16 * 2**30, "percent": 25.0})()
        yield ps


def _reset_cpu_state():
    """Clear both the metrics cache and the last-known-good CPU sample."""
    from backend.telemetry import monitor
    monitor._telemetry_cache = {}
    with monitor._cpu_sample_lock:
        monitor._last_cpu_sample["value"] = 0.0
        monitor._last_cpu_sample["at"] = 0.0


class TestSanitizeFloat:
    def test_nan_inf_none(self):
        from backend.telemetry.monitor import _sanitize_float
        assert _sanitize_float(float("nan")) == 0.0
        assert _sanitize_float(float("inf")) == 0.0
        assert _sanitize_float(float("-inf")) == 0.0
        assert _sanitize_float(None) == 0.0
        assert _sanitize_float("bad") == 0.0
        assert _sanitize_float(12.5) == 12.5

    def test_all_floats_finite(self):
        import math
        from backend.telemetry import monitor
        from backend.telemetry.monitor import get_system_metrics
        monitor._telemetry_cache = {}
        with patch("backend.telemetry.monitor.psutil") as ps:
            ps.cpu_percent.return_value = 10.0
            ps.virtual_memory.return_value = type("V", (), {
                "used": 4 * 2**30, "total": 16 * 2**30, "percent": 25.0})()
            with patch("backend.telemetry.monitor._get_gpu_counters_typeperf", return_value={}), \
                 patch("backend.telemetry.monitor._get_vram_total_from_registry", return_value=0):
                m = get_system_metrics()
        for k, v in m.items():
            if isinstance(v, float):
                assert math.isfinite(v), k


class TestMetricsShape:
    def test_expected_keys(self):
        from backend.telemetry import monitor
        from backend.telemetry.monitor import get_system_metrics
        monitor._telemetry_cache = {}
        with patch("backend.telemetry.monitor.psutil") as ps:
            ps.cpu_percent.return_value = 5.0
            ps.virtual_memory.return_value = type("V", (), {
                "used": 2 * 2**30, "total": 8 * 2**30, "percent": 25.0})()
            with patch("backend.telemetry.monitor._get_gpu_counters_typeperf", return_value={}), \
                 patch("backend.telemetry.monitor._get_vram_total_from_registry", return_value=0):
                m = get_system_metrics()
        for key in ("cpu_percent", "ram_used_gb", "ram_total_gb", "ram_percent",
                    "gpu_available", "gpu_name", "gpu_load",
                    "vram_total_mb", "vram_used_mb", "vram_percent"):
            assert key in m, key


class TestCache:
    def test_returns_copy_not_reference(self):
        from backend.telemetry import monitor
        monitor._telemetry_cache = {}
        with patch.object(monitor, "psutil") as ps:
            ps.cpu_percent.return_value = 1.0
            ps.virtual_memory.return_value = type("V", (), {
                "used": 1 * 2**30, "total": 8 * 2**30, "percent": 12.5})()
            with patch.object(monitor, "_get_gpu_counters_typeperf", return_value={}), \
                 patch.object(monitor, "_get_vram_total_from_registry", return_value=0):
                a = monitor.get_system_metrics()
                b = monitor.get_system_metrics()
        assert a == b
        assert a is not b


class TestCpuSampling:
    """Regression: one CPU sample per call; cpu_percent and cpu_load never diverge."""

    def test_both_cpu_fields_come_from_one_sample_on_cache_hit(self):
        from backend.telemetry import monitor
        _reset_cpu_state()
        with _fake_hardware(20.0):
            first = monitor.get_system_metrics()
        with _fake_hardware(55.0):
            second = monitor.get_system_metrics()
        assert first["cpu_percent"] == first["cpu_load"] == 20.0
        # The cache hit must refresh cpu_load too — it used to stay at the
        # cached 20.0 while cpu_percent moved to 55.0.
        assert second["cpu_percent"] == second["cpu_load"] == 55.0

    def test_both_cpu_fields_match_when_cache_expires(self):
        from backend.telemetry import monitor
        _reset_cpu_state()
        with _fake_hardware(33.0) as ps:
            first = monitor.get_system_metrics()
            # Force the second call down the fresh path while keeping the
            # sampled value identical to the injected one.
            with monitor._telemetry_cache_lock:
                monitor._telemetry_cache["cached_at"] = 0.0
            second = monitor.get_system_metrics()
            # Exactly one non-blocking psutil sample per get_system_metrics().
            assert ps.cpu_percent.call_count == 2
        assert first["cpu_percent"] == first["cpu_load"] == 33.0
        assert second["cpu_percent"] == second["cpu_load"] == 33.0

    def test_zero_sample_reuses_recent_good_value(self):
        from backend.telemetry import monitor
        _reset_cpu_state()
        with _fake_hardware(44.0):
            first = monitor.get_system_metrics()
        with _fake_hardware(0.0):
            second = monitor.get_system_metrics()
        assert first["cpu_percent"] == first["cpu_load"] == 44.0
        # psutil's near-zero-interval 0.0 must not clobber the last real read.
        assert second["cpu_percent"] == second["cpu_load"] == 44.0

    def test_zero_sample_reuses_recent_good_value_on_fresh_path(self):
        from backend.telemetry import monitor
        _reset_cpu_state()
        with _fake_hardware(44.0):
            monitor.get_system_metrics()
        with _fake_hardware(0.0):
            with monitor._telemetry_cache_lock:
                monitor._telemetry_cache["cached_at"] = 0.0
            second = monitor.get_system_metrics()
        assert second["cpu_percent"] == second["cpu_load"] == 44.0

    def test_zero_sample_with_no_recent_good_value_stays_zero(self):
        from backend.telemetry import monitor
        _reset_cpu_state()
        with _fake_hardware(0.0):
            m = monitor.get_system_metrics()
        # Nothing to reuse — do not fabricate a value.
        assert m["cpu_percent"] == m["cpu_load"] == 0.0

    def test_stale_good_value_is_not_reused(self):
        from backend.telemetry import monitor
        _reset_cpu_state()
        with monitor._cpu_sample_lock:
            monitor._last_cpu_sample["value"] = 45.0
            monitor._last_cpu_sample["at"] = time.monotonic() - 60.0
        with _fake_hardware(0.0):
            m = monitor.get_system_metrics()
        assert m["cpu_percent"] == m["cpu_load"] == 0.0


class TestWmiStaticCache:
    def test_skips_wmic_when_binary_missing_and_caches(self):
        from backend.telemetry import monitor
        monitor._wmi_static_cache = None
        try:
            with patch.object(monitor.shutil, "which", return_value=None):
                with patch.object(monitor.subprocess, "run") as run:
                    first = monitor._get_wmi_gpu_static()
                    second = monitor._get_wmi_gpu_static()
            run.assert_not_called()
            assert first == second
            assert monitor._wmi_static_cache is not None
        finally:
            monitor._wmi_static_cache = None

    def test_returns_copy_not_reference(self):
        from backend.telemetry import monitor
        monitor._wmi_static_cache = {"gpu_name": "Test GPU"}
        try:
            a = monitor._get_wmi_gpu_static()
            a["gpu_name"] = "MUTATED"
            assert monitor._get_wmi_gpu_static()["gpu_name"] == "Test GPU"
        finally:
            monitor._wmi_static_cache = None


class TestTypeperfGpuLoad:
    """Regression: AMD's PDH engine counter can report >100; utilization is 0-100."""

    @staticmethod
    def _counters_with(values):
        from backend.telemetry import monitor
        header = '"PDH-CSV 4.0)"' + ',"engine"' * len(values)
        row = '"11/29/2026 16:38:42.429"' + ''.join(f',"{v}"' for v in values)
        engine_csv = f"{header}\n{row}"
        # First subprocess call reads GPU engines, second reads adapter memory.
        with patch.object(monitor.subprocess, "run", side_effect=[
            Mock(returncode=0, stdout=engine_csv, stderr=""),
            Mock(returncode=1, stdout="", stderr=""),
        ]):
            return monitor._get_gpu_counters_typeperf()

    def test_amd_engine_over_100_is_clamped(self):
        # RX 7600 XT has been observed reporting 109.193604 for one engine.
        assert self._counters_with([0.940918, 109.193604, 9.703289])["gpu_load"] == 100.0

    def test_normal_utilization_is_unchanged(self):
        assert self._counters_with([0.940918, 87.3])["gpu_load"] == 87.3
