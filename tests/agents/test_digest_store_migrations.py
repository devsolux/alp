"""Schema of the morning digest store (digest.db)."""

from __future__ import annotations

from pathlib import Path

from alp.agents.digest_store import MIGRATIONS, DigestStore
from tests.core.sqlite_migration_checks import (
    assert_fresh_schema,
    assert_newer_version_is_refused,
    assert_second_run_is_a_no_op,
    version_of,
)

_TABLES = {
    "digests": [
        "id",
        "text",
        "audio_path",
        "sections",
        "sources_used",
        "generated_at",
        "model_used",
        "voice_used",
        "quality_score",
        "evaluator_feedback",
    ],
}


def _open(db: Path) -> DigestStore:
    return DigestStore(str(db))


def test_fresh_database_has_the_version_1_schema(tmp_path: Path) -> None:
    db = tmp_path / "digest.db"
    assert_fresh_schema(db, _open, MIGRATIONS, _TABLES)
    assert version_of(db) == 1


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(tmp_path / "digest.db", _open, MIGRATIONS, "digest")


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "digest.db", _open, MIGRATIONS)
