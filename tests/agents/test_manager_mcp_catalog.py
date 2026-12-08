"""The MCP server catalog and per-agent grants in ``agents.db``."""

from __future__ import annotations

import pytest

from alp.agents.manager import AgentManager, McpConflict, McpNotFound


@pytest.fixture
def manager(tmp_path):
    mgr = AgentManager(str(tmp_path / "agents.db"))
    yield mgr
    mgr.close()


def _server(manager, server_id="s1", name="One", **kwargs):
    return manager.create_mcp_server(
        server_id=server_id,
        name=name,
        transport="stdio",
        config={"command": "prog", "args": []},
        **kwargs,
    )


def _code(excinfo) -> str:
    return excinfo.value.code


def test_create_defaults_to_active_revision_one(manager):
    row = _server(manager)
    assert row["active"] is True
    assert row["revision"] == 1
    assert manager.list_mcp_bindings(server_id="s1") == []


def test_names_are_unique_case_insensitively(manager):
    _server(manager)
    with pytest.raises(McpConflict) as excinfo:
        _server(manager, server_id="s2", name="ONE")
    assert _code(excinfo) == "name_taken"
    _server(manager, server_id="s2", name="Two")
    with pytest.raises(McpConflict):
        manager.update_mcp_server("s2", name="one")


def test_rename_keeps_bindings_and_revision(manager):
    agent = manager.create_agent("A", "simple")
    _server(manager)
    manager.upsert_mcp_binding(agent["id"], "s1")
    row, replaced = manager.update_mcp_server("s1", name="Renamed")
    assert row["name"] == "Renamed"
    assert row["revision"] == 1
    assert replaced is None
    assert manager.get_mcp_binding(agent["id"], "s1") is not None


def test_connection_secret_and_active_changes_bump_revision(manager):
    _server(manager, secret_ref="s1.a")
    row, _ = manager.update_mcp_server("s1", config={"command": "other", "args": []})
    assert row["revision"] == 2
    row, replaced = manager.update_mcp_server("s1", secret_ref="s1.b")
    assert (row["revision"], replaced) == (3, "s1.a")
    row, _ = manager.update_mcp_server("s1", active=False)
    assert (row["revision"], row["active"]) == (4, False)
    # No-op updates change nothing.
    row, _ = manager.update_mcp_server(
        "s1", config={"command": "other", "args": []}, active=False
    )
    assert row["revision"] == 4


def test_expected_revision_detects_concurrent_edits(manager):
    _server(manager)
    manager.update_mcp_server("s1", expected_revision=1, active=False)
    with pytest.raises(McpConflict) as excinfo:
        manager.update_mcp_server("s1", expected_revision=1, active=True)
    assert _code(excinfo) == "revision_conflict"


def test_deactivation_keeps_config_and_bindings(manager):
    agent = manager.create_agent("A", "simple")
    _server(manager)
    manager.upsert_mcp_binding(agent["id"], "s1")
    manager.update_mcp_server("s1", active=False)
    assert manager.get_mcp_server("s1")["config"]["command"] == "prog"
    assert manager.get_mcp_binding(agent["id"], "s1")["active"] is True
    assert manager.mcp_grant_state(agent["id"], "s1") is None
    manager.update_mcp_server("s1", active=True)
    assert manager.mcp_grant_state(agent["id"], "s1") is not None


def test_create_and_attach_is_atomic(manager):
    agent = manager.create_agent("A", "simple")
    _server(manager, attach_agent_id=agent["id"], tool_selection=["b", "a", "a"])
    binding = manager.get_mcp_binding(agent["id"], "s1")
    assert binding["active"] is True
    assert binding["tool_selection"] == ["a", "b"]

    with pytest.raises(McpNotFound):
        _server(manager, server_id="s2", name="Two", attach_agent_id="missing")
    assert manager.get_mcp_server("s2") is None

    manager.delete_agent(agent["id"])
    with pytest.raises(McpConflict) as excinfo:
        _server(manager, server_id="s3", name="Three", attach_agent_id=agent["id"])
    assert _code(excinfo) == "agent_archived"
    assert manager.get_mcp_server("s3") is None


def test_binding_upsert_and_selection_semantics(manager):
    agent = manager.create_agent("A", "simple")
    _server(manager)
    binding, created = manager.upsert_mcp_binding(agent["id"], "s1")
    assert created and binding["active"] and binding["tool_selection"] is None

    binding, created = manager.upsert_mcp_binding(agent["id"], "s1", tool_selection=[])
    assert not created
    assert binding["tool_selection"] == []  # empty selection is not "all"
    binding, _ = manager.upsert_mcp_binding(agent["id"], "s1", active=False)
    assert binding["active"] is False
    assert binding["tool_selection"] == []  # untouched
    binding, _ = manager.upsert_mcp_binding(agent["id"], "s1", tool_selection=None)
    assert binding["tool_selection"] is None


def test_binding_requires_existing_server_and_live_agent(manager):
    agent = manager.create_agent("A", "simple")
    with pytest.raises(McpNotFound) as excinfo:
        manager.upsert_mcp_binding(agent["id"], "nope")
    assert _code(excinfo) == "server_not_found"
    _server(manager)
    with pytest.raises(McpNotFound):
        manager.upsert_mcp_binding("nope", "s1")


def test_one_server_many_agents_and_detach_is_scoped(manager):
    a = manager.create_agent("A", "simple")
    b = manager.create_agent("B", "simple")
    _server(manager)
    _server(manager, server_id="s2", name="Two")
    for agent in (a, b):
        manager.upsert_mcp_binding(agent["id"], "s1")
    manager.upsert_mcp_binding(a["id"], "s2")

    assert manager.delete_mcp_binding(a["id"], "s1") is True
    assert manager.delete_mcp_binding(a["id"], "s1") is False
    assert manager.get_mcp_binding(b["id"], "s1") is not None
    assert manager.get_mcp_binding(a["id"], "s2") is not None


def test_delete_server_removes_all_its_bindings(manager):
    a = manager.create_agent("A", "simple")
    b = manager.create_agent("B", "simple")
    _server(manager, secret_ref="s1.x")
    manager.upsert_mcp_binding(a["id"], "s1")
    manager.upsert_mcp_binding(b["id"], "s1")
    removed, agent_ids = manager.delete_mcp_server("s1")
    assert removed["secret_ref"] == "s1.x"
    assert sorted(agent_ids) == sorted([a["id"], b["id"]])
    assert manager.list_mcp_bindings() == []
    assert manager.mcp_secret_refs() == set()
    with pytest.raises(McpNotFound):
        manager.delete_mcp_server("s1")


@pytest.mark.parametrize("archive", ["delete_agent", "update_status"])
def test_archiving_an_agent_drops_its_grants(manager, archive):
    agent = manager.create_agent("A", "simple")
    other = manager.create_agent("B", "simple")
    _server(manager)
    manager.upsert_mcp_binding(agent["id"], "s1", active=False)
    manager.upsert_mcp_binding(other["id"], "s1")
    assert manager.mcp_grant_state(other["id"], "s1") is not None
    if archive == "delete_agent":
        manager.delete_agent(agent["id"])
    else:
        manager.update_agent(agent["id"], status="archived")
    assert manager.mcp_grant_state(agent["id"], "s1") is None
    assert manager.get_mcp_binding(other["id"], "s1") is not None
    # An archived agent's settings cannot change.
    with pytest.raises(McpConflict) as excinfo:
        manager.upsert_mcp_binding(agent["id"], "s1")
    assert _code(excinfo) == "agent_archived"
    # A resumed agent keeps the server it turned off.
    manager.resume_agent(agent["id"])
    assert manager.mcp_grant_state(agent["id"], "s1") is None
    manager.upsert_mcp_binding(agent["id"], "s1", active=True)
    assert manager.mcp_grant_state(agent["id"], "s1") is not None


def test_grant_state_requires_every_condition(manager):
    agent = manager.create_agent("A", "simple")
    _server(manager)
    # Every active server is granted by default, with every tool.
    default = manager.mcp_grant_state(agent["id"], "s1")
    assert default["id"] == "s1"
    assert default["tool_selection"] is None
    manager.upsert_mcp_binding(agent["id"], "s1", tool_selection=["echo"])
    grant = manager.mcp_grant_state(agent["id"], "s1")
    assert grant["id"] == "s1"
    assert grant["tool_selection"] == ["echo"]
    manager.upsert_mcp_binding(agent["id"], "s1", active=False)
    assert manager.mcp_grant_state(agent["id"], "s1") is None
