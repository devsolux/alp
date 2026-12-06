"""Schema of the spec-search learning-session store (sessions.db)."""

from __future__ import annotations

from pathlib import Path

from alp.learning.spec_search.storage.session_store import MIGRATIONS, SessionStore
from tests.core.sqlite_migration_checks import (
    assert_fresh_schema,
    assert_newer_version_is_refused,
    assert_second_run_is_a_no_op,
    version_of,
)

_TABLES = {
    "edit_outcomes": [
        "id",
        "session_id",
        "edit_id",
        "pillar",
        "op",
        "target",
        "risk_tier",
        "status",
        "benchmark_delta",
        "cluster_deltas",
        "rationale",
        "error",
        "applied_at",
    ],
    "learning_sessions": [
        "id",
        "parent_session_id",
        "trigger",
        "trigger_metadata",
        "status",
        "autonomy_mode",
        "started_at",
        "ended_at",
        "diagnosis_path",
        "plan_path",
        "benchmark_before",
        "benchmark_after",
        "git_checkpoint_pre",
        "git_checkpoint_post",
        "teacher_tokens",
        "error",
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
        tmp_path / "sessions.db", _open, MIGRATIONS, "spec-search sessions"
    )


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "sessions.db", _open, MIGRATIONS)
