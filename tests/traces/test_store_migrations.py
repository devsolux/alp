"""Schema migrations for the trace store (traces.db)."""

from __future__ import annotations

from pathlib import Path

from alp.traces.store import MIGRATIONS, TraceStore
from tests.core.sqlite_migration_checks import (
    assert_fresh_database_is_current,
    assert_second_run_is_a_no_op,
    assert_upgrades_from_every_version,
)


def _open(db: Path) -> TraceStore:
    return TraceStore(db)


def test_fresh_database_reaches_latest_version(tmp_path: Path) -> None:
    assert_fresh_database_is_current(tmp_path / "traces.db", _open, MIGRATIONS)


def test_upgrades_from_every_earlier_version(tmp_path: Path) -> None:
    assert_upgrades_from_every_version(tmp_path, _open, MIGRATIONS, "traces")


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(tmp_path / "traces.db", _open, MIGRATIONS, "traces")
