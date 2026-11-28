import os
import logging
from datetime import datetime
import json
from sqlalchemy import create_engine, Column, Integer, String, Float, Boolean, Text, DateTime, ForeignKey, Index
from sqlalchemy.orm import declarative_base, sessionmaker, relationship
from contextlib import contextmanager

from backend.config import ROOT

logger = logging.getLogger(__name__)

# Absolute database path — works regardless of CWD
# makedirs here (not just in init_db) so the import-time WAL setup below
# works on fresh checkouts where records/ doesn't exist yet (e.g. CI).
os.makedirs(ROOT / "records", exist_ok=True)
DATABASE_URL = f"sqlite:///{ROOT / 'records' / 'benchmax.db'}"

engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False, "timeout": 15})
# Enforce FK constraints (SQLite defaults to OFF) so deleting a run cascades
# or fails loudly instead of leaving orphaned result/telemetry rows.
from sqlalchemy import event as _sa_event  # noqa: E402

@_sa_event.listens_for(engine, "connect")
def _enforce_sqlite_fks(dbapi_conn, _connection_record):
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys=ON")
    cur.close()

# Enable WAL mode for concurrent read/write from multiple threads
from sqlalchemy import text as _sa_text_wal  # noqa: E402
with engine.connect() as conn:
    conn.execute(_sa_text_wal("PRAGMA journal_mode=WAL"))
    conn.execute(_sa_text_wal("PRAGMA synchronous=NORMAL"))
    conn.commit()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

@contextmanager
def get_db():
    """Context manager for database sessions — ensures cleanup on exception paths."""
    db = SessionLocal()
    try:
        yield db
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

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    model_name = Column(String, nullable=False)
    benchmark_name = Column(String, nullable=False)
    status = Column(String, default="PENDING")  # PENDING, RUNNING, PAUSED, COMPLETED, FAILED, HALTED
    current_index = Column(Integer, default=0)
    total_samples = Column(Integer, default=0)
    parameters = Column(Text, nullable=True)  # Store JSON representation of params
    batch_id = Column(String, nullable=True)  # UUID grouping runs in a batch
    notes = Column(Text, nullable=True)  # User annotations (e.g., "temp=1, presence_penalty 1.1")
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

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

    def get_parameters(self):
        """Deserialize the parameters JSON column into a dict.

        Returns:
            Dict of run parameters, or empty dict if None or malformed.
        """
        if self.parameters:
            try:
                return json.loads(self.parameters)
            except Exception:
                logger.warning("Failed to parse run parameters JSON", exc_info=True)
                return {}
        return {}

    def set_parameters(self, params_dict):
        """Serialize a dict to JSON and store it in the parameters column.

        Args:
            params_dict: Run configuration dictionary to persist.
        """
        self.parameters = json.dumps(params_dict)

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

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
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
    created_at = Column(DateTime, default=datetime.utcnow)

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

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=False)
    t_offset = Column(Float, nullable=False)  # seconds since the run started
    cpu_percent = Column(Float, default=0.0)
    ram_used_mb = Column(Float, default=0.0)
    ram_percent = Column(Float, default=0.0)
    gpu_load = Column(Float, default=0.0)
    gpu_temp_c = Column(Float, nullable=True)  # None = unavailable (AMD), not 0
    vram_used_mb = Column(Float, default=0.0)
    vram_percent = Column(Float, default=0.0)
    created_at = Column(DateTime, default=datetime.utcnow)

    run = relationship("Run", back_populates="telemetry")

    __table_args__ = (
        Index("ix_run_telemetry_run_ts", "run_id", "t_offset"),
    )

def init_db():
    """Create all tables and run any pending schema migrations.

    Uses SQLAlchemy create_all() for initial table creation, then applies
    incremental ALTER TABLE migrations for columns added after the initial
    schema (batch_id, scoring_details, updated_at, prompt_tokens, notes).
    Each migration is idempotent — safe to run on every startup.
    """
    os.makedirs(ROOT / "records", exist_ok=True)
    Base.metadata.create_all(bind=engine)
    # Migration: add batch_id column if missing (added after initial schema creation)
    try:
        from sqlalchemy import text as sa_text
        with engine.connect() as conn:
            # Check if column exists
            result = conn.execute(sa_text(
                "SELECT COUNT(*) AS cnt FROM pragma_table_info('runs') WHERE name='batch_id'"
            )).fetchone()
            if result and result[0] == 0:
                conn.execute(sa_text("ALTER TABLE runs ADD COLUMN batch_id VARCHAR"))
                conn.commit()
    except Exception as mig_err:
        logger.warning(f"Migration note (non-fatal): {mig_err}")
    # Migration: add scoring_details column if missing
    try:
        from sqlalchemy import text as sa_text
        with engine.connect() as conn:
            result = conn.execute(sa_text(
                "SELECT COUNT(*) AS cnt FROM pragma_table_info('results') WHERE name='scoring_details'"
            )).fetchone()
            if result and result[0] == 0:
                conn.execute(sa_text("ALTER TABLE results ADD COLUMN scoring_details TEXT"))
                conn.commit()
    except Exception as mig_err:
        logger.warning(f"Migration note (non-fatal): {mig_err}")
    # Migration: add updated_at column if missing
    try:
        from sqlalchemy import text as sa_text
        with engine.connect() as conn:
            result = conn.execute(sa_text(
                "SELECT COUNT(*) AS cnt FROM pragma_table_info('runs') WHERE name='updated_at'"
            )).fetchone()
            if result and result[0] == 0:
                conn.execute(sa_text("ALTER TABLE runs ADD COLUMN updated_at DATETIME"))
                conn.commit()
    except Exception as mig_err:
        logger.warning(f"Migration note (non-fatal): {mig_err}")
    # Migration: add prompt_tokens column if missing
    try:
        from sqlalchemy import text as sa_text
        with engine.connect() as conn:
            result = conn.execute(sa_text(
                "SELECT COUNT(*) AS cnt FROM pragma_table_info('results') WHERE name='prompt_tokens'"
            )).fetchone()
            if result and result[0] == 0:
                conn.execute(sa_text("ALTER TABLE results ADD COLUMN prompt_tokens INTEGER DEFAULT 0"))
                conn.commit()
    except Exception as mig_err:
        logger.warning(f"Migration note (non-fatal): {mig_err}")
    # Migration: add notes column to runs if missing
    try:
        from sqlalchemy import text as sa_text
        with engine.connect() as conn:
            result = conn.execute(sa_text(
                "SELECT COUNT(*) AS cnt FROM pragma_table_info('runs') WHERE name='notes'"
            )).fetchone()
            if result and result[0] == 0:
                conn.execute(sa_text("ALTER TABLE runs ADD COLUMN notes TEXT"))
                conn.commit()
    except Exception as mig_err:
        logger.warning(f"Migration note (non-fatal): {mig_err}")
    # Migration: expanded observability columns (2026-11-28). One idempotent
    # pass instead of a copy-pasted block per column; literals only.
    extra_columns = (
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
    try:
        from sqlalchemy import text as sa_text
        with engine.connect() as conn:
            changed = False
            for table, column, ddl in extra_columns:
                result = conn.execute(sa_text(
                    f"SELECT COUNT(*) AS cnt FROM pragma_table_info('{table}') WHERE name='{column}'"
                )).fetchone()
                if result and result[0] == 0:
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
    except Exception as mig_err:
        logger.warning(f"Migration note (non-fatal): {mig_err}")


 
