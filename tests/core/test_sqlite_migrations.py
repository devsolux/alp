"""Tests for alp.core.sqlite_migrations."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import closing
from pathlib import Path

import pytest

from alp.core.sqlite_migrations import (
    Migration,
    MigrationError,
    SchemaVersionError,
    add_columns,
    column_names,
    execute_all,
    migrate,
    schema_version,
)


def _notes_migrations(calls: list[int] | None = None) -> tuple[Migration, ...]:
    """A three-step history: a table, then two columns added later."""

    def counted(version: int, step):
        def apply(conn: sqlite3.Connection) -> None:
            if calls is not None:
                calls.append(version)
            step(conn)

        return apply

    return (
        Migration(
            1,
            "notes table",
            counted(1, execute_all("CREATE TABLE IF NOT EXISTS notes (body TEXT)")),
        ),
        Migration(
            2,
            "title column",
            counted(2, add_columns("notes", [("title", "TEXT NOT NULL DEFAULT ''")])),
        ),
        Migration(
            3,
            "pinned column",
            counted(
                3, add_columns("notes", [("pinned", "INTEGER NOT NULL DEFAULT 0")])
            ),
        ),
    )


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "notes.db"


def _connect(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(db)


def _table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {row[0] for row in rows}


class TestMigrate:
    def test_fresh_database_runs_every_step(self, db: Path) -> None:
        """An empty file is at user_version 0, a new database: no step is skipped."""
        calls: list[int] = []
        with closing(_connect(db)) as conn:
            assert db.exists()
            assert schema_version(conn) == 0
            assert migrate(conn, _notes_migrations(calls), store="notes") == 3
            assert schema_version(conn) == 3
            assert column_names(conn, "notes") == {"body", "title", "pinned"}
            assert not conn.in_transaction
        assert calls == [1, 2, 3]

    def test_current_database_takes_no_write_lock(self, db: Path) -> None:
        with closing(_connect(db)) as conn:
            migrate(conn, _notes_migrations(), store="notes")
        statements: list[str] = []
        calls: list[int] = []
        with closing(_connect(db)) as conn:
            conn.set_trace_callback(statements.append)
            assert migrate(conn, _notes_migrations(calls), store="notes") == 3
        assert statements == ["PRAGMA user_version"]
        assert calls == []

    def test_versioned_database_runs_only_newer_steps(self, db: Path) -> None:
        with closing(_connect(db)) as conn:
            migrate(conn, _notes_migrations()[:2], store="notes")
            conn.execute("INSERT INTO notes (body, title) VALUES ('keep', 'me')")
            conn.commit()
        calls: list[int] = []
        with closing(_connect(db)) as conn:
            assert migrate(conn, _notes_migrations(calls), store="notes") == 3
            row = conn.execute("SELECT body, title, pinned FROM notes").fetchone()
        assert calls == [3]
        assert row == ("keep", "me", 0)

    def test_failing_step_rolls_back_the_whole_upgrade(self, db: Path) -> None:
        def explode(conn: sqlite3.Connection) -> None:
            raise RuntimeError("boom")

        steps = (*_notes_migrations()[:2], Migration(3, "explodes", explode))
        with closing(_connect(db)) as conn:
            with pytest.raises(RuntimeError, match="boom"):
                migrate(conn, steps, store="notes")
            assert not conn.in_transaction
            assert schema_version(conn) == 0
            assert "notes" not in _table_names(conn)

    def test_failing_step_keeps_existing_data(self, db: Path) -> None:
        with closing(_connect(db)) as conn:
            migrate(conn, _notes_migrations()[:1], store="notes")
            conn.execute("INSERT INTO notes (body) VALUES ('precious')")
            conn.commit()

        def explode(conn: sqlite3.Connection) -> None:
            raise sqlite3.OperationalError("disk I/O error")

        steps = (*_notes_migrations()[:2], Migration(3, "explodes", explode))
        with closing(_connect(db)) as conn:
            with pytest.raises(sqlite3.OperationalError):
                migrate(conn, steps, store="notes")
            assert schema_version(conn) == 1
            assert column_names(conn, "notes") == {"body"}
            assert conn.execute("SELECT body FROM notes").fetchall() == [("precious",)]

    def test_step_that_ends_the_transaction_is_rejected(self, db: Path) -> None:
        def uses_executescript(conn: sqlite3.Connection) -> None:
            conn.executescript("CREATE TABLE notes (body TEXT);")

        steps = (Migration(1, "notes via executescript", uses_executescript),)
        with closing(_connect(db)) as conn:
            with pytest.raises(MigrationError, match="ended the migration transaction"):
                migrate(conn, steps, store="notes")
            assert schema_version(conn) == 0

    def test_newer_database_is_refused_untouched(self, db: Path) -> None:
        with closing(_connect(db)) as conn:
            migrate(conn, _notes_migrations(), store="notes")
            conn.execute("PRAGMA user_version = 7")
            conn.commit()
        with closing(_connect(db)) as conn:
            with pytest.raises(SchemaVersionError, match="schema version 7") as info:
                migrate(conn, _notes_migrations(), store="notes")
            assert str(db) in str(info.value)
            assert schema_version(conn) == 7

    def test_open_transaction_is_rejected(self, db: Path) -> None:
        with closing(_connect(db)) as conn:
            conn.execute("BEGIN")
            with pytest.raises(MigrationError, match="no open transaction"):
                migrate(conn, _notes_migrations(), store="notes")

    @pytest.mark.parametrize(
        ("versions", "message"),
        [
            ((), "no migration steps"),
            ((1, 3), "position 2 holds version 3"),
            ((2, 1), "position 1 holds version 2"),
        ],
    )
    def test_malformed_lists_are_rejected(
        self, db: Path, versions: tuple[int, ...], message: str
    ) -> None:
        steps = tuple(Migration(v, f"step {v}", execute_all()) for v in versions)
        with closing(_connect(db)) as conn:
            with pytest.raises(MigrationError, match=message):
                migrate(conn, steps, store="notes")

    def test_waiting_connection_skips_steps_another_one_applied(self, db: Path) -> None:
        """The version is re-read after the write lock is taken."""
        migrations = _notes_migrations()
        holder = _connect(db)
        holder.execute("BEGIN IMMEDIATE")

        waiter_calls: list[int] = []
        waiter_ready = threading.Event()
        outcome: dict[str, object] = {}

        def run_waiter() -> None:
            conn = sqlite3.connect(db, timeout=30)
            conn.set_trace_callback(
                lambda sql: waiter_ready.set() if sql == "BEGIN IMMEDIATE" else None
            )
            try:
                outcome["version"] = migrate(
                    conn, _notes_migrations(waiter_calls), store="notes"
                )
            except Exception as exc:  # pragma: no cover - reported below
                outcome["error"] = exc
            finally:
                conn.close()

        waiter = threading.Thread(target=run_waiter)
        waiter.start()
        assert waiter_ready.wait(10)
        # The waiter has read user_version 0 and now waits for the lock.
        for step in migrations:
            step.apply(holder)
        holder.execute(f"PRAGMA user_version = {len(migrations)}")
        holder.commit()
        holder.close()
        waiter.join(30)

        assert outcome == {"version": 3}
        assert waiter_calls == []


class TestBuildingBlocks:
    def test_add_columns_skips_existing_columns(self, db: Path) -> None:
        with closing(_connect(db)) as conn:
            conn.execute("CREATE TABLE notes (body TEXT, title TEXT)")
            add_columns("notes", [("title", "TEXT"), ("pinned", "INTEGER")])(conn)
            assert column_names(conn, "notes") == {"body", "title", "pinned"}

    @pytest.mark.parametrize(
        ("table", "column"),
        [("notes; DROP TABLE x", "ok"), ("notes", "bad name"), ("", "ok")],
    )
    def test_add_columns_rejects_non_identifiers(self, table: str, column: str) -> None:
        with pytest.raises(MigrationError, match="identifier"):
            add_columns(table, [(column, "TEXT")])

    def test_column_names_of_missing_table_is_empty(self, db: Path) -> None:
        with closing(_connect(db)) as conn:
            assert column_names(conn, "absent") == set()
