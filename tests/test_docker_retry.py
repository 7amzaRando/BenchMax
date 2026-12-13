"""Unit tests for the mid-run Docker-loss retry (no Docker required).

The probe and sleeper are injected, so these tests pin the schedule,
recovery, exhaustion/cool-down and halt behavior deterministically.
"""

import threading

import pytest

from backend.ops import state
from backend.sandbox import docker_executor as de


@pytest.fixture(autouse=True)
def _clear_cooldown():
    with de._docker_down_lock:
        de._docker_down_until = 0.0
    yield
    with de._docker_down_lock:
        de._docker_down_until = 0.0


def _run_wait(probes, schedule=(5, 10), stop=None, on_wait=None):
    """Drive wait_for_docker with a scripted probe sequence (True/False)."""
    seq = list(probes)
    sleeps = []

    def probe():
        return seq.pop(0) if seq else False

    ok = de.wait_for_docker(schedule=schedule, stop_check=stop,
                            on_wait=on_wait, probe=probe,
                            sleep=sleeps.append)
    return ok, sleeps


def test_recovers_on_first_probe():
    ok, sleeps = _run_wait([True])
    assert ok is True
    assert sleeps == []


def test_recovers_after_retries():
    ok, sleeps = _run_wait([False, False, True], schedule=(5, 10))
    # probe fails -> sleep 5 -> probe fails -> sleep 10 -> probe succeeds
    assert ok is True
    assert sum(sleeps) == pytest.approx(15)


def test_exhausted_arms_shared_cooldown():
    ok, _ = _run_wait([False, False, False], schedule=(5, 10))
    assert ok is False
    assert de.docker_cooldown_remaining() > 0
    # The next Docker-only benchmark in the batch returns immediately.
    ok2, sleeps2 = _run_wait([True], schedule=(5,))
    assert ok2 is False
    assert sleeps2 == []


def test_halt_interrupts_wait():
    ev = threading.Event()
    ev.set()
    ok, sleeps = _run_wait([False, False], schedule=(5, 10), stop=ev.is_set)
    assert ok is False
    assert sleeps == []


def test_on_wait_reports_attempts():
    seen = []
    _run_wait([False, True], schedule=(5,),
              on_wait=lambda attempt, total, delay: seen.append((attempt, total, delay)))
    assert seen == [(1, 1, 5)]


def test_docker_wait_state_roundtrip():
    state.set_docker_wait(7, 2, 8, 30)
    entry = state.get_docker_wait(7)
    assert entry is not None
    assert entry["retry"] == 2
    assert entry["max_retries"] == 8
    assert entry["next_in_s"] == 30
    assert "retry 2/8" in entry["message"]
    state.clear_docker_wait(7)
    assert state.get_docker_wait(7) is None
