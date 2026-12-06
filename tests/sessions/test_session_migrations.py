"""Schema of the cross-channel session store (sessions.db)."""

from __future__ import annotations

from pathlib import Path

from tests.core.sqlite_migration_checks import (
    assert_fresh_schema,
    assert_newer_version_is_refused,
    assert_second_run_is_a_no_op,
    version_of,
)

from alp.sessions.session import MIGRATIONS, SessionStore

_TABLES = {
    "session_messages": [
        "id",
        "session_id",
        "role",
        "content",
        "channel",
        "timestamp",
        "metadata",
    ],
    "sessions": [
        "session_id",
        "user_id",
        "display_name",
        "channel_ids",
        "created_at",
        "last_activity",
        "metadata",
    ],
}


def _open(db: Path) -> SessionStore:
    return SessionStore(db)


def test_fresh_database_has_the_version_1_schema(tmp_path: Path) -> None:
    db = tmp_path / "sessions.db"
    assert_fresh_schema(db, _open, MIGRATIONS, _TABLES)
    assert version_of(db) == 1


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(
        tmp_path / "sessions.db", _open, MIGRATIONS, "sessions"
    )


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "sessions.db", _open, MIGRATIONS)
