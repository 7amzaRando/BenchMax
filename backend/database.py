import os
import logging
from datetime import datetime, timezone
import json
from sqlalchemy import create_engine, Column, Integer, String, Float, Boolean, Text, DateTime, ForeignKey, Index, MetaData, Table, text as _sa_text
from sqlalchemy.orm import declarative_base, sessionmaker, relationship
from contextlib import contextmanager

from backend.config import ROOT

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    """UTC wall clock for column defaults.

    SQLite DateTime columns are stored/read naive, so default values stay
    naive too — but the source clock is explicit UTC instead of the
    machine-local ``datetime.utcnow()`` deprecation path.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


# Schema version gate: migrations run once per database, not re-probed on
# every startup. Older databases are upgraded in order before the version is
# advanced; fresh databases start at SCHEMA_VERSION via create_all().
SCHEMA_VERSION = 6
schema_meta = Table(
    "schema_meta", MetaData(),
    Column("key", String, primary_key=True),
    Column("value", String, nullable=False),
)

# Absolute database path — works regardless of CWD
# makedirs here (not just in init_db) so the import-time WAL setup below
# works on fresh checkouts where records/ doesn't exist yet (e.g. CI).
os.makedirs(ROOT / "records", exist_ok=True)
DATABASE_URL = f"sqlite:///{ROOT / 'records' / 'benchmax.db'}"

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 30},
    # Several long-lived sessions coexist (benchmark thread, telemetry
    # sampler, SSE polls, model queue, scheduler). The default 5+10 pool can
    # be exhausted under load, which surfaces as a result-flush failure that
    # aborts a run, so size it explicitly and wait longer before failing.
    pool_size=10,
    max_overflow=20,
    pool_timeout=60,
)
# Enforce FK constraints (SQLite defaults to OFF) so deleting a run cascades
# or fails loudly instead of leaving orphaned result/telemetry rows.
from sqlalchemy import event as _sa_event  # noqa: E402

@_sa_event.listens_for(engine, "connect")
def _configure_sqlite_connection(dbapi_conn, _connection_record):
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys=ON")
    # Per-connection pragmas: setting these once at import does NOT apply to
    # pooled connections. WAL is persistent in the file, but synchronous is
    # not, so every connection must opt into NORMAL explicitly.
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.close()

# Enable WAL mode for concurrent read/write from multiple threads
from sqlalchemy import text as _sa_text_wal  # noqa: E402
with engine.connect() as conn:
    conn.execute(_sa_text_wal("PRAGMA journal_mode=WAL"))
    conn.commit()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

@contextmanager
def get_db():
    """Context manager for database sessions — ensures cleanup on exception paths."""
    db = SessionLocal()
    try:
        yield db
    except BaseException:
        # Release the connection's transaction deterministically instead of
        # relying on the pool's reset-on-return to roll it back.
        try:
            db.rollback()
        except Exception:
            pass
        raise
    finally:
        db.close()

class Run(Base):
    """Represents a single benchmark run.

    Lifecycle: PENDING → RUNNING → PAUSED → RUNNING → COMPLETED | FAILED | HALTED

    Columns:
        id: Auto-incrementing primary key.
        model_name: Model identifier (e.g. "deepseek-r1-distill-qwen-7b").
        benchmark_name: Benchmark name (e.g. "HumanEval", "MMLU-Pro").
        status: Current run state — one of PENDING, RUNNING, PAUSED, COMPLETED, FAILED, HALTED.
        current_index: Index of the next sample to process (enables resume from exact position).
        total_samples: Total number of samples in the dataset (set when dataset loads).
        parameters: JSON string of run configuration (temperature, max_tokens, system_prompt, etc.).
        batch_id: Optional UUID grouping runs in a batch.
        notes: Optional user annotations (e.g. "temp=1, presence_penalty 1.1").
        created_at: UTC timestamp when the run was created.
        updated_at: UTC timestamp of last modification.
    """
    __tablename__ = "runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    model_name = Column(String, nullable=False)
    benchmark_name = Column(String, nullable=False)
    status = Column(String, default="PENDING")  # PENDING, RUNNING, PAUSED, COMPLETED, FAILED, HALTED
    current_index = Column(Integer, default=0)
    total_samples = Column(Integer, default=0)
    parameters = Column(Text, nullable=True)  # Store JSON representation of params
    batch_id = Column(String, nullable=True)  # UUID grouping runs in a batch
    notes = Column(Text, nullable=True)  # User annotations (e.g., "temp=1, presence_penalty 1.1")
    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)

    # Indexed parent link for retry chains. Legacy runs keep the value only in
    # parameters; the idempotent migration below backfills this column.
    retry_of = Column(Integer, nullable=True, index=True)

    # Expanded observability (added 2026-11-28). The scalar columns below are
    # the ones worth filtering/sorting on; everything else lives in one JSON
    # blob so future additions do not need another migration.
    detection_off = Column(Boolean, default=False, nullable=False)  # explicit loop-detection flag
    queued_at = Column(DateTime, nullable=True)
    started_at = Column(DateTime, nullable=True)
    ended_at = Column(DateTime, nullable=True)
    termination_reason = Column(String, nullable=True)
    failed_at_index = Column(Integer, nullable=True)
    error_class = Column(String, nullable=True)
    run_meta_json = Column(Text, nullable=True)

    # Relationship to results
    results = relationship("Result", back_populates="run", cascade="all, delete-orphan")
    # Relationship to per-run hardware telemetry samples
    telemetry = relationship("RunTelemetry", back_populates="run", cascade="all, delete-orphan")

    __table_args__ = (
        Index("ix_runs_status", "status"),
        Index("ix_runs_batch_id", "batch_id"),
    )

    # Derived post-run metrics live in run_meta_json, not in parameters. These
    # keys are surfaced on read for legacy consumers and stripped on write so
    # a resume/retry never snapshots/stale-copies computed results.
    DERIVED_METRIC_KEYS = ("_personal_metrics", "_tectonic_metrics",
                           "_safety_metrics", "_xstest_metrics")

    def get_parameters(self):
        """Deserialize parameters JSON, surfacing derived metrics from meta.

        Returns:
            Dict of run parameters, or empty dict if None or malformed.
        """
        try:
            params = json.loads(self.parameters) if self.parameters else {}
            if not isinstance(params, dict):
                params = {}
        except Exception:
            logger.warning("Failed to parse run parameters JSON", exc_info=True)
            params = {}
        meta = self.get_meta()
        for key in self.DERIVED_METRIC_KEYS:
            if key in meta and key not in params:
                params[key] = meta[key]
        return params

    def set_parameters(self, params_dict):
        """Serialize a dict to JSON and store it in the parameters column.

        Derived metric keys are filtered out: they belong in run_meta_json.
        """
        clean = {k: v for k, v in (params_dict or {}).items()
                 if k not in self.DERIVED_METRIC_KEYS}
        self.parameters = json.dumps(clean)

    def get_meta(self):
        """Deserialize the expanded run metadata blob (always a dict)."""
        if self.run_meta_json:
            try:
                parsed = json.loads(self.run_meta_json)
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                logger.warning("Failed to parse run metadata JSON", exc_info=True)
        return {}

    def set_meta(self, meta_dict):
        """Merge new metadata into the run blob and persist it."""
        current = self.get_meta()
        current.update(meta_dict or {})
        self.run_meta_json = json.dumps(current, default=str)

class Result(Base):
    """Stores the outcome of evaluating a single sample within a run.

    Each Result row captures the model's response, whether it was correct,
    and timing/token telemetry for that sample.

    Columns:
        id: Auto-incrementing primary key.
        run_id: Foreign key to the parent Run.
        task_id: Sample identifier (e.g. "HumanEval/0").
        prompt: The full prompt sent to the model.
        raw_response: The model's raw output.
        extracted_code: The parsed/extracted code or answer from the response.
        correct: Whether the sample was scored as correct.
        error_message: Execution error or timeout message (if any).
        elapsed_time: Wall-clock time for generation in seconds.
        tps: Tokens per second during generation.
        ttft: Time to first token in seconds.
        thinking_tokens: Number of reasoning/thinking tokens (if tracked).
        response_tokens: Number of answer tokens.
        prompt_tokens: Number of input tokens.
        scoring_details: JSON string with extra scoring fields (e.g. server_match, ast_score).
        created_at: UTC timestamp when the result was recorded.
    """
    __tablename__ = "results"

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=False)
    task_id = Column(String, nullable=False)
    prompt = Column(Text, nullable=True)
    raw_response = Column(Text, nullable=True)
    extracted_code = Column(Text, nullable=True)
    correct = Column(Boolean, default=False)
    error_message = Column(Text, nullable=True)
    elapsed_time = Column(Float, default=0.0)
    tps = Column(Float, default=0.0)
    ttft = Column(Float, default=0.0)
    thinking_tokens = Column(Integer, default=0)
    response_tokens = Column(Integer, default=0)
    prompt_tokens = Column(Integer, default=0)
    scoring_details = Column(Text, nullable=True)
    created_at = Column(DateTime, default=_utcnow)

    # Expanded per-sample observability (added 2026-11-28).
    finish_reason = Column(String, nullable=True)
    error_category = Column(String, nullable=True)
    attempt_index = Column(Integer, default=0)
    retried_task_ids = Column(Text, nullable=True)  # JSON list when this row is a retry pass
    sample_meta_json = Column(Text, nullable=True)

    run = relationship("Run", back_populates="results")

    __table_args__ = (
        Index("ix_results_run_id", "run_id"),
        Index("ix_results_task_id", "task_id"),
        # One graded Result per (run, task) — enforced since schema v3. Retry
        # and resume replace a stale row before inserting its successor (see
        # base.py::_replace_retry_stale_rows), so two rows for the same task
        # are only possible in databases written before v3. The migration
        # below deduplicates those deterministically before building the index.
        Index("uix_results_run_task", "run_id", "task_id", unique=True),
    )

    def get_meta(self):
        """Deserialize the expanded per-sample metadata blob (always a dict)."""
        if self.sample_meta_json:
            try:
                parsed = json.loads(self.sample_meta_json)
                return parsed if isinstance(parsed, dict) else {}
            except Exception:
                logger.warning("Failed to parse sample metadata JSON", exc_info=True)
        return {}

    def set_meta(self, meta_dict):
        """Merge new metadata into the sample blob and persist it."""
        current = self.get_meta()
        current.update(meta_dict or {})
        self.sample_meta_json = json.dumps(current, default=str)

class RunTelemetry(Base):
    """Per-run hardware telemetry samples (CPU/RAM/GPU/VRAM) recorded by the
    5-second sampler while a run is active.

    Attributes:
        run_id: Foreign key to the parent Run.
        t_offset: Seconds since the run's sampler started (monotonic clock).
        cpu_percent: Process-agnostic CPU utilization (0-100).
        ram_used_mb: System RAM in use, MB.
        ram_percent: System RAM utilization (0-100).
        gpu_load: GPU utilization (0-100); 0 when no GPU is present.
        gpu_temp_c: GPU temperature °C, or None when unavailable (e.g. AMD has no readable counter) — never 0.
        vram_used_mb: Dedicated VRAM in use, MB.
        vram_percent: VRAM utilization (0-100).
    """
    __tablename__ = "run_telemetry"

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=False)
    t_offset = Column(Float, nullable=False)  # seconds since the run started
    cpu_percent = Column(Float, default=0.0)
    ram_used_mb = Column(Float, default=0.0)
    ram_percent = Column(Float, default=0.0)
    gpu_load = Column(Float, default=0.0)
    gpu_temp_c = Column(Float, nullable=True)  # None = unavailable (AMD), not 0
    vram_used_mb = Column(Float, default=0.0)
    vram_percent = Column(Float, default=0.0)
    created_at = Column(DateTime, default=_utcnow)

    run = relationship("Run", back_populates="telemetry")

    __table_args__ = (
        Index("ix_run_telemetry_run_ts", "run_id", "t_offset"),
    )


class RunQueue(Base):
    """Persistent FIFO of runs that are queued but not yet started.

    The in-memory ``backend.ops.state._resume_queue`` is a fast mirror; this
    table is the source of truth and survives a hard stop. ``entry_json`` is
    the exact queue entry dict produced by ``_RunRequest.to_entry()`` (plus
    the extra cancel-restore keys carried by in-place retry entries).
    """

    __tablename__ = "run_queue"

    id = Column(Integer, primary_key=True, autoincrement=True)
    # ON DELETE CASCADE keeps bulk run deletes (which bypass ORM cascades)
    # from failing under PRAGMA foreign_keys=ON — deleting a run also drops
    # its queue intent. The in-memory mirror is pruned by the next drain.
    run_id = Column(Integer, ForeignKey("runs.id", ondelete="CASCADE"),
                    nullable=False, unique=True, index=True)
    position = Column(Integer, nullable=False)  # 0-based FIFO; renumbered on every mutation
    entry_json = Column(Text, nullable=False)
    kind = Column(String, nullable=True)  # fresh | batch | resume | retry
    queued_at = Column(DateTime, default=_utcnow)

    __table_args__ = (
        # No UNIQUE on position: a swap/renumber would clash transiently.
        Index("ix_run_queue_position", "position"),
    )


class ScheduledRun(Base):
    """Definition + runtime state for a cron-scheduled benchmark run.

    Added in schema v4 for the scheduler feature. The scheduler owns all
    mutations; this model only owns storage.
    """

    __tablename__ = "scheduled_runs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String, nullable=True)
    model_name = Column(String, nullable=False)
    benchmark_name = Column(String, nullable=False)
    params_json = Column(Text, nullable=False)
    cron = Column(String, nullable=False)
    tz = Column(String, nullable=False, default="UTC")
    enabled = Column(Boolean, nullable=False, default=True)
    next_run_at = Column(DateTime, nullable=True)
    last_run_at = Column(DateTime, nullable=True)
    last_run_id = Column(Integer, nullable=True)
    last_status = Column(String, nullable=True)
    run_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)


class ModelQueue(Base):
    """Definition + progress checkpoint for a multi-model queue.

    One row per queue, written when the queue starts and checkpointed as it
    advances. ``_cleanup_queue()`` stamps the terminal status. A row found in
    a non-terminal state at startup means the server stopped mid-queue, so the
    queue is rehydrated and resumed from ``current_model_index`` /
    ``current_benchmark_index``.

    ``definition_json`` never contains the provider ``api_key``: keys are
    ephemeral (see ``backend/ops/queue_store.py``), and a resumed queue falls
    back to the locally connected provider.
    """

    __tablename__ = "model_queues"

    queue_id = Column(String, primary_key=True)
    definition_json = Column(Text, nullable=False)
    current_model_index = Column(Integer, nullable=False, default=0)
    current_benchmark_index = Column(Integer, nullable=False, default=0)
    status = Column(String, nullable=False, default="running")
    created_at = Column(DateTime, default=_utcnow)
    updated_at = Column(DateTime, default=_utcnow, onupdate=_utcnow)


# A "skip" row records an aborted sample (repetition, stream timeout, hard
# error) rather than a grade. When deduplicating legacy rows we keep a graded
# row even if it is older, then fall back to the highest id for determinism.
_SKIP_ERROR_CATEGORIES = frozenset({"repetition", "timeout", "error"})
_SKIP_FINISH_REASONS = frozenset({"repetition", "error"})
_SKIP_ERROR_PREFIXES = ("Repetition detected", "Stream timed out")


def _is_skipped_result(row) -> bool:
    """True when a legacy Result row represents a skipped, not graded, sample."""
    category = (row.error_category or "").strip().lower()
    finish = (row.finish_reason or "").strip().lower()
    message = (row.error_message or "").strip()
    return (category in _SKIP_ERROR_CATEGORIES
            or finish in _SKIP_FINISH_REASONS
            or message.startswith(_SKIP_ERROR_PREFIXES))


def _dedupe_results_run_task(conn) -> int:
    """Remove duplicate legacy Result rows before the v3 UNIQUE index is built.

    Groups every (run_id, task_id) with more than one row, keeps the graded row
    with the highest id (or simply the highest id when all rows are graded),
    and deletes the rest. Every deleted row is logged with its full identity
    so no data disappears silently. Returns the number of rows removed.
    """
    rows = conn.execute(_sa_text(
        "SELECT r.id, r.run_id, r.task_id, r.correct, r.finish_reason, "
        "r.error_category, r.error_message, r.created_at "
        "FROM results r JOIN (SELECT run_id, task_id FROM results "
        "GROUP BY run_id, task_id HAVING COUNT(*) > 1) d "
        "ON d.run_id = r.run_id AND d.task_id = r.task_id "
        "ORDER BY r.run_id, r.task_id, r.id"
    )).fetchall()
    if not rows:
        return 0

    groups: dict[tuple[int, str], list] = {}
    for row in rows:
        groups.setdefault((row.run_id, row.task_id), []).append(row)

    removed = 0
    for (run_id, task_id), group in groups.items():
        keeper = max(group, key=lambda r: (not _is_skipped_result(r), r.id))
        for row in group:
            if row.id == keeper.id:
                continue
            logger.warning(
                "Schema v3 dedupe: removing Result id=%s (run_id=%s, task_id=%s, "
                "correct=%s, finish_reason=%s, error_category=%s, "
                "error_message=%r, created_at=%s); kept id=%s",
                row.id, run_id, task_id, row.correct, row.finish_reason,
                row.error_category, row.error_message, row.created_at, keeper.id,
            )
            conn.execute(_sa_text("DELETE FROM results WHERE id=:id"), {"id": row.id})
            removed += 1
    if removed:
        logger.warning(
            "Schema v3 dedupe: removed %d duplicate Result row(s) across %d "
            "(run_id, task_id) group(s) before creating the unique index.",
            removed, len(groups),
        )
    return removed


def init_db():
    """Create tables and apply pending schema migrations (idempotent).

    ``schema_meta`` records how far this database has been migrated, so the
    repeated pragma probes only run once for legacy databases. Each migration
    is still individually idempotent — init_db() is safe to call at startup
    and from tests.
    """
    os.makedirs(ROOT / "records", exist_ok=True)
    Base.metadata.create_all(bind=engine)
    schema_meta.create(bind=engine, checkfirst=True)
    from sqlalchemy import text as sa_text

    with engine.connect() as conn:
        row = conn.execute(sa_text(
            "SELECT value FROM schema_meta WHERE key='version'")).fetchone()
        version = int(row[0]) if row and str(row[0]).isdigit() else 0

        if version < 1:
            # Legacy migrations (pre-schema-version databases). Kept as
            # pragma probes because those databases may be missing any of
            # these columns independently.
            legacy_columns = (
                ("runs", "batch_id", "VARCHAR"),
                ("results", "scoring_details", "TEXT"),
                ("runs", "updated_at", "DATETIME"),
                ("results", "prompt_tokens", "INTEGER DEFAULT 0"),
                ("runs", "notes", "TEXT"),
                ("runs", "detection_off", "BOOLEAN DEFAULT 0"),
                ("runs", "queued_at", "DATETIME"),
                ("runs", "started_at", "DATETIME"),
                ("runs", "ended_at", "DATETIME"),
                ("runs", "termination_reason", "VARCHAR"),
                ("runs", "failed_at_index", "INTEGER"),
                ("runs", "error_class", "VARCHAR"),
                ("runs", "run_meta_json", "TEXT"),
                ("results", "finish_reason", "VARCHAR"),
                ("results", "error_category", "VARCHAR"),
                ("results", "attempt_index", "INTEGER DEFAULT 0"),
                ("results", "retried_task_ids", "TEXT"),
                ("results", "sample_meta_json", "TEXT"),
            )
            changed = False
            for table, column, ddl in legacy_columns:
                # table/column/ddl come from the constant tuple above (never
                # from user input or the database file) — this is the only
                # interpolated SQL in the backend, so keep it that way.
                exists = conn.execute(sa_text(
                    f"SELECT COUNT(*) FROM pragma_table_info('{table}') WHERE name='{column}'"
                )).fetchone()
                if exists and exists[0] == 0:
                    conn.execute(sa_text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
                    changed = True
            if changed:
                conn.commit()
            # Backfill the explicit flag for runs created before the column
            # existed. The stored parameter is the source of truth.
            conn.execute(sa_text(
                "UPDATE runs SET detection_off=1 WHERE parameters LIKE "
                "'%\"disable_repetition_detection\": true%'"
            ))
            conn.execute(sa_text("UPDATE runs SET queued_at=created_at WHERE queued_at IS NULL"))
            conn.commit()
            conn.execute(sa_text(
                "INSERT INTO schema_meta(key, value) VALUES('version', '1') "
                "ON CONFLICT(key) DO UPDATE SET value='1'"))
            conn.commit()
            version = 1

        if version < 2:
            # Indexed retry parent link. Backfill from legacy JSON parameters
            # in Python (SQLite JSON support is not guaranteed on all hosts).
            has_column = conn.execute(sa_text(
                "SELECT COUNT(*) FROM pragma_table_info('runs') WHERE name='retry_of'")).fetchone()
            if has_column and has_column[0] == 0:
                conn.execute(sa_text("ALTER TABLE runs ADD COLUMN retry_of INTEGER"))
                conn.commit()
            rows = conn.execute(sa_text(
                "SELECT id, parameters FROM runs WHERE retry_of IS NULL AND parameters IS NOT NULL")).fetchall()
            for rid, params_text in rows:
                try:
                    value = json.loads(params_text or "{}").get("retry_of")
                    if value in (None, ""):
                        continue
                    parent = int(value)
                except (TypeError, ValueError, AttributeError):
                    continue
                conn.execute(sa_text("UPDATE runs SET retry_of=:parent WHERE id=:rid"),
                             {"parent": parent, "rid": rid})
            conn.execute(sa_text("CREATE INDEX IF NOT EXISTS ix_runs_retry_of ON runs(retry_of)"))
            # Composite lookup index. v3 replaces this with a UNIQUE index
            # after deterministically deduplicating legacy duplicate rows.
            conn.execute(sa_text(
                "CREATE INDEX IF NOT EXISTS ix_results_run_task "
                "ON results(run_id, task_id)"))
            # SQLite cannot ALTER TABLE ADD CONSTRAINT, so enforce the same
            # invariant with idempotent triggers on INSERT and UPDATE.
            status_ok = (
                "NEW.status IS NULL OR NEW.status IN "
                "('PENDING','RUNNING','PAUSED','COMPLETED','FAILED','HALTED')"
            )
            for op in ("INSERT", "UPDATE"):
                conn.execute(sa_text(
                    f"CREATE TRIGGER IF NOT EXISTS trg_runs_status_{op.lower()} "
                    f"BEFORE {op} ON runs WHEN NOT ({status_ok}) "
                    "BEGIN SELECT RAISE(ABORT, 'invalid run status'); END"))
            conn.commit()
            conn.execute(sa_text(
                "INSERT INTO schema_meta(key, value) VALUES('version', '2') "
                "ON CONFLICT(key) DO UPDATE SET value='2'"))
            conn.commit()

        if version < 3:
            # One graded row per (run, task). SQLite cannot ALTER TABLE ADD
            # CONSTRAINT, so deduplicate first, then install a named UNIQUE
            # index. Both steps are idempotent — a fresh DB already has the
            # index from Base.metadata, and a v2 DB may have the plain one.
            _dedupe_results_run_task(conn)
            conn.commit()
            conn.execute(sa_text("DROP INDEX IF EXISTS ix_results_run_task"))
            conn.execute(sa_text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uix_results_run_task "
                "ON results(run_id, task_id)"))
            conn.commit()
            conn.execute(sa_text(
                "INSERT INTO schema_meta(key, value) VALUES('version', '3') "
                "ON CONFLICT(key) DO UPDATE SET value='3'"))
            conn.commit()

        if version < 4:
            # v4 adds the persistent run queue and scheduled-run definitions.
            # Base.metadata.create_all() above already created both tables on
            # every database (fresh or legacy); no existing column changes and
            # no data backfill are needed, so this migration only records the
            # new version. Keeping the guard explicit makes old databases
            # advance past v3 even when nothing else has to be rewritten.
            conn.execute(sa_text(
                "INSERT INTO schema_meta(key, value) VALUES('version', '4') "
                "ON CONFLICT(key) DO UPDATE SET value='4'"))
            conn.commit()

        if version < 5:
            # Index reconciliation. create_all() never adds indexes to tables
            # that already exist, so long-lived databases drifted from the ORM
            # (and some carried a duplicate legacy unique index on results).
            # Drop the known legacy duplicate, then create every metadata
            # index that is missing. checkfirst is by index name.
            conn.execute(sa_text("DROP INDEX IF EXISTS ux_results_run_task"))
            for table in Base.metadata.sorted_tables:
                for index in table.indexes:
                    try:
                        index.create(bind=conn, checkfirst=True)
                    except Exception as exc:
                        logger.warning("Schema v5: could not create index %s: %s",
                                       index.name, exc)
            conn.commit()
            conn.execute(sa_text(
                "INSERT INTO schema_meta(key, value) VALUES('version', '5') "
                "ON CONFLICT(key) DO UPDATE SET value='5'"))
            conn.commit()

        if version < 6:
            # v6 drops the redundant ix_*_id indexes. In SQLite an INTEGER
            # PRIMARY KEY is the rowid, so a separate index on it duplicates
            # the table's own B-tree and costs space plus write time on every
            # insert. The ORM no longer declares them (index=True removed), so
            # create_all() cannot resurrect them after this migration.
            for index_name in (
                "ix_runs_id", "ix_results_id", "ix_run_telemetry_id",
                "ix_run_queue_id", "ix_scheduled_runs_id",
            ):
                conn.execute(sa_text(f"DROP INDEX IF EXISTS {index_name}"))
            conn.commit()
            conn.execute(sa_text(
                "INSERT INTO schema_meta(key, value) VALUES('version', '6') "
                "ON CONFLICT(key) DO UPDATE SET value='6'"))
            conn.commit()
