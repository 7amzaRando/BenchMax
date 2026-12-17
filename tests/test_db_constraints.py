"""Schema v3: one graded Result per (run_id, task_id).

The v2 gate created only a plain composite index, so an interrupted retry or a
crash mid-pass could leave two rows for one task. v3 deduplicates those rows
(with a warning for every row removed) before installing a UNIQUE index.
These tests use temporary SQLite databases — never records/benchmax.db.
"""
import logging

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

import backend.database as dbmod
from backend.database import Base, Run, Result


@pytest.fixture
def tmp_engine(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'constraints.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    yield engine
    engine.dispose()


def _run_init_db(tmp_engine):
    """Point init_db() at the temp DB, then restore the production engine."""
    original = dbmod.engine
    dbmod.engine = tmp_engine
    try:
        dbmod.init_db()
    finally:
        dbmod.engine = original


def _version(tmp_engine):
    with tmp_engine.connect() as conn:
        exists = conn.execute(text(
            "SELECT COUNT(*) FROM sqlite_master "
            "WHERE type='table' AND name='schema_meta'")).scalar()
        if not exists:
            return None
        return conn.execute(text(
            "SELECT value FROM schema_meta WHERE key='version'")).scalar()


def _has_unique_index(tmp_engine, name="uix_results_run_task"):
    with tmp_engine.connect() as conn:
        return conn.execute(text(
            "SELECT COUNT(*) FROM pragma_index_list('results') "
            "WHERE name=:name AND \"unique\"=1"), {"name": name}).scalar() == 1


def test_fresh_db_accepts_one_row_per_task(tmp_engine):
    """Same task id is fine across runs; one row per (run, task) is allowed."""
    with sessionmaker(bind=tmp_engine)() as db:
        a = Run(model_name="m", benchmark_name="B", status="COMPLETED")
        b = Run(model_name="m", benchmark_name="B", status="COMPLETED")
        db.add_all([a, b])
        db.commit()
        db.refresh(a)
        db.refresh(b)
        db.add_all([
            Result(run_id=a.id, task_id="t/0", correct=True),
            Result(run_id=a.id, task_id="t/1", correct=False),
            Result(run_id=b.id, task_id="t/0", correct=True),
        ])
        db.commit()
        assert db.query(Result).count() == 3
    assert _has_unique_index(tmp_engine)


def test_duplicate_insert_is_rejected(tmp_engine):
    with sessionmaker(bind=tmp_engine)() as db:
        run = Run(model_name="m", benchmark_name="B", status="RUNNING")
        db.add(run)
        db.commit()
        db.refresh(run)
        db.add(Result(run_id=run.id, task_id="t/0", correct=True))
        db.commit()
        db.add(Result(run_id=run.id, task_id="t/0", correct=True))
        with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
            db.commit()
        db.rollback()


def test_v3_migration_dedupes_legacy_rows(tmp_engine, caplog):
    """A v2 DB with duplicate rows migrates without failing and logs each delete."""
    # Simulate the pre-v3 schema: drop the ORM-created unique index, set the
    # gate to v2, then seed duplicate rows exactly as an interrupted retry
    # could have left them.
    with tmp_engine.connect() as conn:
        conn.execute(text("DROP INDEX uix_results_run_task"))
        conn.commit()
    dbmod.schema_meta.create(bind=tmp_engine, checkfirst=True)
    with tmp_engine.connect() as conn:
        conn.execute(text(
            "INSERT INTO schema_meta(key, value) VALUES('version', '2')"))
        conn.execute(text(
            "INSERT INTO runs(id, model_name, benchmark_name, status, detection_off) "
            "VALUES(1, 'm', 'B', 'COMPLETED', 0)"))
        # t/0: older graded row (id=1) and newer repetition-skip row (id=2).
        # t/1: two graded rows — highest id (4) wins. t/2 is unique.
        conn.execute(text(
            "INSERT INTO results(id, run_id, task_id, correct, finish_reason, "
            "error_category, error_message, created_at) VALUES "
            "(1, 1, 't/0', 1, 'stop', NULL, NULL, '2026-01-01 00:00:00'), "
            "(2, 1, 't/0', 0, 'repetition', 'repetition', "
            " 'Repetition detected — model output is looping', '2026-01-02 00:00:00'), "
            "(3, 1, 't/1', 1, 'stop', NULL, NULL, '2026-01-03 00:00:00'), "
            "(4, 1, 't/1', 0, 'stop', NULL, NULL, '2026-01-04 00:00:00'), "
            "(5, 1, 't/2', 1, 'stop', NULL, NULL, '2026-01-05 00:00:00')"))
        conn.commit()

    caplog.set_level(logging.WARNING, logger="backend.database")
    _run_init_db(tmp_engine)

    with tmp_engine.connect() as conn:
        kept = conn.execute(text(
            "SELECT id FROM results ORDER BY id")).scalars().all()
    assert kept == [1, 4, 5]  # graded-over-skip, then highest-id tiebreak
    # init_db() applies every pending gate in one pass, so a v2 database lands
    # on the current version rather than stopping at v3.
    assert _version(tmp_engine) == "7"
    assert _has_unique_index(tmp_engine)
    assert not _has_unique_index(tmp_engine, "ix_results_run_task")
    assert "Schema v3 dedupe: removing Result id=2" in caplog.text
    assert "Schema v3 dedupe: removing Result id=3" in caplog.text
    assert "removed 2 duplicate Result row(s)" in caplog.text


def test_schema_meta_records_v3_and_is_idempotent(tmp_engine):
    assert _version(tmp_engine) is None  # create_all alone does not set the gate
    _run_init_db(tmp_engine)
    assert dbmod.SCHEMA_VERSION == 7
    assert _version(tmp_engine) == "7"
    with sessionmaker(bind=tmp_engine)() as db:
        run = Run(model_name="m", benchmark_name="B", status="COMPLETED")
        db.add(run)
        db.commit()
        db.refresh(run)
        db.add(Result(run_id=run.id, task_id="t/0", correct=True))
        db.commit()
    _run_init_db(tmp_engine)  # re-running must not drop or rewrite data
    assert _version(tmp_engine) == "7"
    with sessionmaker(bind=tmp_engine)() as db:
        assert db.query(Result).count() == 1


_V6_PK_INDEXES = (
    ("ix_runs_id", "runs"),
    ("ix_results_id", "results"),
    ("ix_run_telemetry_id", "run_telemetry"),
    ("ix_run_queue_id", "run_queue"),
    ("ix_scheduled_runs_id", "scheduled_runs"),
)


def _index_names(tmp_engine, table):
    with tmp_engine.connect() as conn:
        return set(conn.execute(
            text(f"SELECT name FROM pragma_index_list('{table}')")).scalars().all())


def test_v6_drops_redundant_pk_indexes(tmp_engine):
    """A v5 DB loses its ix_*_id indexes and create_all() cannot bring them back."""
    with tmp_engine.connect() as conn:
        for name, table in _V6_PK_INDEXES:
            conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table}(id)"))
        dbmod.schema_meta.create(bind=tmp_engine, checkfirst=True)
        conn.execute(text(
            "INSERT INTO schema_meta(key, value) VALUES('version', '5') "
            "ON CONFLICT(key) DO UPDATE SET value='5'"))
        conn.commit()

    _run_init_db(tmp_engine)

    assert _version(tmp_engine) == "7"
    for name, table in _V6_PK_INDEXES:
        assert name not in _index_names(tmp_engine, table)
    # A second startup (create_all + idempotent migration) must not resurrect them.
    _run_init_db(tmp_engine)
    for name, table in _V6_PK_INDEXES:
        assert name not in _index_names(tmp_engine, table)


_V7_RESULTS_INDEXES = ("ix_results_run_id", "ix_results_task_id")


def test_v7_drops_redundant_results_indexes(tmp_engine):
    """A v6 DB loses the run_id-prefix and task_id indexes; create_all can't resurrect them."""
    with tmp_engine.connect() as conn:
        for name, column in (("ix_results_run_id", "run_id"),
                             ("ix_results_task_id", "task_id")):
            conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON results({column})"))
        dbmod.schema_meta.create(bind=tmp_engine, checkfirst=True)
        conn.execute(text(
            "INSERT INTO schema_meta(key, value) VALUES('version', '6') "
            "ON CONFLICT(key) DO UPDATE SET value='6'"))
        conn.commit()

    _run_init_db(tmp_engine)

    names = _index_names(tmp_engine, "results")
    assert not (set(_V7_RESULTS_INDEXES) & names)
    # The (run_id, task_id) unique index still serves run_id lookups.
    assert "uix_results_run_task" in names
    # A second startup must not resurrect them from create_all()/metadata.
    _run_init_db(tmp_engine)
    assert not (set(_V7_RESULTS_INDEXES) & _index_names(tmp_engine, "results"))
