"""Cron-like scheduled benchmark runs (service layer).

Pure stdlib cron parsing plus a small daemon thread that polls due schedules
and triggers real runs through ``backend.ops.lifecycle.trigger_run``.

Secrets contract
----------------
``api_url`` is stored in ``params_json`` (it is a local endpoint, not a
secret). ``api_key`` is **never** written to the database: passing a non-empty
``api_key`` in ``params`` is rejected with ``ValueError`` so callers rely on
the locally connected provider / stored connection instead. If a legacy row
already contains one, reads strip it from the returned ``params`` and set
``api_key_note``. ``_trigger`` always passes ``api_key=""``.

Timezone / DST contract
-----------------------
Cron fields are matched against **local wall time** in the schedule's ``tz``
(via :class:`zoneinfo.ZoneInfo`); ``next_fire`` returns a **naive UTC** datetime.
During a DST fall-back the repeated wall-clock hour uses ``fold=0`` (the first
occurrence), so that hour fires once. Nonexistent local times in a spring
forward gap are also interpreted with ``fold=0``, which maps them to the
shifted instant just after the gap (they fire once). The look-ahead is bounded
by ``MAX_LOOKAHEAD_DAYS`` (4 years, so Feb 29 schedules are reachable).

Scheduling semantics
--------------------
- **Enabling is not a catch-up.** If a schedule was disabled while its slot
  passed, re-enabling recomputes ``next_run_at`` from now instead of firing
  once immediately.
- **Manual runs are extra.** ``run_schedule_now`` deliberately does not
  consume the next cron slot: a manual run just before the cron time produces
  both runs. ``run_count`` only counts cron-triggered runs.
- A long downtime never produces a catch-up storm: each tick fires a due row
  at most once and reschedules from the current time.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import logging
import re
import threading
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend.config import BENCHMARKS
from backend.database import get_db
from backend.ops.errors import ScheduleNotFoundError  # single source: maps to 404

logger = logging.getLogger(__name__)

SCHEDULER_TICK_S = 15
MAX_LOOKAHEAD_DAYS = 366 * 4  # bounded, but long enough for Feb 29 schedules

API_KEY_NOTE = (
    "api_key is not stored for scheduled runs; relying on the locally "
    "connected provider / stored connection instead."
)

# (minute, hour, day-of-month, month, day-of-week) — dow 0=Sunday, 6=Saturday.
_FIELD_SPECS = (
    (0, 59, "minute"),
    (0, 23, "hour"),
    (1, 31, "day-of-month"),
    (1, 12, "month"),
    (0, 6, "day-of-week"),
)
_DAY_NAMES = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
_INT_RE = re.compile(r"^[0-9]+$")

_UPDATABLE = frozenset({
    "name", "cron", "tz", "enabled", "params", "model_name", "benchmark_name",
})


# ── Cron parsing ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class _ParsedCron:
    minutes: frozenset[int]
    hours: frozenset[int]
    dom: frozenset[int]
    months: frozenset[int]
    dow: frozenset[int]
    dom_any: bool
    dow_any: bool
    normalized: str


def _parse_field(text: str, lo: int, hi: int, name: str) -> frozenset[int]:
    """Parse one crontab field: ``*``, ``*/N``, ``a``, ``a,b``, ``a-b``, ``a-b/N``."""
    if not text:
        raise ValueError(f"empty {name} field in cron expression")
    values: set[int] = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"empty {name} list item in cron expression")
        base, sep, step_text = part.partition("/")
        if sep:
            if not _INT_RE.match(step_text):
                raise ValueError(f"invalid step '{step_text}' in {name} field")
            step = int(step_text)
            if step < 1:
                raise ValueError(f"step must be >= 1 in {name} field (got {step_text})")
        else:
            step = 1
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            lo_text, _, hi_text = base.partition("-")
            if not (_INT_RE.match(lo_text) and _INT_RE.match(hi_text)):
                raise ValueError(f"invalid range '{base}' in {name} field")
            start, end = int(lo_text), int(hi_text)
            if start > end:
                raise ValueError(f"reversed range '{base}' in {name} field")
        else:
            # ``a/N`` is intentionally not part of the supported subset.
            if sep:
                raise ValueError(f"step requires '*' or a range in {name} field (got '{part}')")
            if not _INT_RE.match(base):
                raise ValueError(f"invalid value '{base}' in {name} field")
            start = end = int(base)
        if start < lo or end > hi:
            raise ValueError(f"{name} value out of range {lo}-{hi}: '{base}'")
        values.update(range(start, end + 1, step))
    if not values:
        raise ValueError(f"empty {name} field in cron expression")
    return frozenset(values)


def _render_field(values: frozenset[int], lo: int, hi: int) -> str:
    """Render a parsed field in compact canonical form."""
    if values == frozenset(range(lo, hi + 1)):
        return "*"
    seq = sorted(values)
    if len(seq) > 1:
        step = seq[1] - seq[0]
        if (step > 0 and seq[0] == lo and seq[-1] + step > hi
                and all(seq[i + 1] - seq[i] == step for i in range(len(seq) - 1))):
            # A full "*/N" sequence starts at lo, advances by a constant step
            # and cannot accommodate one more step within the field range.
            return f"*/{step}"
    parts: list[str] = []
    i = 0
    while i < len(seq):
        j = i
        while j + 1 < len(seq) and seq[j + 1] == seq[j] + 1:
            j += 1
        parts.append(f"{seq[i]}-{seq[j]}" if j > i else str(seq[i]))
        i = j + 1
    return ",".join(parts)


def _day_matches(parsed: _ParsedCron, day: date) -> bool:
    """Standard crontab day rule: two restricted fields are OR-ed."""
    dom_hit = day.day in parsed.dom
    cron_dow = (day.weekday() + 1) % 7  # Python Mon=0 .. Sun=6 → cron Sun=0
    dow_hit = cron_dow in parsed.dow
    if parsed.dom_any and parsed.dow_any:
        return True
    if parsed.dom_any:
        return dow_hit
    if parsed.dow_any:
        return dom_hit
    return dom_hit or dow_hit


def _parse_cron(expr: str) -> _ParsedCron:
    """Validate and parse a 5-field crontab expression (stdlib only)."""
    if not isinstance(expr, str):
        raise ValueError("cron expression must be a string")
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError(
            f"cron expression must have 5 fields (minute hour dom month dow); got {len(fields)}: {expr!r}"
        )
    sets = [
        _parse_field(fields[i], *_FIELD_SPECS[i][:2], _FIELD_SPECS[i][2])
        for i in range(5)
    ]
    parsed = _ParsedCron(
        minutes=sets[0], hours=sets[1], dom=sets[2], months=sets[3], dow=sets[4],
        dom_any=sets[2] == frozenset(range(1, 32)),
        dow_any=sets[4] == frozenset(range(0, 7)),
        normalized=" ".join(
            _render_field(sets[i], *_FIELD_SPECS[i][:2]) for i in range(5)
        ),
    )
    # Reject expressions that can never match a real calendar date (Feb 30,
    # Apr 31, …). A 4-year window always includes a leap year.
    for year in range(2020, 2024):
        for month in parsed.months:
            last_day = calendar.monthrange(year, month)[1]
            for day_no in range(1, last_day + 1):
                if _day_matches(parsed, date(year, month, day_no)):
                    return parsed
    raise ValueError(f"cron expression can never fire (impossible date): {expr!r}")


def validate_cron(expr: str) -> str:
    """Validate a 5-field crontab expression and return its normalized form.

    Supported subset: ``*``, ``*/N``, comma lists, ranges ``a-b`` and stepped
    ranges ``a-b/N``. Ranges must be ascending; values must be in range
    (minute 0-59, hour 0-23, dom 1-31, month 1-12, dow 0-6 with 0=Sunday).
    Expressions with no possible calendar date are rejected.
    """
    return _parse_cron(expr).normalized


def _validated_tz(tz_name: str) -> str:
    if not isinstance(tz_name, str) or not tz_name.strip():
        raise ValueError("timezone must be a non-empty IANA name (e.g. 'UTC')")
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, KeyError, ValueError, OSError) as exc:
        raise ValueError(f"Unknown timezone: {tz_name!r}") from exc
    return tz_name


def _as_naive_utc(value: datetime) -> datetime:
    if not isinstance(value, datetime):
        raise ValueError("'after' must be a datetime")
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _first_of_next_month(value: datetime) -> datetime:
    if value.month == 12:
        return value.replace(year=value.year + 1, month=1, day=1, hour=0, minute=0)
    return value.replace(month=value.month + 1, day=1, hour=0, minute=0)


def next_fire(expr: str, after: datetime, tz_name: str = "UTC") -> datetime:
    """Return the next naive UTC fire time strictly after ``after``.

    ``after`` is naive UTC (aware values are converted). Cron fields are
    matched in ``tz_name`` local wall time with efficient month/day/hour
    jumps; DST is resolved through zoneinfo (see module docstring). Raises
    ``ValueError`` for an invalid expression/timezone or if no fire exists
    within ``MAX_LOOKAHEAD_DAYS``.
    """
    parsed = _parse_cron(expr)
    tz = ZoneInfo(_validated_tz(tz_name))
    base = _as_naive_utc(after)
    local = base.replace(tzinfo=timezone.utc).astimezone(tz)
    candidate = local.replace(second=0, microsecond=0) + timedelta(minutes=1)
    horizon = local + timedelta(days=MAX_LOOKAHEAD_DAYS)
    while candidate <= horizon:
        if candidate.month not in parsed.months:
            candidate = _first_of_next_month(candidate)
            continue
        if not _day_matches(parsed, candidate.date()):
            candidate = (candidate + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if candidate.hour not in parsed.hours:
            candidate = (candidate + timedelta(hours=1)).replace(minute=0)
            continue
        if candidate.minute not in parsed.minutes:
            later = [m for m in parsed.minutes if m > candidate.minute]
            if later:
                candidate = candidate.replace(minute=min(later))
            else:
                candidate = (candidate + timedelta(hours=1)).replace(minute=0)
            continue
        fire_utc = candidate.replace(tzinfo=tz, fold=0).astimezone(timezone.utc).replace(tzinfo=None)
        if fire_utc > base:
            return fire_utc
        candidate += timedelta(minutes=1)
    raise ValueError(
        f"no matching time within {MAX_LOOKAHEAD_DAYS} days for cron {expr!r}"
    )


def _single(values: frozenset[int]) -> Optional[int]:
    return next(iter(values)) if len(values) == 1 else None


def describe_cron(expr: str) -> str:
    """Plain-English description for the UI; falls back to the raw expression."""
    try:
        parsed = _parse_cron(expr)
    except Exception:
        # A corrupt stored row must not turn the schedules list into a 500.
        return f"custom: {expr}"
    minute = _single(parsed.minutes)
    hour = _single(parsed.hours)
    full_day = parsed.dom_any and parsed.dow_any
    full_month = parsed.months == frozenset(range(1, 13))
    every_minute = parsed.minutes == frozenset(range(0, 60))
    every_hour = parsed.hours == frozenset(range(0, 24))
    norm = parsed.normalized

    parts = norm.split()
    if parts[1:] == ["*", "*", "*", "*"] and parts[0].startswith("*/"):
        step = int(parts[0][2:])
        return "every minute" if step == 1 else f"every {step} minutes"
    if every_minute and every_hour and full_day and full_month:
        return "every minute"
    if every_hour and full_day and full_month and minute is not None:
        return "every hour" if minute == 0 else f"every hour at minute {minute:02d}"

    when = ""
    if minute is not None and hour is not None:
        when = f" at {hour:02d}:{minute:02d}"

    if when and full_day and full_month:
        return "daily" + when
    if when and parsed.dom_any and full_month and not parsed.dow_any:
        if parsed.dow == frozenset(range(1, 6)):
            return "weekdays" + when
        if parsed.dow == frozenset({0, 6}):
            return "weekends" + when
        if len(parsed.dow) == 1:
            return _DAY_NAMES[next(iter(parsed.dow))] + "s" + when
        return "on " + ", ".join(_DAY_NAMES[d] for d in sorted(parsed.dow)) + when
    if when and parsed.dow_any and full_month and len(parsed.dom) == 1:
        return f"monthly on day {next(iter(parsed.dom))}" + when
    return norm


# ── Service helpers ───────────────────────────────────────────────────────────

def _utcnow() -> datetime:
    """Naive UTC clock (SQLite DateTime columns are naive)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _model():
    """Import the ORM model lazily so importing this module never depends on
    database.py's migration state."""
    from backend.database import ScheduledRun
    return ScheduledRun


def _benchmark_names() -> set[str]:
    return {entry[1] for entry in BENCHMARKS}


def _validated_benchmark(name: str) -> str:
    if not isinstance(name, str) or name not in _benchmark_names():
        raise ValueError(f"Unknown benchmark: {name!r}")
    return name


def _validate_params(params: dict) -> dict:
    """Validate JSON-serializability and reject persisted secrets."""
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError("params must be a dict")
    if "api_key" in params:
        raise ValueError(
            "api_key must not be stored for scheduled runs; rely on the "
            "locally connected provider / stored connection instead"
        )
    if params.get("api_url"):
        # Scheduled runs are the one start path that does not pass through the
        # REST layer's provider-URL guard; apply the same SSRF validation here
        # (and again at trigger time, for rows saved before this check).
        from backend.ops.datasets import resolve_api_url  # lazy: ops import cycle
        try:
            resolve_api_url(str(params["api_url"]))  # validate only; keep the stored value
        except ValueError as exc:
            raise ValueError(f"api_url is not an allowed provider URL: {exc}") from exc
    try:
        json.dumps(params, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"params must be JSON-serializable: {exc}") from exc
    return dict(params)


def _read_params(row) -> dict:
    try:
        parsed = json.loads(row.params_json) if row.params_json else {}
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        logger.warning("Failed to parse scheduled-run params_json (id=%s)", row.id)
        return {}


def _public_dict(row) -> dict:
    params = _read_params(row)
    note = None
    if "api_key" in params:  # legacy rows only — never written by this module
        params = {k: v for k, v in params.items() if k != "api_key"}
        note = API_KEY_NOTE

    def iso(value):
        # Stored datetimes are naive UTC. Tag them with the offset so browsers
        # (new Date(...)) don't reinterpret them as local time.
        return value.replace(tzinfo=timezone.utc).isoformat() if value is not None else None

    return {
        "id": row.id,
        "name": row.name,
        "model_name": row.model_name,
        "benchmark_name": row.benchmark_name,
        "cron": row.cron,
        "cron_description": describe_cron(row.cron),
        "tz": row.tz,
        "enabled": bool(row.enabled),
        "next_run_at": iso(row.next_run_at),
        "last_run_at": iso(row.last_run_at),
        "last_run_id": row.last_run_id,
        "last_status": row.last_status,
        "run_count": row.run_count or 0,
        "created_at": iso(row.created_at),
        "updated_at": iso(row.updated_at),
        "params": params,
        "api_key_note": note,
    }


def _get_row(db, schedule_id: int):
    model = _model()
    row = db.query(model).filter(model.id == schedule_id).first()
    if row is None:
        raise ScheduleNotFoundError(schedule_id)
    return row


# ── CRUD service ──────────────────────────────────────────────────────────────

def create_schedule(*, name: str | None, model_name: str, benchmark_name: str,
                    params: dict, cron: str, tz: str = "UTC",
                    enabled: bool = True) -> dict:
    """Create one schedule, computing its first fire from the current time."""
    normalized = validate_cron(cron)
    tz_name = _validated_tz(tz)
    benchmark = _validated_benchmark(benchmark_name)
    clean = _validate_params(params)
    next_at = next_fire(normalized, _utcnow(), tz_name)
    model = _model()
    with get_db() as db:
        row = model(
            name=name,
            model_name=model_name,
            benchmark_name=benchmark,
            params_json=json.dumps(clean),
            cron=normalized,
            tz=tz_name,
            enabled=bool(enabled),
            next_run_at=next_at,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return _public_dict(row)


def list_schedules() -> list[dict]:
    """All schedules in id order, in the public shape."""
    model = _model()
    with get_db() as db:
        rows = db.query(model).order_by(model.id).all()
        return [_public_dict(row) for row in rows]


def get_schedule(schedule_id: int) -> dict:
    """One schedule by id; raises ScheduleNotFoundError when missing."""
    with get_db() as db:
        return _public_dict(_get_row(db, schedule_id))


def update_schedule(schedule_id: int, **changes) -> dict:
    """Patch allowed fields. Recomputes ``next_run_at`` on cron/tz changes.

    Re-enabling a schedule that missed its slot while disabled is not a
    catch-up: ``next_run_at`` is recomputed from now (see module docstring).
    """
    unknown = set(changes) - _UPDATABLE
    if unknown:
        raise ValueError(f"Unknown schedule field(s): {', '.join(sorted(unknown))}")
    with get_db() as db:
        row = _get_row(db, schedule_id)
        was_enabled = bool(row.enabled)
        for key, value in changes.items():
            if key == "cron":
                value = validate_cron(value)
            elif key == "tz":
                value = _validated_tz(value)
            elif key == "benchmark_name":
                value = _validated_benchmark(value)
            elif key == "params":
                key = "params_json"
                value = json.dumps(_validate_params(value))
            elif key == "enabled":
                value = bool(value)
            elif key == "name" and value is not None and not isinstance(value, str):
                raise ValueError("name must be a string or None")
            elif key == "model_name" and (not isinstance(value, str) or not value):
                raise ValueError("model_name must be a non-empty string")
            setattr(row, key, value)
        if "cron" in changes or "tz" in changes:
            row.next_run_at = next_fire(row.cron, _utcnow(), row.tz)
        elif (changes.get("enabled") and not was_enabled
              and (row.next_run_at is None or row.next_run_at <= _utcnow())):
            # Re-enabling after the slot passed: no catch-up fire.
            row.next_run_at = next_fire(row.cron, _utcnow(), row.tz)
        db.commit()
        db.refresh(row)
        return _public_dict(row)


def delete_schedule(schedule_id: int) -> bool:
    """Delete one schedule; True when a row was removed."""
    with get_db() as db:
        row = db.query(_model()).filter(_model().id == schedule_id).first()
        if row is None:
            return False
        db.delete(row)
        db.commit()
        return True


# ── Triggering ────────────────────────────────────────────────────────────────

def _trigger(schedule, params: dict) -> dict:
    """Trigger one run for an ORM schedule row.

    Lazily imports ``trigger_run`` (avoids an ops import cycle) and writes the
    trigger outcome onto ``schedule``; the caller owns the commit. Exceptions
    are swallowed and recorded as ``last_status = 'error: …'`` so a tick can
    never kill the daemon thread. A ``None`` run id still means the run was
    accepted into the FIFO run queue; it is recorded as ``"queued"``.
    """
    from backend.ops.lifecycle import trigger_run  # lazy: lifecycle → ops modules

    try:
        api_url = params.get("api_url", "") or ""
        if api_url:
            # Re-validate at trigger time too: rows saved before the create-time
            # check (or edited in the DB) must never reach the network unguarded.
            from backend.ops.datasets import resolve_api_url
            api_url = resolve_api_url(api_url)
        run_id, message = trigger_run(
            selected_model=schedule.model_name,
            benchmark_name=schedule.benchmark_name,
            api_url=api_url,
            api_key="",  # never read from / written to the DB
            temp=params.get("temperature", 0.0),
            max_tokens=params.get("max_completion_tokens", 2048),
            sys_prompt=params.get("system_prompt", ""),
            quick_test=bool(params.get("quick_test", False)),
            disable_rep_detection=bool(params.get("disable_repetition_detection", False)),
            context_length=params.get("context_length"),
            stream_timeout=params.get("stream_timeout"),
            stream_retries=params.get("stream_retries"),
            pause_on_no_answer=params.get("pause_on_no_answer"),
            notes=params.get("notes", ""),
        )
    except Exception as exc:  # never let a provider/run error kill the tick
        schedule.last_status = f"error: {exc}"
        logger.exception("Scheduled run trigger failed (schedule %s)", schedule.id)
        return {"run_id": None, "message": str(exc), "status": schedule.last_status}

    if run_id is None:
        # trigger_run returns None only on failure (unknown benchmark or an
        # exception) — a queued run still returns its id.
        schedule.last_status = f"error: {message}"
        logger.warning("Scheduled run %s failed to start: %s", schedule.id, message)
    else:
        schedule.last_run_id = run_id
        schedule.last_status = "triggered"
        logger.info("Scheduled run %s triggered run %s", schedule.id, run_id)
    return {"run_id": run_id, "message": message, "status": schedule.last_status}


def run_schedule_now(schedule_id: int) -> dict:
    """Trigger one schedule immediately (bypassing cron) via ``_trigger``.

    A manual run is an extra run: it does not consume the next cron slot or
    bump ``run_count`` (see the module docstring's scheduling semantics).
    """
    with get_db() as db:
        row = _get_row(db, schedule_id)
        result = _trigger(row, _read_params(row))
        row.last_run_at = _utcnow()
        db.commit()
        return {
            "schedule_id": schedule_id,
            "run_id": result.get("run_id"),
            "message": result.get("message", ""),
        }


# ── Daemon thread ─────────────────────────────────────────────────────────────

_tick_lock = threading.Lock()       # serializes due-row claiming
_lifecycle_lock = threading.Lock()  # guards start/stop of the single thread
_stop_event = threading.Event()
_thread: Optional[threading.Thread] = None


def _scheduler_loop() -> None:
    while not _stop_event.is_set():
        try:
            tick_schedules()
        except Exception:  # a bad tick must never kill the daemon
            logger.exception("Scheduler tick failed")
        _stop_event.wait(SCHEDULER_TICK_S)


def start_scheduler() -> None:
    """Start the single daemon scheduler thread (idempotent)."""
    global _thread
    with _lifecycle_lock:
        if _thread is not None and _thread.is_alive():
            return
        _stop_event.clear()
        thread = threading.Thread(
            target=_scheduler_loop, name="benchmax-scheduler", daemon=True
        )
        _thread = thread
        thread.start()


def stop_scheduler(timeout: float = 5.0) -> None:
    """Signal the scheduler thread to stop and join it (safe when not started)."""
    global _thread
    with _lifecycle_lock:
        _stop_event.set()
        thread = _thread
        _thread = None
    if thread is not None and thread.is_alive():
        thread.join(timeout=timeout)


def tick_schedules(now: datetime | None = None) -> list[int]:
    """Claim every due schedule once, persist the claim, then trigger runs.

    The due-row claim (advance ``next_run_at``, stamp ``last_run_at``, bump
    ``run_count``) is serialized by ``_tick_lock`` and committed BEFORE any
    trigger, so a crash cannot double-fire a row. Triggers happen after the
    lock is released and never propagate exceptions. Catch-up fires that are
    still in the past are skipped so each due row fires at most once per tick.
    """
    current = _as_naive_utc(now) if now is not None else _utcnow()
    claimed: list[tuple[int, dict]] = []
    with _tick_lock:
        with get_db() as db:
            model = _model()
            rows = db.query(model).filter(
                model.enabled == True,  # noqa: E712 — explicit SQL bool comparison
                model.next_run_at <= current,
            ).all()
            dirty = False
            for row in rows:
                # Compute from ``current`` rather than the stale stored slot so
                # a long downtime never produces a catch-up storm: only the
                # first fire strictly after now is scheduled.
                try:
                    row.next_run_at = next_fire(row.cron, current, row.tz)
                except Exception as exc:
                    # One corrupt row (bad cron/tz from a manual edit or a
                    # host without tzdata) must not block every other
                    # schedule: disable it with a visible reason and go on.
                    logger.warning("Disabling schedule %s: invalid cron/tz (%s)",
                                   row.id, exc)
                    row.enabled = False
                    row.last_status = f"error: invalid schedule ({exc})"
                    dirty = True
                    continue
                row.last_run_at = current
                row.run_count = (row.run_count or 0) + 1
                claimed.append((row.id, _read_params(row)))
            if claimed or dirty:
                # The disable must be durable even when nothing was claimed,
                # or the same corrupt row logs a warning every tick forever.
                db.commit()  # claim is durable before any model call

    triggered: list[int] = []
    if not claimed:
        return triggered
    with get_db() as db:
        model = _model()
        for schedule_id, params in claimed:
            row = db.query(model).filter(model.id == schedule_id).first()
            if row is None:  # deleted between claim and trigger
                continue
            try:
                _trigger(row, params)
            except Exception:  # defensive: _trigger already records its errors
                logger.exception("Scheduled trigger failed (schedule %s)", schedule_id)
                row.last_status = "error: trigger failed"
            triggered.append(schedule_id)
        db.commit()
    return triggered
