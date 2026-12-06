"""Schema of the knowledge store (knowledge.db)."""

from __future__ import annotations

from pathlib import Path

from alp.connectors.store import MIGRATIONS, KnowledgeStore
from tests.core.sqlite_migration_checks import (
    assert_fresh_schema,
    assert_newer_version_is_refused,
    assert_second_run_is_a_no_op,
    version_of,
)

_TABLES = {
    "knowledge_chunks": [
        "id",
        "doc_id",
        "content",
        "source",
        "doc_type",
        "title",
        "author",
        "participants",
        "timestamp",
        "thread_id",
        "url",
        "metadata",
        "chunk_index",
        "created_at",
        "source_id",
        "participants_raw",
        "channel",
        "embedding",
        "embedding_model_version",
        "content_hash",
        "deleted_at",
        "last_synced",
    ],
    "knowledge_fts": [
        "content",
        "title",
        "author",
    ],
}


def _open(db: Path) -> KnowledgeStore:
    return KnowledgeStore(db)


def test_fresh_database_has_the_version_1_schema(tmp_path: Path) -> None:
    db = tmp_path / "knowledge.db"
    assert_fresh_schema(db, _open, MIGRATIONS, _TABLES)
    assert version_of(db) == 1


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(
        tmp_path / "knowledge.db", _open, MIGRATIONS, "knowledge"
    )


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "knowledge.db", _open, MIGRATIONS)
