import logging
import time
import math
import json
import psutil
import subprocess
import shutil
import platform

logger = logging.getLogger(__name__)


def _sanitize_float(val, default=0.0):
    """Ensure float is JSON-compliant (not nan, not inf)."""
    try:
        if val is None:
            return default
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return default
        return f
    except (ValueError, TypeError):
        return default


# winreg is Windows-only standard library for registry access
try:
    import winreg
    WINREG_AVAILABLE = True
except ImportError:
    WINREG_AVAILABLE = False

# Telemetry cache to avoid expensive GPU counter queries every call
_telemetry_cache: dict = {}
_telemetry_cache_ttl = 5.0  # seconds — covers 1-2 frontend poll intervals (3s each)
import threading  # noqa: E402
_telemetry_cache_lock = threading.Lock()

# Single-flight for the expensive gather: on a cold cache, concurrent pollers
# would each spawn the same GPU probe subprocesses. One caller gathers while
# the others wait for its result; the event is set when no gather is running.
_gather_in_flight = threading.Event()
_gather_in_flight.set()  # set == idle
_GATHER_WAIT_TIMEOUT = 30.0  # safety valve; longest probe chain is a few seconds

# Last real CPU reading, used only to paper over psutil's non-blocking 0.0
# artifact (see _sample_cpu_percent). Guarded by its own lock so sampling
# never contends with the telemetry cache lock.
_cpu_sample_lock = threading.Lock()
_last_cpu_sample = {"value": 0.0, "at": 0.0}  # monotonic timestamp
_CPU_REUSE_WINDOW = 5.0  # seconds — one UI poll interval plus slack

# Static GPU identity cache (name + VRAM total) for _get_wmi_gpu_static.
# None = not resolved yet; dict (possibly empty) = resolved, return a copy.
_wmi_static_cache: dict | None = None
_wmi_static_cache_at: float = 0.0
# An empty WMI probe result (timeout, cold WMI service) is retried after this
# window instead of disabling GPU telemetry for the rest of the process.
_WMI_EMPTY_RETRY_S = 60.0


def _get_gpu_counters_typeperf() -> dict:
    """
    Reads real-time GPU metrics via typeperf (fast, no PowerShell overhead).
    Works on Windows 10+ for AMD, NVIDIA, and Intel GPUs.
    Runs in ~0.3-0.5s vs ~1.7s for Get-Counter.
    Returns dict with gpu_load, vram_used_mb, or empty dict.
    """
    result = {}

    # --- GPU utilization ---
    try:
        cmd = ["typeperf", "-sc", "1", "-si", "0", r"\GPU Engine(*)\Utilization Percentage"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=6.0)
        if r.returncode == 0 and r.stdout.strip():
            lines = r.stdout.strip().splitlines()
            if len(lines) >= 2:
                data_line = lines[1]
                parts = data_line.split('","')
                vals = []
                for p in parts:
                    clean = p.strip('"')
                    try:
                        vals.append(abs(float(clean)))
                    except ValueError:
                        pass
                # Max utilization across all engines (3D, Copy, Compute, etc.).
                # AMD's PDH counter can report values above 100 per engine
                # (observed 109.19 on an RX 7600 XT), which is physically
                # impossible — treat anything above 100 as a saturated GPU.
                if vals:
                    result["gpu_load"] = round(min(max(max(vals), 0.0), 100.0), 1)
    except Exception as e:
        logger.debug(f"typeperf GPU load failed: {e}")

    # --- VRAM usage ---
    try:
        cmd = ["typeperf", "-sc", "1", "-si", "0", r"\GPU Adapter Memory(*)\Dedicated Usage"]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=6.0)
        if r.returncode == 0 and r.stdout.strip():
            lines = r.stdout.strip().splitlines()
            if len(lines) >= 2:
                data_line = lines[1]
                parts = data_line.split('","')
                # Multiple adapters report one instance each (hybrid iGPU +
                # dGPU). Take the largest usage: the adapter holding the model
                # is the one doing the work, not whichever instance came first.
                best = 0.0
                for p in parts:
                    clean = p.strip('"')
                    try:
                        best = max(best, float(clean))
                    except ValueError:
                        pass
                if best > 0:
                    result["vram_used_mb"] = round(best / (1024 * 1024), 0)
    except Exception as e:
        logger.debug(f"typeperf VRAM failed: {e}")

    return result


def _get_vram_total_from_registry(gpu_name: str) -> int | None:
    """Read VRAM total from driver registry key.

    WMI Win32_VideoController.AdapterRAM is a UInt32, capped at ~4 GB.
    The driver registry key 'HardwareInformation.qwMemorySize' is a QWORD (64-bit)
    and correctly reports VRAM for >4 GB cards (AMD, NVIDIA, Intel).
    """
    if not WINREG_AVAILABLE:
        return None
    best: int | None = None
    try:
        base_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_path) as base_key:
            i = 0
            while True:
                try:
                    sub_key_name = winreg.EnumKey(base_key, i)
                    i += 1
                    try:
                        with winreg.OpenKey(base_key, sub_key_name) as sub_key:
                            driver_desc = winreg.QueryValueEx(sub_key, "DriverDesc")[0]
                            if gpu_name.upper() in driver_desc.upper() or driver_desc.upper() in gpu_name.upper():
                                vram = winreg.QueryValueEx(sub_key, "HardwareInformation.qwMemorySize")[0]
                                if isinstance(vram, int) and vram > 0:
                                    # Loose name matching can hit both a hybrid
                                    # iGPU and dGPU; the largest is the discrete
                                    # adapter that actually holds the model.
                                    best = max(best or 0, vram)
                    except (FileNotFoundError, OSError):
                        continue
                except OSError:
                    break
    except Exception:
        logger.debug("GPU detection failed", exc_info=True)
    return best


def _get_wmi_gpu_static() -> dict:
    """
    Gets static GPU info via WMI Win32_VideoController.
    Returns GPU name and VRAM total. Works for all vendors.
    WMI /format:csv returns columns in order: Node,AdapterRAM,Name

    Note: WMI AdapterRAM is a UInt32 (max ~4 GB). For >4 GB cards,
    the driver registry fallback in _get_vram_total_from_registry is used.

    If wmic is unavailable, falls back to reading GPU name from registry DriverDesc.

    The result is cached process-wide: GPU identity never changes at runtime,
    and without caching, machines without wmic.exe (removed from Windows 11
    24H2+ by default) would spawn a failing subprocess and log a DEBUG line
    on every telemetry tick.
    """
    global _wmi_static_cache, _wmi_static_cache_at
    if _wmi_static_cache is not None:
        # A failed probe (wmic timeout, WMI service cold) must not disable GPU
        # telemetry for the process lifetime: retry an empty result after a
        # short window. A successful identity is cached forever.
        if _wmi_static_cache or (time.monotonic() - _wmi_static_cache_at) < _WMI_EMPTY_RETRY_S:
            return dict(_wmi_static_cache)
    result = {}
    if shutil.which("wmic"):
        try:
            res = subprocess.run(
                ["wmic", "path", "Win32_VideoController", "get", "Name,AdapterRAM", "/format:csv"],
                capture_output=True, text=True, timeout=3.0
            )
            if res.returncode == 0:
                for line in res.stdout.strip().splitlines():
                    line = line.strip()
                    if not line or "Node" in line:
                        continue
                    parts = [p.strip() for p in line.split(",")]
                    if len(parts) >= 3:
                        name = parts[2]
                        if any(kw in name.upper() for kw in ["AMD", "RADEON", "RX ", "NVIDIA", "GEFORCE", "QUADRO", "INTEL", "ARC"]):
                            result["gpu_name"] = name
                            # Prefer registry key (supports >4 GB, unlike WMI AdapterRAM UInt32)
                            vram_bytes = _get_vram_total_from_registry(name)
                            if vram_bytes is not None:
                                result["vram_total_mb"] = round(vram_bytes / (1024 * 1024), 0)
                            else:
                                vram_str = parts[1]
                                if vram_str.isdigit():
                                    result["vram_total_mb"] = round(int(vram_str) / (1024 * 1024), 0)
                            break
        except Exception as e:
            logger.debug(f"WMI static GPU query failed: {e}")

    # Fallback: if wmic is unavailable, try registry to get GPU name
    if not result.get("gpu_name") and WINREG_AVAILABLE:
        try:
            base_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base_path) as key_handle:
                for i in range(10):
                    try:
                        sub_key_name = winreg.EnumKey(key_handle, i)
                        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f"{base_path}\\{sub_key_name}") as key:
                            driver_desc = winreg.QueryValueEx(key, "DriverDesc")[0]
                            if any(kw in driver_desc.upper() for kw in ["AMD", "RADEON", "RX ", "NVIDIA", "GEFORCE", "QUADRO", "INTEL", "ARC"]):
                                result["gpu_name"] = driver_desc
                                # Get VRAM from registry (supports >4 GB)
                                vram_bytes = winreg.QueryValueEx(key, "HardwareInformation.qwMemorySize")[0]
                                if isinstance(vram_bytes, int) and vram_bytes > 0:
                                    result["vram_total_mb"] = round(vram_bytes / (1024 * 1024), 0)
                                break
                    except (FileNotFoundError, OSError):
                        continue
        except Exception as e:
            logger.debug(f"Registry GPU name fallback failed: {e}")

    _wmi_static_cache = dict(result)
    _wmi_static_cache_at = time.monotonic()
    return result


def _sample_cpu_percent() -> float:
    """Take exactly one non-blocking CPU reading for a telemetry call.

    ``psutil.cpu_percent(interval=None)`` reports utilization since the previous
    call, so two calls microseconds apart average over a near-zero window and
    return 0.0 even on a fully loaded machine. Blocking for a full second to get
    an authoritative figure would stall the API, so instead a 0.0 that lands
    within ``_CPU_REUSE_WINDOW`` of a real non-zero reading reuses that recent
    reading. Values are never invented: only a genuine, very recent sample is
    replayed, and a 0.0 with no recent good sample is returned as-is.
    """
    value = _sanitize_float(psutil.cpu_percent(interval=None))
    now = time.monotonic()
    with _cpu_sample_lock:
        last_value = _last_cpu_sample["value"]
        last_at = _last_cpu_sample["at"]
        if value <= 0.0 and last_value > 0.0 and (now - last_at) <= _CPU_REUSE_WINDOW:
            return last_value
        _last_cpu_sample["value"] = value
        _last_cpu_sample["at"] = now
        return value


def _gather_system_metrics_fresh(cpu_percent: float | None = None) -> dict:
    """Internal: collects fresh system metrics without cache.

    ``cpu_percent`` is sampled once by ``get_system_metrics()`` and passed in
    here so both CPU fields come from the same reading; psutil is not queried
    again (a second immediate call would measure a near-zero interval).
    """
    if cpu_percent is None:
        cpu_percent = _sample_cpu_percent()
    cpu_percent = _sanitize_float(cpu_percent)

    metrics = {
        "cpu_percent": cpu_percent,
        "ram_total_gb": 0.0,
        "ram_used_gb": 0.0,
        "ram_percent": 0.0,
        "gpu_available": False,
        "gpu_name": None,
        "vram_total_mb": 0.0,
        "vram_used_mb": 0.0,
        "vram_percent": 0.0,
        "gpu_temp_c": None,  # None = unavailable (e.g. AMD has no readable temp counter), never 0
        "cpu_load": cpu_percent,
        "gpu_load": 0.0,
    }

    # 1. System RAM (cheap; CPU was already sampled by the caller)
    try:
        vm = psutil.virtual_memory()
        metrics["ram_total_gb"] = round(vm.total / (1024 ** 3), 2)
        metrics["ram_used_gb"] = round(vm.used / (1024 ** 3), 2)
        metrics["ram_percent"] = vm.percent
    except Exception as e:
        logger.error(f"Error gathering CPU/RAM telemetry: {e}")

    # 2. NVIDIA via nvidia-smi (primary NVIDIA source). The driver ships it on
    # every NVIDIA install; when it is missing (or fails) we fall through to
    # the vendor-neutral WMI/typeperf path below, which also covers AMD/Intel.
    if shutil.which("nvidia-smi"):
        try:
            cmd = ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.total,memory.used,temperature.gpu", "--format=json"]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=2.0)
            if res.returncode == 0 and res.stdout.strip():
                info = json.loads(res.stdout.strip())
                gpus = info.get("gpus", [])
                if gpus:
                    gpu = gpus[0]
                    metrics["gpu_available"] = True
                    metrics["gpu_name"] = gpu.get("name", "")
                    metrics["gpu_load"] = float(str(gpu.get("utilization.gpu", "0")).split()[0])
                    metrics["vram_total_mb"] = float(str(gpu.get("memory.total", "0")).split()[0])
                    metrics["vram_used_mb"] = float(str(gpu.get("memory.used", "0")).split()[0])
                    metrics["vram_percent"] = min(round((metrics["vram_used_mb"] / metrics["vram_total_mb"]) * 100, 1), 100.0) if metrics["vram_total_mb"] > 0 else 0.0
                    try:
                        metrics["gpu_temp_c"] = float(str(gpu.get("temperature.gpu", "")).split()[0])
                    except (ValueError, TypeError, IndexError):
                        metrics["gpu_temp_c"] = None
                    return metrics
        except Exception as e:
            logger.debug(f"nvidia-smi query failed: {e}")

    # 3. Fallback: vendor-neutral WMI + typeperf (expensive — cached separately)
    if not metrics["gpu_available"] and platform.system() == "Windows":
        wmi_info = _get_wmi_gpu_static()
        if wmi_info.get("gpu_name"):
            metrics["gpu_available"] = True
            metrics["gpu_name"] = wmi_info["gpu_name"]
            if "vram_total_mb" in wmi_info:
                metrics["vram_total_mb"] = wmi_info["vram_total_mb"]

        if metrics["gpu_available"]:
            counters = _get_gpu_counters_typeperf()
            if "gpu_load" in counters:
                metrics["gpu_load"] = counters["gpu_load"]
            if "vram_used_mb" in counters:
                metrics["vram_used_mb"] = counters["vram_used_mb"]
                if metrics["vram_total_mb"] > 0:
                    metrics["vram_percent"] = min(
                        round((metrics["vram_used_mb"] / metrics["vram_total_mb"]) * 100, 1),
                        100.0
                    )

    # Sanitize all float values to be JSON-compliant (no nan/inf)
    for k, v in metrics.items():
        if isinstance(v, float):
            metrics[k] = _sanitize_float(v)

    return metrics


def _merge_fresh_cpu(metrics: dict, cpu_percent: float) -> dict:
    """Copy a cached snapshot, refreshing CPU (always sampled) and RAM (cheap)."""
    out = dict(metrics)
    out["cpu_percent"] = cpu_percent
    out["cpu_load"] = cpu_percent
    try:
        vm = psutil.virtual_memory()
        out["ram_total_gb"] = _sanitize_float(round(vm.total / (1024 ** 3), 2))
        out["ram_used_gb"] = _sanitize_float(round(vm.used / (1024 ** 3), 2))
        out["ram_percent"] = _sanitize_float(vm.percent)
    except Exception:
        logger.debug("Failed to gather fresh CPU/RAM metrics", exc_info=True)
    return out


def get_system_metrics() -> dict:
    """
    Returns system metrics with a short-lived cache to avoid spawning
    expensive subprocesses (PowerShell, nvidia-smi) on every call.
    CPU and RAM are always fresh (cheap); GPU metrics are cached for TTL seconds.

    CPU is sampled exactly once per call and written to both ``cpu_percent`` and
    ``cpu_load`` on the cache-hit and fresh paths, so the two can never diverge
    (``cpu_load`` used to lag by the full cache TTL on hits).

    On a cold cache only one caller runs the gather; concurrent callers wait for
    its result instead of each spawning the same GPU probes (single-flight).
    """
    global _telemetry_cache
    cpu_percent = _sample_cpu_percent()
    deadline = time.monotonic() + _GATHER_WAIT_TIMEOUT
    while True:
        with _telemetry_cache_lock:
            cached = _telemetry_cache.get("last_result")
            cached_at = _telemetry_cache.get("cached_at", 0)
            hit = dict(cached) if cached and (time.time() - cached_at) < _telemetry_cache_ttl else None
            if hit is None:
                if _gather_in_flight.is_set():
                    _gather_in_flight.clear()
                    owner = True
                else:
                    owner = False
                    wait_event = _gather_in_flight
        if hit is not None:
            return _merge_fresh_cpu(hit, cpu_percent)
        if owner or time.monotonic() >= deadline:
            break
        # Wait for the gathering caller, then re-check the cache. Sliced waits
        # keep a crashed gatherer from wedging pollers past the deadline.
        wait_event.wait(timeout=max(0.05, min(1.0, deadline - time.monotonic())))

    # Gather OUTSIDE the lock: the GPU probe can spawn subprocesses with a
    # multi-second timeout, and every poller would otherwise queue behind it.
    fresh = None
    try:
        fresh = _gather_system_metrics_fresh(cpu_percent=cpu_percent)
    finally:
        if owner:
            # Publish the cache and release waiters in the SAME critical
            # section: setting the event first let a waiter win the lock,
            # still see the expired cache and start a second expensive gather.
            with _telemetry_cache_lock:
                if fresh is not None:
                    cached = _telemetry_cache.get("last_result")
                    cached_at = _telemetry_cache.get("cached_at", 0)
                    # Another caller may have refreshed while we gathered;
                    # never overwrite a newer snapshot with this one.
                    if not (cached and (time.time() - cached_at) < _telemetry_cache_ttl):
                        _telemetry_cache = {"last_result": fresh,
                                            "cached_at": time.time()}
                _gather_in_flight.set()
    with _telemetry_cache_lock:
        cached = _telemetry_cache.get("last_result")
        cached_at = _telemetry_cache.get("cached_at", 0)
        if cached and (time.time() - cached_at) < _telemetry_cache_ttl:
            return _merge_fresh_cpu(dict(cached), cpu_percent)
        return fresh


def get_cached_system_metrics() -> dict:
    """Reuse the shared TTL snapshot without scheduling another gather.

    Read-only consumers (e.g. the run-details telemetry view, which only needs
    GPU name / VRAM total) should call this rather than ``get_system_metrics``:
    if poll() just gathered, this returns that same snapshot instead of
    waiting for the next probe. Falls back to a normal gather on cold start.
    """
    with _telemetry_cache_lock:
        cached = _telemetry_cache.get("last_result")
        if cached is not None:
            return dict(cached)
    return get_system_metrics()
