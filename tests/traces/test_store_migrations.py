"""Schema of the trace store (traces.db)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from alp.core.sqlite_migrations import migrate
from alp.core.types import StepType, Trace, TraceStep
from alp.traces.store import MIGRATIONS, TraceStore
from tests.core.sqlite_migration_checks import (
    assert_fresh_schema,
    assert_newer_version_is_refused,
    assert_second_run_is_a_no_op,
    schema_shape,
    version_of,
)

_TABLES = {
    "trace_steps": [
        "id",
        "trace_id",
        "step_index",
        "step_type",
        "timestamp",
        "duration_seconds",
        "input",
        "output",
        "metadata",
    ],
    "traces": [
        "id",
        "trace_id",
        "query",
        "agent",
        "model",
        "engine",
        "result",
        "outcome",
        "feedback",
        "started_at",
        "ended_at",
        "total_tokens",
        "total_latency_seconds",
        "metadata",
        "messages",
    ],
    "traces_fts": [
        "trace_id",
        "query",
        "result",
        "agent",
    ],
}


def _open(db: Path) -> TraceStore:
    return TraceStore(db)


def test_fresh_database_has_the_current_schema(tmp_path: Path) -> None:
    db = tmp_path / "traces.db"
    assert_fresh_schema(db, _open, MIGRATIONS, _TABLES)
    assert version_of(db) == 2


def test_upgrade_from_version_1_keeps_the_traces_and_adds_the_index(
    tmp_path: Path,
) -> None:
    db = tmp_path / "old.db"
    with closing(sqlite3.connect(db)) as conn:
        migrate(conn, MIGRATIONS[:1], store="traces")
        conn.execute(
            "INSERT INTO traces (trace_id, query, started_at, ended_at)"
            " VALUES ('t1', 'weather', 1.0, 2.0)"
        )
        conn.execute(
            "INSERT INTO trace_steps (trace_id, step_index, step_type, timestamp)"
            " VALUES ('t1', 0, 'generate', 1.0)"
        )
        conn.commit()

    store = _open(db)
    trace = store.get("t1")
    store.close()

    assert trace is not None
    assert trace.query == "weather"
    assert [step.step_type for step in trace.steps] == [StepType.GENERATE]
    fresh = tmp_path / "fresh.db"
    _open(fresh).close()
    assert schema_shape(db) == schema_shape(fresh)


def test_the_steps_of_a_trace_are_read_through_the_index(tmp_path: Path) -> None:
    store = _open(tmp_path / "traces.db")
    step = TraceStep(step_type=StepType.GENERATE, timestamp=1.0)
    store.save(Trace(trace_id="t1", query="q", steps=[step]))
    queries: list[str] = []
    store._conn.set_trace_callback(queries.append)
    assert store.get("t1") is not None
    store._conn.set_trace_callback(None)

    (steps_query,) = [query for query in queries if "trace_steps" in query]
    plan = store._conn.execute(f"EXPLAIN QUERY PLAN {steps_query}").fetchall()
    store.close()
    assert "USING INDEX trace_steps_by_trace" in str(plan)


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(tmp_path / "traces.db", _open, MIGRATIONS, "traces")


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "traces.db", _open, MIGRATIONS)
