"""Focused regressions for the HTTP pool lifecycle and the hot repetition path.

The detector helpers were optimized with cheap upper-bound guards; these tests
pin that the *decisions* are identical to the original algorithms, and that a
client reused across fresh event loops closes every pool it created.
"""
import asyncio
import contextlib
import random
from difflib import SequenceMatcher
from types import SimpleNamespace
from unittest.mock import patch

from backend.lm_studio.client import LMStudioClient


# ── pool lifecycle ───────────────────────────────────────────────────


def test_all_created_clients_closed_across_two_fresh_loops():
    c = LMStudioClient()

    async def first_loop():
        first = c._get_client()
        await asyncio.sleep(0)
        return first

    first = asyncio.run(first_loop())
    assert first is not None and not first.is_closed

    async def second_loop():
        second = c._get_client()
        # The stale pool is closed by a task scheduled on this (running) loop.
        for _ in range(8):
            await asyncio.sleep(0)
        await c.aclose()
        return second

    second = asyncio.run(second_loop())
    assert second is not first
    assert first.is_closed, "stale pool from the first loop must be closed"
    assert second.is_closed, "aclose() must close the pool of the current loop"
    assert len(c._all_clients) == 2
    assert all(client.is_closed for client, _loop in c._all_clients)


def test_stale_client_closed_without_explicit_aclose():
    """The production leak: _run_async never calls aclose for some calls."""
    c = LMStudioClient()

    async def loop_one():
        return c._get_client()

    old = asyncio.run(loop_one())

    async def loop_two():
        fresh = c._get_client()
        for _ in range(8):
            await asyncio.sleep(0)
        return fresh

    new = asyncio.run(loop_two())
    assert new is not old and old.is_closed


# ── optimized detector helpers: reference implementations ──────────


def _old_similar(a, b, threshold):
    return SequenceMatcher(None, a, b, autojunk=False).ratio() >= threshold


def _old_shingle_repeat(norm_words, size=8):
    if len(norm_words) < size * 5:
        return False
    counts = {}
    for i in range(len(norm_words) - size + 1):
        key = tuple(norm_words[i:i + size])
        counts[key] = counts.get(key, 0) + 1
        if counts[key] >= 5:
            return True
    return False


def _old_period_repeat(work, threshold=0.95):
    n = len(work)
    if n < 900:
        return False
    upper = min(800, n // 3)
    for p in range(upper, 299, -20):
        b3, b2, b1 = work[n - p:n], work[n - 2 * p:n - p], work[n - 3 * p:n - 2 * p]
        if len(b1) < p or not b3.strip():
            continue
        if (_old_similar(b3, b2, threshold) and _old_similar(b3, b1, threshold)):
            return True
    return False


def test_ratio_guard_never_changes_decision():
    rnd = random.Random(101)
    alphabet = "abcdefghij 0123456789{}[]\n"
    for _ in range(300):
        a = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(1, 900)))
        b = list(a)
        for _ in range(rnd.randint(0, 12)):
            if b:
                pos = rnd.randrange(len(b))
                b[pos] = rnd.choice(alphabet)
        b = "".join(b)
        for threshold in (0.8, 0.95, 1.0):
            assert LMStudioClient._similar(a, b, threshold) == _old_similar(a, b, threshold)


def test_shingle_and_period_helpers_match_reference():
    rnd = random.Random(202)
    alphabet = "abcdef 0123\n{}"
    c = LMStudioClient()
    for _ in range(150):
        text = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 1200)))
        assert LMStudioClient._shingle_repeat(text.split()) == _old_shingle_repeat(text.split())
        assert c._period_repeat(text) == _old_period_repeat(text)
    # Explicit looping cases (the random strings above rarely trigger P/D).
    # P tests periods in [300, 800] chars, so use a ~400-char block.
    block = ("repeat this exact block of content over and over again without end " * 6)[:400]
    text = block * 3
    assert c._period_repeat(text) == _old_period_repeat(text) is True
    words = ("word " + block).split() * 6
    assert LMStudioClient._shingle_repeat(words) == _old_shingle_repeat(words) is True


def test_full_detector_decisions_unchanged_on_stream_slices():
    """Feed identical deltas to the optimized client and a reference client."""
    rnd = random.Random(303)
    phrase = "the careful reviewer checks every single entry before approving it "
    streams = [
        phrase * 12,
        ("\n".join(f"Step {i}: try candidate {i} at position {i * 3}" for i in range(40)) + "\n") * 2,
        '{"city": "Paris", "date": "2026-11-26", "passengers": 2}, ' * 12,
        "".join(rnd.choice("abc XYZ 123\n") for _ in range(3000)),
        "".join(f"unique{i}payload{i} " for i in range(250)),
    ]
    for stream in streams:
        live = LMStudioClient()
        reference = LMStudioClient()
        reference._similar = _old_similar
        reference._shingle_repeat = _old_shingle_repeat
        reference._period_repeat = lambda work: _old_period_repeat(work, reference._rep_sim_threshold)
        for phase in ("reasoning", "content", "tool"):
            pos = 0
            while pos < len(stream):
                size = rnd.choice((1, 7, 20, 137, 500))
                chunk = stream[pos:pos + size]
                pos += size
                live._ingest_rep_text(chunk, phase)
                reference._ingest_rep_text(chunk, phase)
                assert live._repetition_detected == reference._repetition_detected
                assert live._rep_trigger == reference._rep_trigger
                assert live._rep_consecutive == reference._rep_consecutive
                if live._repetition_detected:
                    break


# ── telemetry flush retry / bounded retention ──────────────────────


def _drive_flush(monkeypatch, *, ticks, fail_all=False):
    from backend.telemetry import run_sampler

    attempts = []
    committed = []

    class FakeDB:
        def add_all(self, objs):
            attempts.append(len(objs))

        def commit(self):
            if fail_all or len(attempts) <= 2:
                raise RuntimeError("database is locked")
            committed.append(attempts[-1])

    @contextlib.contextmanager
    def fake_get_db():
        yield FakeDB()

    class Event:
        def __init__(self):
            self.stopped = False
            self.waits = 0

        def is_set(self):
            return self.stopped

        def set(self):
            self.stopped = True

        def wait(self, timeout=None):
            self.waits += 1
            if self.waits >= ticks:
                self.stopped = True
            return self.stopped

    clock = [1000.0]

    def monotonic():
        clock[0] += 5.0
        return clock[0]

    metrics = {"cpu_percent": 12.0, "ram_used_gb": 2.0, "ram_percent": 30.0,
               "gpu_load": 10.0, "gpu_temp_c": None, "vram_used_mb": 100.0, "vram_percent": 5.0}
    monkeypatch.setattr(run_sampler, "FLUSH_EVERY", 1)
    with patch("backend.database.get_db", fake_get_db), \
         patch("backend.telemetry.monitor.get_system_metrics", return_value=metrics), \
         patch.object(run_sampler, "time", SimpleNamespace(monotonic=monotonic)):
        run_sampler._run_sampler(987654, Event())
    return attempts, committed


def test_flush_retries_once_and_retains_rows(monkeypatch):
    """Two initial commit failures are retried; no sample rows are lost."""
    attempts, committed = _drive_flush(monkeypatch, ticks=5)
    # Iteration 1: fail + retry-fail (retained); iteration 2: retained + new
    # row commits; iterations 3/4 commit normally; final flush is empty.
    assert sum(committed) == 4
    assert 2 in attempts, "the retained row must be included in a later batch"


def test_flush_retention_is_bounded(monkeypatch):
    from backend.telemetry import run_sampler
    attempts, committed = _drive_flush(monkeypatch, ticks=12, fail_all=True)
    assert not committed
    cap = run_sampler.FLUSH_EVERY * run_sampler.MAX_RETAINED_BATCHES
    assert attempts and max(attempts) <= cap
    assert max(attempts) >= run_sampler.FLUSH_EVERY  # rows were actually retried
