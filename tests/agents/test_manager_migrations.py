"""Schema of the persistent agent manager (agents.db)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from alp.agents.manager import MIGRATIONS, AgentManager
from alp.core.sqlite_migrations import migrate
from tests.core.sqlite_migration_checks import (
    assert_fresh_schema,
    assert_newer_version_is_refused,
    assert_second_run_is_a_no_op,
    schema_shape,
    snapshot,
    table_columns,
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
    "mcp_servers": [
        "id",
        "name",
        "transport",
        "config_json",
        "secret_ref",
        "active",
        "revision",
        "created_at",
        "updated_at",
    ],
    "agent_mcp_bindings": [
        "agent_id",
        "server_id",
        "active",
        "tool_selection",
        "created_at",
        "updated_at",
    ],
}

_V1_TABLES = {
    name: cols
    for name, cols in _TABLES.items()
    if name not in {"mcp_servers", "agent_mcp_bindings"}
}

_V2_INDEXES = {
    ("index", "idx_mcp_servers_name"),
    ("index", "idx_agent_mcp_bindings_server"),
}


def _open(db: Path) -> AgentManager:
    return AgentManager(str(db))


def _write_version(db: Path, version: int) -> None:
    """Create *db* the way the release at schema *version* left it."""
    with closing(sqlite3.connect(db)) as conn:
        assert migrate(conn, MIGRATIONS[:version], store="agents") == version


def test_fresh_database_has_the_version_2_schema(tmp_path: Path) -> None:
    db = tmp_path / "agents.db"
    assert_fresh_schema(db, _open, MIGRATIONS, _TABLES)
    assert version_of(db) == 2
    assert _V2_INDEXES <= set(schema_shape(db)["objects"])


@pytest.mark.parametrize("version", range(1, len(MIGRATIONS)))
def test_upgrade_from_every_earlier_version_matches_a_fresh_file(
    tmp_path: Path, version: int
) -> None:
    fresh = tmp_path / "fresh.db"
    _open(fresh).close()

    db = tmp_path / "agents.db"
    _write_version(db, version)
    assert version_of(db) == version

    _open(db).close()

    assert version_of(db) == len(MIGRATIONS)
    assert schema_shape(db) == schema_shape(fresh)


def test_upgrade_from_version_1_keeps_agents_and_adds_mcp_tables(
    tmp_path: Path,
) -> None:
    db = tmp_path / "agents.db"
    _write_version(db, 1)
    assert table_columns(db) == {k: list(v) for k, v in _V1_TABLES.items()}
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO managed_agents (id, name, agent_type, config_json, status, "
            "created_at, updated_at) VALUES ('a1', 'Agent A', 'simple', '{}', "
            "'idle', 1.0, 1.0)"
        )
    before_rows = snapshot(db)["rows"]["managed_agents"]

    manager = _open(db)
    try:
        assert manager.get_agent("a1")["name"] == "Agent A"
        server = manager.create_mcp_server(
            server_id="s1",
            name="One",
            transport="stdio",
            config={"command": "prog", "args": []},
            attach_agent_id="a1",
        )
        assert server["revision"] == 1
        assert [b["server_id"] for b in manager.list_mcp_bindings(agent_id="a1")] == [
            "s1"
        ]
    finally:
        manager.close()

    after = snapshot(db)
    assert after["version"] == 2
    assert after["rows"]["managed_agents"] == before_rows
    assert table_columns(db) == {k: list(v) for k, v in _TABLES.items()}


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(tmp_path / "agents.db", _open, MIGRATIONS, "agents")


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "agents.db", _open, MIGRATIONS)
