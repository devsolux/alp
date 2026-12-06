"""Schema of the security audit log (audit.db)."""

from __future__ import annotations

from pathlib import Path

from alp.security.audit import MIGRATIONS, AuditLogger
from tests.core.sqlite_migration_checks import (
    assert_fresh_schema,
    assert_newer_version_is_refused,
    assert_second_run_is_a_no_op,
    version_of,
)

_TABLES = {
    "security_events": [
        "id",
        "timestamp",
        "event_type",
        "findings_json",
        "content_preview",
        "action_taken",
        "row_hash",
        "prev_hash",
    ],
}


def _open(db: Path) -> AuditLogger:
    return AuditLogger(db_path=db)


def test_fresh_database_has_the_version_1_schema(tmp_path: Path) -> None:
    db = tmp_path / "audit.db"
    assert_fresh_schema(db, _open, MIGRATIONS, _TABLES)
    assert version_of(db) == 1


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(tmp_path / "audit.db", _open, MIGRATIONS, "audit")


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "audit.db", _open, MIGRATIONS)
