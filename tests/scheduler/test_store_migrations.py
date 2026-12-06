"""Schema of the task scheduler store (scheduler.db)."""

from __future__ import annotations

from pathlib import Path

from alp.scheduler.store import MIGRATIONS, SchedulerStore
from tests.core.sqlite_migration_checks import (
    assert_fresh_schema,
    assert_newer_version_is_refused,
    assert_second_run_is_a_no_op,
    version_of,
)

_TABLES = {
    "scheduled_tasks": [
        "id",
        "prompt",
        "schedule_type",
        "schedule_value",
        "context_mode",
        "status",
        "next_run",
        "last_run",
        "agent",
        "tools",
        "metadata",
    ],
    "task_run_logs": [
        "id",
        "task_id",
        "started_at",
        "finished_at",
        "success",
        "result",
        "error",
    ],
}


def _open(db: Path) -> SchedulerStore:
    return SchedulerStore(db)


def test_fresh_database_has_the_version_1_schema(tmp_path: Path) -> None:
    db = tmp_path / "scheduler.db"
    assert_fresh_schema(db, _open, MIGRATIONS, _TABLES)
    assert version_of(db) == 1


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(
        tmp_path / "scheduler.db", _open, MIGRATIONS, "scheduler"
    )


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "scheduler.db", _open, MIGRATIONS)


def test_tasks_survive_reopening(tmp_path: Path) -> None:
    db = tmp_path / "scheduler.db"
    store = _open(db)
    store.save_task(
        {
            "id": "t1",
            "prompt": "p",
            "schedule_type": "interval",
            "schedule_value": "60",
        }
    )
    store.close()

    reopened = _open(db)
    try:
        assert reopened.get_task("t1")["prompt"] == "p"
    finally:
        reopened.close()
    assert version_of(db) == len(MIGRATIONS)
