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
        "revision",
        "tick_token",
        "pause_pending",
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
    "agent_config_revisions": [
        "agent_id",
        "revision",
        "actor",
        "summary_json",
        "created_at",
    ],
    "agent_config_mcp_grants": [
        "agent_id",
        "server_name",
        "active",
        "tool_selection",
        "created_at",
        "updated_at",
    ],
    "agent_connector_grants": [
        "agent_id",
        "connector_id",
        "active",
        "tool_selection",
        "search",
        "created_at",
        "updated_at",
    ],
    "agent_skill_assignments": [
        "agent_id",
        "skill_id",
        "active",
        "created_at",
        "updated_at",
    ],
    "agent_skill_mcp_slots": ["agent_id", "skill_id", "slot", "server_id"],
    "teams": [
        "id",
        "name",
        "description",
        "lead_agent_id",
        "status",
        "revision",
        "settings_json",
        "schedule_type",
        "schedule_value",
        "schedule_task",
        "created_at",
        "updated_at",
    ],
    "team_members": [
        "team_id",
        "agent_id",
        "role",
        "description",
        "tool_scope",
        "share_context",
        "leads_team_id",
        "active",
        "created_at",
        "updated_at",
    ],
    "team_revisions": ["team_id", "revision", "actor", "changes_json", "created_at"],
    "team_runs": [
        "id",
        "team_id",
        "team_revision",
        "lead_agent_id",
        "actor",
        "trigger",
        "owner",
        "idempotency_key",
        "request_digest",
        "task",
        "status",
        "reason",
        "result",
        "tokens_used",
        "delegations",
        "trace_id",
        "started_at",
        "ended_at",
    ],
    "team_delegations": [
        "id",
        "run_id",
        "parent_id",
        "team_id",
        "from_agent_id",
        "agent_id",
        "depth",
        "task",
        "context",
        "status",
        "reason",
        "result",
        "tokens_reserved",
        "tokens_used",
        "trace_id",
        "started_at",
        "ended_at",
    ],
}

_V5_COLUMNS = {"tick_token", "pause_pending"}

_V4 = {
    name: [c for c in cols if not (name == "managed_agents" and c in _V5_COLUMNS)]
    for name, cols in _TABLES.items()
}

_V4_TABLES = {
    "teams",
    "team_members",
    "team_revisions",
    "team_runs",
    "team_delegations",
}

_V3 = {name: cols for name, cols in _V4.items() if name not in _V4_TABLES}

_V3_TABLES = {
    "agent_config_revisions",
    "agent_config_mcp_grants",
    "agent_connector_grants",
    "agent_skill_assignments",
    "agent_skill_mcp_slots",
}

_V2_TABLES = {
    name: [c for c in cols if not (name == "managed_agents" and c == "revision")]
    for name, cols in _V3.items()
    if name not in _V3_TABLES
}

_V1_TABLES = {
    name: cols
    for name, cols in _V2_TABLES.items()
    if name not in {"mcp_servers", "agent_mcp_bindings"}
}

_INDEXES = {
    ("index", "idx_mcp_servers_name"),
    ("index", "idx_agent_mcp_bindings_server"),
    ("index", "idx_agent_skill_assignments_skill"),
    ("index", "idx_agent_skill_mcp_slots_server"),
    ("index", "idx_teams_lead"),
    ("index", "idx_team_members_agent"),
    ("index", "idx_team_runs_team"),
    ("index", "idx_team_runs_status"),
    ("index", "idx_team_runs_idempotency"),
    ("index", "idx_team_delegations_run"),
    ("index", "idx_team_delegations_parent"),
    ("index", "idx_team_delegations_status"),
}


def _open(db: Path) -> AgentManager:
    return AgentManager(str(db))


def _write_version(db: Path, version: int) -> None:
    """Create *db* the way the release at schema *version* left it."""
    with closing(sqlite3.connect(db)) as conn:
        assert migrate(conn, MIGRATIONS[:version], store="agents") == version


def test_fresh_database_has_the_version_5_schema(tmp_path: Path) -> None:
    db = tmp_path / "agents.db"
    assert_fresh_schema(db, _open, MIGRATIONS, _TABLES)
    assert version_of(db) == 5
    assert _INDEXES <= set(schema_shape(db)["objects"])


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
    assert after["version"] == len(MIGRATIONS)
    # The upgrade appends the revision, the tick's token and the waiting pause;
    # attaching the server above was the agent's first change (revision 2, new
    # updated_at).
    rows = after["rows"]["managed_agents"]
    assert [row[:7] + row[8:-3] for row in rows] == [
        row[:7] + row[8:] for row in before_rows
    ]
    assert [row[-3:] for row in rows] == [(2, "", 0)]
    assert table_columns(db) == {k: list(v) for k, v in _TABLES.items()}


def test_upgrade_from_version_2_keeps_grants_and_starts_revisions(
    tmp_path: Path,
) -> None:
    db = tmp_path / "agents.db"
    _write_version(db, 2)
    assert table_columns(db) == {k: list(v) for k, v in _V2_TABLES.items()}
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO managed_agents (id, name, agent_type, config_json, status, "
            "created_at, updated_at) VALUES ('a1', 'Agent A', 'simple', '{}', "
            "'idle', 1.0, 1.0)"
        )
        conn.execute(
            "INSERT INTO mcp_servers (id, name, transport, config_json, active, "
            "revision, created_at, updated_at) VALUES ('s1', 'One', 'stdio', "
            "'{}', 1, 1, 1.0, 1.0)"
        )
        conn.execute(
            "INSERT INTO agent_mcp_bindings (agent_id, server_id, active, "
            "tool_selection, created_at, updated_at) VALUES ('a1', 's1', 1, "
            "'[\"echo\"]', 1.0, 1.0)"
        )

    manager = _open(db)
    try:
        agent = manager.get_agent("a1")
        assert agent["revision"] == 1
        # The explicit v2 grant still grants exactly what it did.
        assert manager.mcp_grant_state("a1", "s1")["tool_selection"] == ["echo"]
        assert manager.agents_without_grants() == []
    finally:
        manager.close()
    assert table_columns(db) == {k: list(v) for k, v in _TABLES.items()}


def test_upgrade_from_version_3_keeps_grants_and_adds_teams(
    tmp_path: Path,
) -> None:
    db = tmp_path / "agents.db"
    _write_version(db, 3)
    assert table_columns(db) == {k: list(v) for k, v in _V3.items()}
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO managed_agents (id, name, agent_type, config_json, status, "
            "created_at, updated_at, revision) VALUES ('a1', 'Agent A', 'simple', "
            "'{}', 'idle', 1.0, 1.0, 3)"
        )
        conn.execute(
            "INSERT INTO agent_connector_grants (agent_id, connector_id, active, "
            "tool_selection, search, created_at, updated_at) VALUES ('a1', "
            "'gmail', 1, NULL, 0, 1.0, 1.0)"
        )
    before = snapshot(db)["rows"]

    manager = _open(db)
    try:
        assert manager.get_agent("a1")["revision"] == 3
        assert manager.connector_grant("a1", "gmail")["search"] is False
        with manager.reading() as conn:
            assert conn.execute("SELECT COUNT(*) FROM teams").fetchone()[0] == 0
    finally:
        manager.close()
    after = snapshot(db)
    assert after["version"] == len(MIGRATIONS)
    assert after["rows"]["managed_agents"] == [
        (*row, "", 0) for row in before["managed_agents"]
    ]
    assert after["rows"]["agent_connector_grants"] == before["agent_connector_grants"]
    assert table_columns(db) == {k: list(v) for k, v in _TABLES.items()}


@pytest.mark.parametrize("status", ["idle", "paused", "running"])
def test_upgrade_from_version_4_keeps_the_status_and_adds_the_tick_owner(
    tmp_path: Path, status: str
) -> None:
    db = tmp_path / "agents.db"
    _write_version(db, 4)
    assert table_columns(db) == {k: list(v) for k, v in _V4.items()}
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO managed_agents (id, name, agent_type, config_json, status, "
            "created_at, updated_at, revision) VALUES ('a1', 'Agent A', 'simple', "
            "'{}', ?, 1.0, 1.0, 3)",
            (status,),
        )
    before = snapshot(db)["rows"]["managed_agents"]

    manager = _open(db)
    try:
        agent = manager.get_agent("a1")
        assert (agent["status"], agent["pause_pending"]) == (status, False)
        assert snapshot(db)["rows"]["managed_agents"] == [
            (*row, "", 0) for row in before
        ]
        manager.end_tick("a1", manager.start_tick("a1"))
        ended = "paused" if status == "paused" else "idle"
        assert manager.get_agent("a1")["status"] == ended
    finally:
        manager.close()
    assert table_columns(db) == {k: list(v) for k, v in _TABLES.items()}


def test_migrating_twice_is_a_no_op(tmp_path: Path) -> None:
    assert_second_run_is_a_no_op(tmp_path / "agents.db", _open, MIGRATIONS, "agents")


def test_newer_schema_version_is_refused(tmp_path: Path) -> None:
    assert_newer_version_is_refused(tmp_path / "agents.db", _open, MIGRATIONS)
