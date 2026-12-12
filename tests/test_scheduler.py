"""Tests for backend.ops.scheduler: cron parsing, CRUD, ticking and the daemon.

No model calls and no real trigger_run: the DB is the isolated tmp SQLite from
conftest and every trigger path is monkeypatched at ``scheduler._trigger``.
"""

import json
import threading
from datetime import datetime, timedelta, timezone

import pytest

from backend.ops import scheduler as sched

FIXED = datetime(2026, 1, 1, 0, 0)


@pytest.fixture(autouse=True)
def _scheduled_runs_table():
    """Ensure the table exists and holds no rows for each test."""
    import backend.database as dbmod

    model = sched._model()
    engine = dbmod.SessionLocal.kw["bind"]
    model.__table__.create(bind=engine, checkfirst=True)

    def clear():
        with dbmod.get_db() as db:
            db.query(model).delete()
            db.commit()

    clear()
    yield
    clear()


@pytest.fixture(autouse=True)
def _no_scheduler_thread():
    yield
    sched.stop_scheduler(timeout=0.5)


def _make(**overrides):
    args = {
        "name": "nightly",
        "model_name": "local-model",
        "benchmark_name": "HumanEval",
        "params": {"api_url": "http://127.0.0.1:1234/v1", "temperature": 0.2},
        "cron": "0 9 * * *",
        "tz": "UTC",
        "enabled": True,
    }
    args.update(overrides)
    return sched.create_schedule(**args)


def _set_next_run_at(schedule_id, value):
    import backend.database as dbmod

    with dbmod.get_db() as db:
        row = db.query(sched._model()).filter(sched._model().id == schedule_id).first()
        row.next_run_at = value
        db.commit()


# ── validate_cron ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("expr,expected", [
    ("*/15 * * * *", "*/15 * * * *"),
    ("0 9 * * 1-5", "0 9 * * 1-5"),
    ("30 8 * * 0", "30 8 * * 0"),
    ("0 0 1 * *", "0 0 1 * *"),
    ("0  9  *  *  1", "0 9 * * 1"),
    ("5,10,15 2 * * *", "5,10,15 2 * * *"),
    ("*/5 */2 * 1,6 1-5/2", "*/5 */2 * 1,6 1,3,5"),
    ("0 0 29 2 *", "0 0 29 2 *"),  # leap day is reachable
])
def test_validate_cron_accepts(expr, expected):
    assert sched.validate_cron(expr) == expected


@pytest.mark.parametrize("expr", [
    "",
    "* * *",
    "* * * * * *",
    "60 * * * *",
    "0 24 * * *",
    "0 0 0 * *",
    "0 0 * 13 *",
    "0 0 * * 7",
    "abc * * * *",
    "*/0 * * * *",
    "5-3 * * * *",
    "*/ * * * *",
    "1,,2 * * * *",
    "5/2 * * * *",
    "0 0 30 2 *",  # Feb 30 can never happen
    "0 0 31 4 *",  # Apr 31 can never happen
])
def test_validate_cron_rejects(expr):
    with pytest.raises(ValueError):
        sched.validate_cron(expr)


def test_validate_cron_rejects_non_string():
    with pytest.raises(ValueError, match="string"):
        sched.validate_cron(None)


# ── next_fire ─────────────────────────────────────────────────────────────────

def test_next_fire_daily():
    assert sched.next_fire("0 9 * * *", datetime(2026, 1, 1, 10, 0)) == datetime(2026, 1, 2, 9, 0)


def test_next_fire_every_n_minutes_and_strictly_after():
    assert sched.next_fire("*/15 * * * *", datetime(2026, 1, 1, 0, 1)) == datetime(2026, 1, 1, 0, 15)
    assert sched.next_fire("*/15 * * * *", datetime(2026, 1, 1, 0, 15)) == datetime(2026, 1, 1, 0, 30)


def test_next_fire_hourly():
    assert sched.next_fire("0 * * * *", datetime(2026, 1, 1, 10, 30)) == datetime(2026, 1, 1, 11, 0)


def test_next_fire_weekly():
    # 2026-01-01 is a Thursday; the next Sunday is 2026-01-04.
    assert sched.next_fire("30 8 * * 0", datetime(2026, 1, 1, 0, 0)) == datetime(2026, 1, 4, 8, 30)


def test_next_fire_timezone_and_dst():
    ny = "America/New_York"
    # 09:00 EST = 14:00Z
    assert sched.next_fire("0 9 * * *", datetime(2026, 1, 1, 12, 0), ny) == datetime(2026, 1, 1, 14, 0)
    # 2026-03-07 is still EST; 2026-03-08 is EDT (09:00 = 13:00Z).
    assert sched.next_fire("0 9 * * *", datetime(2026, 3, 7, 12, 0), ny) == datetime(2026, 3, 7, 14, 0)
    assert sched.next_fire("0 9 * * *", datetime(2026, 3, 8, 12, 0), ny) == datetime(2026, 3, 8, 13, 0)


def test_next_fire_dst_spring_gap_fires_once_after_gap():
    # 02:30 does not exist on 2026-03-08 in New York; fold=0 maps it to 07:30Z
    # (03:30 EDT), i.e. once at the shifted instant just after the gap.
    got = sched.next_fire("30 2 * * *", datetime(2026, 3, 7, 12, 0), "America/New_York")
    assert got == datetime(2026, 3, 8, 7, 30)


def test_next_fire_dst_fall_back_ambiguous_hour_once():
    ny = "America/New_York"
    # First (EDT) 01:00 on 2026-11-01 maps to 05:00Z.
    assert sched.next_fire("0 1 * * *", datetime(2026, 10, 31, 12, 0), ny) == datetime(2026, 11, 1, 5, 0)
    # After 01:30 EDT, the repeated 01:00 EST is not a second fire.
    assert sched.next_fire("0 1 * * *", datetime(2026, 11, 1, 5, 30), ny) == datetime(2026, 11, 2, 6, 0)


def test_next_fire_rejects_bad_timezone():
    with pytest.raises(ValueError, match="timezone"):
        sched.next_fire("* * * * *", FIXED, "Not/AZone")


# ── describe_cron ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("expr,expected", [
    ("* * * * *", "every minute"),
    ("*/15 * * * *", "every 15 minutes"),
    ("0 * * * *", "every hour"),
    ("0 9 * * *", "daily at 09:00"),
    ("30 8 * * 0", "Sundays at 08:30"),
    ("0 9 * * 1-5", "weekdays at 09:00"),
    ("0 0 1 * *", "monthly on day 1 at 00:00"),
    ("5,10 3 4 5 6", "5,10 3 4 5 6"),  # uncommon shape → raw expression
])
def test_describe_cron(expr, expected):
    assert sched.describe_cron(expr) == expected


# ── CRUD service ──────────────────────────────────────────────────────────────

def test_create_list_get(monkeypatch):
    monkeypatch.setattr(sched, "_utcnow", lambda: FIXED)
    created = _make()
    assert created["id"] > 0
    assert created["name"] == "nightly"
    assert created["cron_description"] == "daily at 09:00"
    assert created["next_run_at"] == "2026-01-01T09:00:00+00:00"
    assert created["last_run_at"] is None
    assert created["run_count"] == 0
    assert created["params"]["api_url"] == "http://127.0.0.1:1234/v1"
    assert sched.get_schedule(created["id"]) == created
    assert [s["id"] for s in sched.list_schedules()] == [created["id"]]


def test_create_rejects_unknown_benchmark(monkeypatch):
    monkeypatch.setattr(sched, "_utcnow", lambda: FIXED)
    with pytest.raises(ValueError, match="Unknown benchmark"):
        _make(benchmark_name="NotARealBenchmark")


def test_create_rejects_non_serializable_params(monkeypatch):
    monkeypatch.setattr(sched, "_utcnow", lambda: FIXED)
    with pytest.raises(ValueError, match="JSON-serializable"):
        _make(params={"bad": object()})


def test_update_schedule(monkeypatch):
    monkeypatch.setattr(sched, "_utcnow", lambda: FIXED)
    sid = _make()["id"]
    updated = sched.update_schedule(
        sid, name="renamed", cron="*/15 * * * *", tz="UTC",
        enabled=False, params={"api_url": "x", "quick_test": True},
        model_name="other-model", benchmark_name="MMLU-Pro",
    )
    assert updated["name"] == "renamed"
    assert updated["enabled"] is False
    assert updated["cron"] == "*/15 * * * *"
    assert updated["next_run_at"] == "2026-01-01T00:15:00+00:00"
    assert updated["params"] == {"api_url": "x", "quick_test": True}
    assert updated["model_name"] == "other-model"
    assert updated["benchmark_name"] == "MMLU-Pro"
    with pytest.raises(ValueError, match="Unknown schedule field"):
        sched.update_schedule(sid, bogus=1)


def test_reenabling_after_missed_slot_is_not_a_catchup(monkeypatch):
    """Re-enable reschedules from now instead of firing the missed slot at once."""
    monkeypatch.setattr(sched, "_utcnow", lambda: FIXED)
    sid = _make(enabled=False)["id"]
    _set_next_run_at(sid, FIXED - timedelta(days=3))  # slot passed while disabled
    now = FIXED + timedelta(days=2)
    monkeypatch.setattr(sched, "_utcnow", lambda: now)

    reenabled = sched.update_schedule(sid, enabled=True)

    assert reenabled["enabled"] is True
    assert datetime.fromisoformat(reenabled["next_run_at"]) > now.replace(tzinfo=timezone.utc)


def test_enabling_with_future_slot_keeps_it(monkeypatch):
    monkeypatch.setattr(sched, "_utcnow", lambda: FIXED)
    sid = _make(enabled=False)["id"]
    future = FIXED + timedelta(hours=5)
    _set_next_run_at(sid, future)

    reenabled = sched.update_schedule(sid, enabled=True)

    assert datetime.fromisoformat(reenabled["next_run_at"]) == future.replace(tzinfo=timezone.utc)


def test_get_update_delete_missing(monkeypatch):
    monkeypatch.setattr(sched, "_utcnow", lambda: FIXED)
    sid = _make()["id"]
    with pytest.raises(sched.ScheduleNotFoundError):
        sched.get_schedule(sid + 999)
    with pytest.raises(sched.ScheduleNotFoundError):
        sched.update_schedule(sid + 999, name="x")
    assert sched.delete_schedule(sid + 999) is False
    assert sched.delete_schedule(sid) is True
    assert sched.list_schedules() == []


# ── secrets contract ──────────────────────────────────────────────────────────

def test_api_key_rejected_on_create(monkeypatch):
    import backend.database as dbmod

    monkeypatch.setattr(sched, "_utcnow", lambda: FIXED)
    with pytest.raises(ValueError, match="api_key"):
        _make(params={"api_url": "x", "api_key": "sk-secret"})
    assert sched.list_schedules() == []
    with dbmod.get_db() as db:
        assert db.query(sched._model()).count() == 0


def test_legacy_api_key_stripped_and_noted_on_read(monkeypatch):
    import backend.database as dbmod

    monkeypatch.setattr(sched, "_utcnow", lambda: FIXED)
    sid = _make()["id"]
    with dbmod.get_db() as db:
        row = db.query(sched._model()).filter(sched._model().id == sid).first()
        row.params_json = json.dumps({"api_url": "x", "api_key": "sk-secret"})
        db.commit()
    got = sched.get_schedule(sid)
    assert got["params"] == {"api_url": "x"}
    assert "locally connected provider" in got["api_key_note"]
    # Reads never persist the stripped value back.
    with dbmod.get_db() as db:
        row = db.query(sched._model()).filter(sched._model().id == sid).first()
        assert "sk-secret" in row.params_json


# ── ticking ───────────────────────────────────────────────────────────────────

def test_tick_fires_due_schedule_exactly_once(monkeypatch):
    monkeypatch.setattr(sched, "_utcnow", lambda: FIXED)
    sid = _make()["id"]
    calls = []

    def fake_trigger(row, params):
        calls.append((row.id, params))
        row.last_run_id = 77
        row.last_status = "triggered"
        return {"run_id": 77, "message": "started", "status": "triggered"}

    monkeypatch.setattr(sched, "_trigger", fake_trigger)
    now = datetime(2026, 1, 2, 9, 0, 30)
    assert sched.tick_schedules(now) == [sid]
    assert len(calls) == 1
    assert calls[0][0] == sid
    assert calls[0][1]["api_url"] == "http://127.0.0.1:1234/v1"

    result = sched.get_schedule(sid)
    assert result["last_run_at"] == now.replace(tzinfo=timezone.utc).isoformat()
    assert result["last_run_id"] == 77
    assert result["last_status"] == "triggered"
    assert result["run_count"] == 1
    assert result["next_run_at"] == "2026-01-03T09:00:00+00:00"
    assert sched.tick_schedules(now) == []
    assert len(calls) == 1


def test_tick_skips_disabled_and_catches_up_only_once(monkeypatch):
    monkeypatch.setattr(sched, "_utcnow", lambda: FIXED)
    off = _make(name="off", enabled=False)["id"]
    on = _make(name="on", cron="* * * * *")["id"]
    _set_next_run_at(off, FIXED)
    _set_next_run_at(on, FIXED)
    seen = []
    monkeypatch.setattr(sched, "_trigger", lambda row, params: seen.append(row.id) or {
        "run_id": None, "message": "queued", "status": "queued"
    })

    now = datetime(2026, 1, 3, 0, 0)
    assert sched.tick_schedules(now) == [on]
    assert seen == [on]
    assert sched.get_schedule(off)["run_count"] == 0
    after = sched.get_schedule(on)
    assert after["run_count"] == 1
    assert datetime.fromisoformat(after["next_run_at"]) == datetime(2026, 1, 3, 0, 1, tzinfo=timezone.utc)
    assert sched.tick_schedules(now) == []
    assert seen == [on]


def test_tick_trigger_exception_never_escapes(monkeypatch):
    monkeypatch.setattr(sched, "_utcnow", lambda: FIXED)
    sid = _make()["id"]

    def boom(row, params):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(sched, "_trigger", boom)
    assert sched.tick_schedules(datetime(2026, 1, 2, 9, 0)) == [sid]
    assert sched.get_schedule(sid)["last_status"] == "error: trigger failed"


def test_run_now_bypasses_cron(monkeypatch):
    monkeypatch.setattr(sched, "_utcnow", lambda: FIXED)
    sid = _make()["id"]
    seen = []

    def fake_trigger(row, params):
        seen.append(params)
        row.last_run_id = 5
        row.last_status = "triggered"
        return {"run_id": 5, "message": "started", "status": "triggered"}

    monkeypatch.setattr(sched, "_trigger", fake_trigger)
    assert sched.run_schedule_now(sid) == {
        "schedule_id": sid, "run_id": 5, "message": "started"
    }
    row = sched.get_schedule(sid)
    assert row["last_run_id"] == 5
    assert row["run_count"] == 0  # manual run does not consume a cron slot
    assert row["next_run_at"] == "2026-01-01T09:00:00+00:00"
    assert seen[0]["temperature"] == 0.2


# ── daemon lifecycle ──────────────────────────────────────────────────────────

def test_start_stop_is_idempotent_and_prompt(monkeypatch):
    monkeypatch.setattr(sched, "SCHEDULER_TICK_S", 60)
    ticked = threading.Event()
    monkeypatch.setattr(sched, "tick_schedules", lambda now=None: ticked.set())

    sched.start_scheduler()
    thread = sched._thread
    assert thread is not None
    assert thread.name == "benchmax-scheduler"
    assert thread.daemon is True
    sched.start_scheduler()
    assert sched._thread is thread
    assert ticked.wait(0.5)

    sched.stop_scheduler(timeout=0.5)
    assert not thread.is_alive()
    assert sched._thread is None
    sched.stop_scheduler()  # safe when already stopped


def test_scheduler_loop_survives_tick_failure(monkeypatch):
    calls = []
    restarted = threading.Event()

    def flaky(now=None):
        calls.append(1)
        if len(calls) >= 2:
            restarted.set()
        raise RuntimeError("bad tick")

    monkeypatch.setattr(sched, "tick_schedules", flaky)
    monkeypatch.setattr(sched, "SCHEDULER_TICK_S", 0.01)
    sched.start_scheduler()
    thread = sched._thread
    try:
        assert restarted.wait(0.5)
        assert thread.is_alive()
    finally:
        sched.stop_scheduler(timeout=0.5)
    assert not thread.is_alive()
