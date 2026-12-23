"""Schema of the sync checkpoint database (sync_state.db)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from alp.connectors.pipeline import IngestionPipeline
from alp.connectors.store import KnowledgeStore
from alp.connectors.sync_engine import MIGRATIONS, SyncEngine
from alp.core.sqlite_migrations import migrate
from tests.core.sqlite_migration_checks import (
    assert_fresh_schema,
    assert_newer_version_is_refused,
    assert_second_run_is_a_no_op,
    schema_shape,
    snapshot,
    version_of,
)

_TABLES = {
    "sync_state": [
        "connector_id",
        "items_synced",
        "cursor",
        "last_sync",
        "error",
        "run_started_at",
    ],
}

# The table as ALP 1.0.0 created it, without a schema version.
_RELEASED_1_0_0 = """
CREATE TABLE IF NOT EXISTS sync_state (
    connector_id  TEXT PRIMARY KEY,
    items_synced  INTEGER NOT NULL DEFAULT 0,
    cursor        TEXT,
    last_sync     TEXT,
    error         TEXT
);
"""
_SYNCED = "2026-10-01T08:00:00+00:00"
_ROWS = [
    # connector_id, items_synced, cursor, last_sync, error
    ("obsidian", 12, None, _SYNCED, None),
    ("gdrive", 100, "page-2", _SYNCED, "network down"),
    ("gmail", 200, "page-3", None, None),  # the process was killed
    ("dropbox", 7, "changes-since", _SYNCED, None),
    ("outlook", 9, "delta-link", _SYNCED, "HTTP 503"),
    ("whatsapp", 3, None, _SYNCED, None),
]


def _open(db: Path) -> SyncEngine:
    pipeline = IngestionPipeline(KnowledgeStore(db_path=":memory:"))
    return SyncEngine(pipeline, state_db=str(db))


def _database_at(db: Path, version: int) -> None:
    """Write *db* as a release at *version* left it (0: ALP 1.0.0)."""
    with closing(sqlite3.connect(db)) as conn:
        if version:
            migrate(conn, MIGRATIONS[:version], store="sync_state")
        else:
            conn.execute(_RELEASED_1_0_0)
        conn.executemany(
            "INSERT INTO sync_state (connector_id, items_synced, cursor, last_sync,"
            " error) VALUES (?, ?, ?, ?, ?)",
            _ROWS,
        )
        conn.commit()


def test_fresh_database_has_the_current_schema(tmp_path: Path) -> None:
    db = tmp_path / "sync_state.db"
    assert_fresh_schema(db, _open, MIGRATIONS, _TABLES)
    assert version_of(db) == 3


@pytest.mark.parametrize("version", range(len(MIGRATIONS)))
def test_upgrade_from_every_earlier_version(tmp_path: Path, version: int) -> None:
    fresh = tmp_path / "fresh.db"
    _open(fresh).close()
    db = tmp_path / "sync_state.db"
    _database_at(db, version)

    with _open(db) as engine:
        checkpoints = {row[0]: engine.get_checkpoint(row[0]) for row in _ROWS}

    assert version_of(db) == len(MIGRATIONS)
    assert schema_shape(db) == schema_shape(fresh)
    for connector_id, items, _cursor, _last_sync, error in _ROWS:
        assert checkpoints[connector_id]["items_synced"] == items
        assert checkpoints[connector_id]["error"] == error
        assert checkpoints[connector_id]["run_started_at"] is None
    # When these interrupted runs started is unknown: read from `since` again.
    assert checkpoints["gdrive"]["cursor"] is None
    assert checkpoints["gmail"]["cursor"] is None
    # A "changes since" cursor misses nothing.
    assert checkpoints["dropbox"]["cursor"] == "changes-since"
    assert checkpoints["outlook"]["cursor"] == "delta-link"
    # Every WhatsApp export is read once more; the other watermarks stay.
    assert checkpoints["whatsapp"]["last_sync"] is None
    for connector_id in ("obsidian", "gdrive", "dropbox", "outlook"):
        assert checkpoints[connector_id]["last_sync"] == _SYNCED

    # Opening the upgraded file again changes nothing.
    before = snapshot(db)
    _open(db).close()
    assert snapshot(db) == before


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(
        tmp_path / "sync_state.db", _open, MIGRATIONS, "sync_state"
    )


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "sync_state.db", _open, MIGRATIONS)
