"""Schema migrations for the spec-search learning-session store."""

from __future__ import annotations

from pathlib import Path

from alp.learning.spec_search.storage.session_store import MIGRATIONS, SessionStore
from tests.core.sqlite_migration_checks import (
    assert_fresh_database_is_current,
    assert_second_run_is_a_no_op,
)


def _open(db: Path) -> SessionStore:
    return SessionStore(db)


def test_fresh_database_reaches_latest_version(tmp_path: Path) -> None:
    assert_fresh_database_is_current(tmp_path / "sessions.db", _open, MIGRATIONS)


def test_has_a_single_schema_version() -> None:
    # Nothing to upgrade yet. Once a second step lands, replace this with
    # assert_upgrades_from_every_version.
    assert len(MIGRATIONS) == 1


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(
        tmp_path / "sessions.db", _open, MIGRATIONS, "spec-search sessions"
    )
