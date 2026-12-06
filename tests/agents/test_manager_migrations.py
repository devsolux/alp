"""Schema of the persistent agent manager (agents.db)."""

from __future__ import annotations

from pathlib import Path

from alp.agents.manager import MIGRATIONS, AgentManager
from tests.core.sqlite_migration_checks import (
    assert_fresh_schema,
    assert_newer_version_is_refused,
    assert_second_run_is_a_no_op,
    version_of,
)

_TABLES = {
    "agent_checkpoints": [
        "id",
        "agent_id",
        "tick_id",
        "conversation_state",
        "tool_state",
        "created_at",
    ],
    "agent_learning_log": [
        "id",
        "agent_id",
        "event_type",
        "description",
        "data",
        "created_at",
    ],
    "agent_messages": [
        "id",
        "agent_id",
        "direction",
        "content",
        "mode",
        "status",
        "created_at",
        "tool_calls",
    ],
    "agent_tasks": [
        "id",
        "agent_id",
        "description",
        "status",
        "progress_json",
        "findings_json",
        "created_at",
    ],
    "channel_bindings": [
        "id",
        "agent_id",
        "channel_type",
        "config_json",
        "session_id",
        "routing_mode",
    ],
    "managed_agents": [
        "id",
        "name",
        "agent_type",
        "config_json",
        "status",
        "summary_memory",
        "created_at",
        "updated_at",
        "total_tokens",
        "total_runs",
        "last_run_at",
        "last_activity_at",
        "stall_retries",
        "current_activity",
        "input_tokens",
        "output_tokens",
    ],
}


def _open(db: Path) -> AgentManager:
    return AgentManager(str(db))


def test_fresh_database_has_the_version_1_schema(tmp_path: Path) -> None:
    db = tmp_path / "agents.db"
    assert_fresh_schema(db, _open, MIGRATIONS, _TABLES)
    assert version_of(db) == 1


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(tmp_path / "agents.db", _open, MIGRATIONS, "agents")


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "agents.db", _open, MIGRATIONS)
