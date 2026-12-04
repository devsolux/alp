"""Schema migrations for the cross-channel session store (sessions.db)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from tests.core.sqlite_migration_checks import (
    assert_fresh_database_is_current,
    assert_second_run_is_a_no_op,
    schema_shape,
    version_of,
)

from alp.sessions.session import MIGRATIONS, SessionStore


def _open(db: Path) -> SessionStore:
    return SessionStore(db)


def test_fresh_database_reaches_latest_version(tmp_path: Path) -> None:
    assert_fresh_database_is_current(tmp_path / "sessions.db", _open, MIGRATIONS)


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(
        tmp_path / "sessions.db", _open, MIGRATIONS, "sessions"
    )


def test_unversioned_file_keeps_its_sessions(tmp_path: Path) -> None:
    """A file whose tables predate versioning is adopted without data loss."""
    fresh = tmp_path / "fresh.db"
    _open(fresh).close()

    db = tmp_path / "sessions.db"
    with closing(sqlite3.connect(fresh)) as src, closing(sqlite3.connect(db)) as dst:
        for (sql,) in src.execute(
            "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY rowid"
        ):
            dst.execute(sql)
        dst.execute(
            "INSERT INTO sessions (session_id, user_id, created_at, last_activity)"
            " VALUES ('s1', 'u1', 1.0, 1.0)"
        )
        dst.commit()
    assert version_of(db) == 0

    _open(db).close()

    assert version_of(db) == len(MIGRATIONS)
    assert schema_shape(db) == schema_shape(fresh)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT user_id FROM sessions").fetchall() == [("u1",)]
