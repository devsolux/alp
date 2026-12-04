"""Schema migrations for the task scheduler store (scheduler.db)."""

from __future__ import annotations

from pathlib import Path

from alp.scheduler.store import MIGRATIONS, SchedulerStore
from tests.core.sqlite_migration_checks import (
    assert_fresh_database_is_current,
    assert_second_run_is_a_no_op,
    version_of,
)


def _open(db: Path) -> SchedulerStore:
    return SchedulerStore(db)


def test_fresh_database_reaches_latest_version(tmp_path: Path) -> None:
    assert_fresh_database_is_current(tmp_path / "scheduler.db", _open, MIGRATIONS)


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(
        tmp_path / "scheduler.db", _open, MIGRATIONS, "scheduler"
    )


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
