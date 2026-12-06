"""Shared checks for the per-store schema migration tests.

Every store must pass these checks: a fresh file gets the store's schema at
the latest version, a second run changes nothing, and a file written by a
newer release (a higher ``user_version``) is refused. Once a store appends a
second step, its tests also cover an upgrade from every earlier version.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, Protocol

import pytest

from alp.core.sqlite_migrations import (
    Migration,
    SchemaVersionError,
    migrate,
    schema_version,
)


class _Closeable(Protocol):
    def close(self) -> None: ...


OpenStore = Callable[[Path], _Closeable]


def version_of(db: Path) -> int:
    with closing(sqlite3.connect(db)) as conn:
        return schema_version(conn)


def table_columns(db: Path) -> dict[str, list[str]]:
    """Column names, in order, of every ordinary and virtual table.

    FTS5 shadow tables and SQLite's own tables are left out.
    """
    with closing(sqlite3.connect(db)) as conn:
        names = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM pragma_table_list "
                "WHERE schema = 'main' AND type IN ('table', 'virtual') "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        return {
            name: [row[1] for row in conn.execute(f"PRAGMA table_info({name})")]
            for name in names
        }


def schema_shape(db: Path) -> dict[str, Any]:
    """Every table's columns by name, plus the names of indexes and triggers."""
    with closing(sqlite3.connect(db)) as conn:
        objects = conn.execute(
            "SELECT type, name FROM sqlite_master "
            "WHERE name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        tables = {
            name: {
                row[1]: (str(row[2]).upper(), row[3], row[4], row[5], row[6])
                for row in conn.execute(f"PRAGMA table_xinfo({name})")
            }
            for kind, name in objects
            if kind == "table"
        }
    others = sorted((kind, name) for kind, name in objects if kind != "table")
    return {"tables": tables, "objects": others}


def snapshot(db: Path) -> dict[str, Any]:
    """Schema shape, schema version and every row of every ordinary table."""
    with closing(sqlite3.connect(db)) as conn:
        names = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' "
                "AND sql NOT LIKE 'CREATE VIRTUAL TABLE%' ORDER BY name"
            )
        ]
        rows = {
            # Sorted in Python: FTS5 shadow tables are WITHOUT ROWID.
            name: sorted(conn.execute(f"SELECT * FROM {name}").fetchall(), key=repr)
            for name in names
        }
        version = schema_version(conn)
    return {"shape": schema_shape(db), "version": version, "rows": rows}


def traced_migrate(
    db: Path, migrations: Sequence[Migration], store: str
) -> tuple[int, list[str]]:
    """Run ``migrate`` on a fresh connection; return the version and the SQL run."""
    statements: list[str] = []
    with closing(sqlite3.connect(db)) as conn:
        conn.set_trace_callback(statements.append)
        version = migrate(conn, migrations, store=store)
    return version, statements


def assert_fresh_schema(
    db: Path,
    open_store: OpenStore,
    migrations: Sequence[Migration],
    tables: Mapping[str, Sequence[str]],
) -> None:
    """A new file gets exactly *tables* (name -> columns in order)."""
    assert not db.exists()
    open_store(db).close()
    assert version_of(db) == len(migrations)
    assert table_columns(db) == {name: list(cols) for name, cols in tables.items()}


def assert_second_run_is_a_no_op(
    db: Path, open_store: OpenStore, migrations: Sequence[Migration], store: str
) -> None:
    open_store(db).close()
    before = snapshot(db)

    version, statements = traced_migrate(db, migrations, store)
    assert version == len(migrations)
    assert statements == ["PRAGMA user_version"]

    open_store(db).close()
    assert snapshot(db) == before


def assert_newer_version_is_refused(
    db: Path, open_store: OpenStore, migrations: Sequence[Migration]
) -> None:
    """A file a newer release migrated past the known steps does not open."""
    open_store(db).close()
    newer = len(migrations) + 1
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(f"PRAGMA user_version = {newer:d}")
    before = snapshot(db)

    with pytest.raises(SchemaVersionError, match=f"schema version {newer}"):
        open_store(db)

    assert snapshot(db) == before
