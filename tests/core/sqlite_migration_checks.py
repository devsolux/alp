"""Shared checks for the per-store schema migration tests.

Every store must pass these checks: a fresh file reaches the latest version,
a file at any earlier version upgrades to exactly the schema of a fresh one,
and a second run changes nothing. A file at ``user_version = 0`` is a new
database, so the upgrade check starts from version 1.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, Protocol

from alp.core.sqlite_migrations import Migration, migrate, schema_version


class _Closeable(Protocol):
    def close(self) -> None: ...


OpenStore = Callable[[Path], _Closeable]


def version_of(db: Path) -> int:
    with closing(sqlite3.connect(db)) as conn:
        return schema_version(conn)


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


def assert_fresh_database_is_current(
    db: Path, open_store: OpenStore, migrations: Sequence[Migration]
) -> None:
    assert not db.exists()
    open_store(db).close()
    assert version_of(db) == len(migrations)


def assert_upgrades_from_every_version(
    tmp_path: Path,
    open_store: OpenStore,
    migrations: Sequence[Migration],
    store: str,
) -> None:
    """A file at each version 1 .. latest-1 upgrades to a fresh file's schema.

    Each file is built with the first k steps only, then opened with the real
    store, which must run the remaining steps.
    """
    latest = len(migrations)
    assert latest > 1, f"{store} has a single schema version; nothing to upgrade"
    fresh = tmp_path / "fresh.db"
    open_store(fresh).close()
    expected = schema_shape(fresh)

    for k in range(1, latest):
        db = tmp_path / f"from-v{k}.db"
        with closing(sqlite3.connect(db)) as conn:
            assert migrate(conn, migrations[:k], store=store) == k

        open_store(db).close()

        assert version_of(db) == latest, f"upgrade from version {k}"
        assert schema_shape(db) == expected, f"upgrade from version {k}"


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
