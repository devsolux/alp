"""Schema of the trace store (traces.db)."""

from __future__ import annotations

from pathlib import Path

from alp.traces.store import MIGRATIONS, TraceStore
from tests.core.sqlite_migration_checks import (
    assert_fresh_schema,
    assert_newer_version_is_refused,
    assert_second_run_is_a_no_op,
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


def test_fresh_database_has_the_version_1_schema(tmp_path: Path) -> None:
    db = tmp_path / "traces.db"
    assert_fresh_schema(db, _open, MIGRATIONS, _TABLES)
    assert version_of(db) == 1


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(tmp_path / "traces.db", _open, MIGRATIONS, "traces")


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "traces.db", _open, MIGRATIONS)
