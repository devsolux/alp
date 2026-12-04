"""Versioned schema migrations for ALP's SQLite stores.

Each store that owns a SQLite file declares its schema history as
``MIGRATIONS``: a tuple of :class:`Migration` steps numbered 1, 2, 3, ... in
order. Opening the store calls :func:`migrate`, which applies the steps the
file has not seen yet inside one ``BEGIN IMMEDIATE`` transaction and records
the new version in ``PRAGMA user_version``. A failing step rolls the whole
upgrade back, so a database is never left between two versions. A file at
``user_version = 0`` is a new database: every step runs.

Writing steps
-------------
* Never edit, renumber or remove a released step. To change a schema, append
  a step with the next version number.
* Run SQL through ``conn.execute`` only. ``executescript`` and ``commit`` end
  the migration transaction early; :func:`migrate` detects that and fails.
* Never drop user data. Add tables, columns, indexes and triggers; if a
  change cannot be additive, copy the data into the new shape first.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass

logger = logging.getLogger(__name__)

Step = Callable[[sqlite3.Connection], None]

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class MigrationError(RuntimeError):
    """A migration list is malformed, or a step broke the migration transaction."""


class SchemaVersionError(MigrationError):
    """The database was written by a newer ALP release than this one."""


@dataclass(frozen=True)
class Migration:
    """One schema step. Once it has run, the database is at ``version``."""

    version: int
    description: str
    apply: Step


def schema_version(conn: sqlite3.Connection) -> int:
    """Return the database's ``PRAGMA user_version``."""
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def migrate(
    conn: sqlite3.Connection, migrations: Sequence[Migration], *, store: str
) -> int:
    """Bring the database behind *conn* up to the last step of *migrations*.

    *store* names the store in log lines and errors. Returns the version the
    database is at afterwards. Raises :class:`SchemaVersionError` if a newer
    ALP release has already migrated the file past the steps known here.
    """
    latest = _latest_version(migrations, store)
    current = schema_version(conn)
    if current == latest:
        return latest  # Up to date: no write lock taken.
    _refuse_newer(conn, current, latest, store)
    if conn.in_transaction:
        raise MigrationError(
            f"{store}: migrate() needs a connection with no open transaction"
        )

    conn.execute("BEGIN IMMEDIATE")
    try:
        # Another connection may have migrated the file while this one waited
        # for the write lock.
        current = schema_version(conn)
        _refuse_newer(conn, current, latest, store)
        if current == latest:
            conn.commit()
            return latest
        for step in migrations[current:]:
            step.apply(conn)
            if not conn.in_transaction:
                raise MigrationError(
                    f"{store}: migration {step.version} ({step.description}) "
                    "ended the migration transaction; run SQL through "
                    "conn.execute, not executescript or commit"
                )
        conn.execute(f"PRAGMA user_version = {latest:d}")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise

    if current == 0:
        logger.debug("%s: created schema version %d", store, latest)
    else:
        logger.info("%s: migrated schema from version %d to %d", store, current, latest)
    return latest


# ---------------------------------------------------------------------------
# Building blocks for steps
# ---------------------------------------------------------------------------


def execute_all(*statements: str) -> Step:
    """Return a step that runs each SQL statement in order, one per string."""

    def step(conn: sqlite3.Connection) -> None:
        for statement in statements:
            conn.execute(statement)

    return step


def column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    """Return the names of *table*'s columns (empty if the table is missing)."""
    rows = conn.execute(f"PRAGMA table_info({_identifier(table)})").fetchall()
    return {row[1] for row in rows}


def add_columns(table: str, columns: Sequence[tuple[str, str]]) -> Step:
    """Return a step that adds each ``(name, definition)`` column *table* lacks."""
    _identifier(table)
    for name, _ in columns:
        _identifier(name)

    def step(conn: sqlite3.Connection) -> None:
        existing = column_names(conn, table)
        for name, definition in columns:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    return step


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


def _latest_version(migrations: Sequence[Migration], store: str) -> int:
    if not migrations:
        raise MigrationError(f"{store}: no migration steps")
    for position, step in enumerate(migrations, start=1):
        if step.version != position:
            raise MigrationError(
                f"{store}: migration versions must run 1, 2, 3, ... in order; "
                f"position {position} holds version {step.version}"
            )
    return len(migrations)


def _refuse_newer(
    conn: sqlite3.Connection, current: int, latest: int, store: str
) -> None:
    if current <= latest:
        return
    location = _database_file(conn)
    where = f" ({location})" if location else ""
    raise SchemaVersionError(
        f"{store}{where}: the database is at schema version {current}, but "
        f"this ALP release knows versions up to {latest}. A newer ALP release "
        "wrote it; upgrade ALP to open it."
    )


def _database_file(conn: sqlite3.Connection) -> str:
    for _, name, path in conn.execute("PRAGMA database_list"):
        if name == "main":
            return str(path or "")
    return ""


def _identifier(name: str) -> str:
    if not _IDENTIFIER.fullmatch(name):
        raise MigrationError(f"not a plain SQL identifier: {name!r}")
    return name


__all__ = [
    "Migration",
    "MigrationError",
    "SchemaVersionError",
    "Step",
    "add_columns",
    "column_names",
    "execute_all",
    "migrate",
    "schema_version",
]
