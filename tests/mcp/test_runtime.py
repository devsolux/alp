"""McpRuntime with real stdio MCP servers: grants, naming, health and safety."""

from __future__ import annotations

import sys
import threading
import time

import pytest

from alp.agents.grants import AgentChanges, ConfigMcpChange
from alp.agents.manager import AgentManager
from alp.mcp.policy import McpPolicy
from alp.mcp.runtime import (
    RETRY_BACKOFF_SECONDS,
    TOOLS_TTL_SECONDS,
    ConfigServer,
    McpRuntime,
    managed_tool_name,
)
from alp.mcp.specs import ServerSecrets, build_spec
from tests.mcp.mcp_env import ALPHA_ECHO, ALPHA_SHOUT, BETA_ECHO, FAKE_SERVER, Env


@pytest.fixture
def env(tmp_path):
    environment = Env(tmp_path)
    yield environment
    environment.close()


def test_two_servers_with_echo_route_to_the_right_server(env):
    a_tools = env.tools(env.a)
    assert set(a_tools) == {ALPHA_ECHO, ALPHA_SHOUT, BETA_ECHO}
    assert a_tools[ALPHA_ECHO].execute(text="1").content == "alpha:echo:1"
    assert a_tools[BETA_ECHO].execute(text="2").content == "beta:echo:2"

    b_tools = env.tools(env.b)
    assert set(b_tools) == {BETA_ECHO}
    assert b_tools[BETA_ECHO].execute(text="3").content == "beta:echo:3"

    assert env.tools(env.c) == {}
    assert env.call_log() == ["alpha:echo", "beta:echo", "beta:echo"]


def test_advertised_spec_carries_server_identity(env):
    spec = env.tools(env.a)[BETA_ECHO].spec
    assert spec.description.startswith("[MCP server: Beta]")
    assert spec.category == "mcp"
    assert spec.metadata["mcp_server_id"] == "beta"
    assert spec.metadata["mcp_tool"] == "echo"
    assert spec.parameters["properties"]["text"]["type"] == "string"


def test_one_connection_per_server_is_shared_across_agents(env):
    env.tools(env.a)
    env.tools(env.b)
    assert len(env.runtime.live_clients()) == 2


@pytest.mark.parametrize(
    ("upstream", "expected"),
    [
        ("echo", "mcp_abc_echo"),
        ("dotted.name", None),
        ("x" * 80, None),
    ],
)
def test_managed_tool_names_are_provider_safe(upstream, expected):
    name = managed_tool_name("abc", upstream)
    assert len(name) <= 64
    assert all(ch.isalnum() or ch in "_-" for ch in name)
    if expected:
        assert name == expected
    assert managed_tool_name("abc", upstream) == name  # stable
    if upstream != "echo":
        assert name != managed_tool_name("abc", upstream + "2")


def test_server_filters_and_agent_selection(env):
    env.manager.update_mcp_server(
        "alpha",
        config={
            **env.manager.get_mcp_server("alpha")["config"],
            "exclude_tools": ["shout"],
        },
    )
    env.runtime.invalidate("alpha")
    assert set(env.tools(env.a)) == {ALPHA_ECHO, BETA_ECHO}

    env.manager.upsert_mcp_binding(env.a["id"], "beta", tool_selection=["missing"])
    assert set(env.tools(env.a)) == {ALPHA_ECHO}

    # An explicit empty selection grants nothing (it is not "all").
    env.manager.upsert_mcp_binding(env.a["id"], "alpha", tool_selection=[])
    assert env.tools(env.a) == {}

    env.manager.upsert_mcp_binding(env.a["id"], "alpha", tool_selection=None)
    assert set(env.tools(env.a)) == {ALPHA_ECHO}


def test_agent_level_opt_out_returns_nothing_and_connects_nothing(env):
    env.manager.apply_changes(
        env.a["id"],
        AgentChanges(config={"mcp_tools": False}),
        expected_revision=None,
        actor="test",
    )
    assert env.tools(env.a) == {}
    assert env.runtime.live_clients() == []


def test_a_new_agent_has_no_mcp_access_until_granted(env):
    d = env.manager.create_agent("D", "simple")
    assert env.tools(d) == {}
    assert env.runtime.live_clients() == []
    env.manager.upsert_mcp_binding(d["id"], "alpha", tool_selection=["shout"])
    assert set(env.tools(d)) == {ALPHA_SHOUT}
    env.manager.upsert_mcp_binding(d["id"], "beta")
    assert set(env.tools(d)) == {ALPHA_SHOUT, BETA_ECHO}


def test_inactive_attachment_or_server_grants_nothing(env):
    env.manager.upsert_mcp_binding(env.a["id"], "alpha", active=False)
    assert set(env.tools(env.a)) == {BETA_ECHO}
    env.manager.update_mcp_server("beta", active=False)
    env.runtime.invalidate("beta", state="inactive")
    assert env.tools(env.a) == {}
    assert env.tools(env.b) == {}


def test_management_off_hides_managed_tools(tmp_path):
    environment = Env(tmp_path, policy=McpPolicy("off"))
    try:
        assert environment.tools(environment.a) == {}
    finally:
        environment.close()


def test_restricted_policy_never_starts_stdio_servers(tmp_path):
    environment = Env(tmp_path, policy=McpPolicy("restricted"))
    try:
        assert environment.tools(environment.a) == {}
        assert environment.runtime.live_clients() == []
    finally:
        environment.close()


class TestCallTimeEnforcement:
    """A tool resolved earlier cannot be used after access was revoked."""

    def _resolved(self, env):
        return env.tools(env.a)[ALPHA_ECHO]

    def _assert_denied(self, env, tool):
        before = env.call_log()
        result = tool.execute(text="late")
        assert result.success is False
        assert env.call_log() == before  # never reached the server

    def test_detached(self, env):
        tool = self._resolved(env)
        env.manager.delete_mcp_binding(env.a["id"], "alpha")
        self._assert_denied(env, tool)
        assert tool.recheck_access() is not None

    def test_attachment_deactivated(self, env):
        tool = self._resolved(env)
        env.manager.upsert_mcp_binding(env.a["id"], "alpha", active=False)
        self._assert_denied(env, tool)

    def test_server_deactivated(self, env):
        tool = self._resolved(env)
        env.manager.update_mcp_server("alpha", active=False)
        self._assert_denied(env, tool)

    def test_server_deleted(self, env):
        tool = self._resolved(env)
        env.manager.delete_mcp_server("alpha")
        env.runtime.forget("alpha")
        self._assert_denied(env, tool)

    def test_selection_narrowed(self, env):
        tool = self._resolved(env)
        env.manager.upsert_mcp_binding(env.a["id"], "alpha", tool_selection=["shout"])
        self._assert_denied(env, tool)

    def test_agent_archived(self, env):
        tool = self._resolved(env)
        env.manager.delete_agent(env.a["id"])
        self._assert_denied(env, tool)

    def test_still_allowed_call_works(self, env):
        assert self._resolved(env).execute(text="ok").success


def test_edit_reconnects_with_new_settings(env):
    assert env.tools(env.b)[BETA_ECHO].execute(text="x").content == "beta:echo:x"
    row = env.manager.get_mcp_server("beta")
    ref = env.store.new_ref("beta")
    env.store.put(
        ref,
        ServerSecrets(
            env={
                "FAKE_MCP_NAME": "beta2",
                "FAKE_MCP_TOOLS": "echo",
                "FAKE_MCP_CALLS": str(env.calls),
            }
        ),
    )
    env.manager.update_mcp_server("beta", secret_ref=ref)
    # Without an explicit invalidate, the revision check alone reconnects.
    tool = env.tools(env.b)[BETA_ECHO]
    assert tool.execute(text="y").content == "beta2:echo:y"
    assert env.manager.get_mcp_server("beta")["revision"] == row["revision"] + 1


def test_stale_discovery_cannot_restore_a_deactivated_server(env):
    """Deactivation during a slow discovery must not publish the connection."""
    from alp.mcp import runtime as runtime_module

    entered, release = threading.Event(), threading.Event()
    real_discover = runtime_module.MCPClient.discover

    def _slow_discover(self, *args, **kwargs):
        entered.set()
        release.wait(timeout=5)
        return real_discover(self, *args, **kwargs)

    results: list = []
    original = runtime_module.MCPClient.discover
    runtime_module.MCPClient.discover = _slow_discover
    try:
        worker = threading.Thread(target=lambda: results.append(env.tools(env.b)))
        worker.start()
        assert entered.wait(timeout=5)
        env.manager.update_mcp_server("beta", active=False)
        release.set()
        worker.join(timeout=10)
    finally:
        runtime_module.MCPClient.discover = original
    assert results == [{}]
    assert env.runtime.live_clients() == []
    assert env.runtime.status("beta").state != "connected"


def test_failed_server_backs_off_then_retries(env):
    broken = env.add_server("broken", "Broken", FAKE_MCP_EXIT="init")
    env.manager.upsert_mcp_binding(env.c["id"], broken["id"])
    from alp.mcp import runtime as runtime_module

    attempts = []
    real_discover = runtime_module.McpRuntime._discover

    def _counting(self, key, *args, **kwargs):
        attempts.append(key)
        return real_discover(self, key, *args, **kwargs)

    runtime_module.McpRuntime._discover = _counting
    try:
        assert env.tools(env.c) == {}
        status = env.runtime.status("broken")
        assert (status.state, status.error_code) == ("error", "process_exited")
        assert env.tools(env.c) == {}
        assert attempts == ["broken"]  # within the backoff: no new attempt
        env.clock.now += RETRY_BACKOFF_SECONDS + 1
        env.tools(env.c)
        assert attempts == ["broken", "broken"]
        # An explicit refresh retries at once.
        env.runtime.refresh("broken")
        assert attempts == ["broken", "broken", "broken"]
    finally:
        runtime_module.McpRuntime._discover = real_discover


def _wait_for(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def test_tool_list_is_relisted_in_the_background_after_ttl(env, monkeypatch):
    from alp.mcp import runtime as runtime_module

    env.tools(env.b)
    calls = []
    real = runtime_module.McpRuntime._refresh_tools

    def _tracking(self, key, conn):
        calls.append(key)
        return real(self, key, conn)

    monkeypatch.setattr(runtime_module.McpRuntime, "_refresh_tools", _tracking)
    env.tools(env.b)
    time.sleep(0.1)
    assert calls == []
    env.clock.now += TOOLS_TTL_SECONDS + 1
    # The stale list is served at once; the re-list runs in the background.
    assert set(env.tools(env.b)) == {BETA_ECHO}
    assert _wait_for(lambda: calls == ["beta"])
    env.tools(env.b)
    time.sleep(0.1)
    assert calls == ["beta"]


def test_new_server_tools_appear_after_the_servers_ttl(env):
    """There are no change notices: a server's new tools show up when its
    list goes stale (its ``ttlMs``, at least five seconds) and is re-read."""
    server = env.add_server(
        "dyn", "Dyn", tools="echo,grow", FAKE_MCP_DYNAMIC="1", FAKE_MCP_TTL_MS="5000"
    )
    env.manager.upsert_mcp_binding(env.c["id"], server["id"])
    tools = env.tools(env.c)
    assert env.runtime._connections["dyn"].client.tools_ttl_seconds == 5.0
    assert tools[managed_tool_name("dyn", "grow")].execute(text="x").success
    time.sleep(0.1)
    assert managed_tool_name("dyn", "extra2") not in env.tools(env.c)

    env.clock.now += 6
    env.tools(env.c)  # serves the stale list and re-lists in the background
    assert _wait_for(
        lambda: "extra2" in {t["name"] for t in env.runtime.status("dyn").tools or []}
    )
    assert managed_tool_name("dyn", "extra2") in env.tools(env.c)


def test_a_legacy_only_server_is_reported_as_incompatible(env):
    legacy = env.add_server("old", "Old", FAKE_MCP_LEGACY="1")
    env.manager.upsert_mcp_binding(env.c["id"], legacy["id"])
    assert env.tools(env.c) == {}
    status = env.runtime.status("old")
    assert (status.state, status.error_code) == ("error", "unsupported_protocol")
    assert "2026-07-28" in status.error


def test_a_server_of_another_revision_is_reported_as_incompatible(env):
    other = env.add_server("other", "Other", FAKE_MCP_PROTOCOL="2027-01-01")
    env.manager.upsert_mcp_binding(env.c["id"], other["id"])
    assert env.tools(env.c) == {}
    status = env.runtime.status("other")
    assert status.error_code == "unsupported_protocol"
    assert "2027-01-01" in status.error


def test_a_failed_relist_keeps_a_live_connection_and_retries(env, monkeypatch):
    """A slow tools/list must not tear down a server that still works."""
    env.tools(env.b)
    conn = env.runtime._connections["beta"]

    def timeout(**_kwargs):
        raise TimeoutError("slow")

    monkeypatch.setattr(conn.client, "list_tools", timeout)
    with pytest.raises(TimeoutError):
        env.runtime._refresh_tools("beta", conn)
    assert env.runtime._connections["beta"] is conn
    assert not conn.client.closed
    status = env.runtime.status("beta")
    assert status.state == "connected"
    assert [t["name"] for t in status.tools] == ["echo"]
    assert set(env.tools(env.b)) == {BETA_ECHO}
    # The list is read again after the backoff, not only after the TTL.
    assert not env.runtime._tools_stale(conn)
    env.clock.now += RETRY_BACKOFF_SECONDS + 1
    assert env.runtime._tools_stale(conn)


def test_a_relist_on_a_dead_connection_drops_it(env, monkeypatch):
    from alp.mcp.protocol import MCPTransportError

    env.tools(env.b)
    conn = env.runtime._connections["beta"]

    def exited(**_kwargs):
        raise MCPTransportError("process_exited", "The server process exited")

    monkeypatch.setattr(conn.client, "list_tools", exited)
    with pytest.raises(MCPTransportError):
        env.runtime._refresh_tools("beta", conn)
    assert "beta" not in env.runtime._connections
    assert conn.client.closed
    status = env.runtime.status("beta")
    assert (status.state, status.error_code) == ("error", "process_exited")


def test_unavailable_servers_have_their_own_error_code():
    from alp.mcp.runtime import ServerUnavailableError, _error_fields

    assert _error_fields(ServerUnavailableError("retry soon")) == (
        "unavailable",
        "retry soon",
    )


def test_config_tools_relist_after_ttl(tmp_path, monkeypatch):
    from alp.mcp import runtime as runtime_module

    now = [0.0]
    spec = build_spec(
        name="cfg",
        transport="stdio",
        command=sys.executable,
        args=[str(FAKE_SERVER)],
    )
    runtime = McpRuntime(
        config_servers=[ConfigServer("config-1", spec, ServerSecrets())],
        clock=lambda: now[0],
    )
    try:
        assert [t.spec.name for t in runtime.config_tools()] == ["echo"]
        refreshed = []
        real = runtime_module.McpRuntime._refresh_tools
        monkeypatch.setattr(
            runtime_module.McpRuntime,
            "_refresh_tools",
            lambda self, key, conn: refreshed.append(key) or real(self, key, conn),
        )
        now[0] += TOOLS_TTL_SECONDS + 1
        assert [t.spec.name for t in runtime.config_tools()] == ["echo"]
        assert _wait_for(lambda: refreshed == ["config-1"])
    finally:
        runtime.close()


def test_replacing_a_config_server_reconnects_with_the_new_definition(tmp_path):
    def spec(tools: str):
        built = build_spec(
            name="cfg",
            transport="stdio",
            command=sys.executable,
            args=[str(FAKE_SERVER)],
            env_keys=["FAKE_MCP_TOOLS"],
        )
        return built, ServerSecrets(env={"FAKE_MCP_TOOLS": tools})

    first, secrets = spec("one")
    runtime = McpRuntime(config_servers=[ConfigServer("config-1", first, secrets)])
    try:
        assert [t.spec.name for t in runtime.config_tools()] == ["one"]
        assert runtime.config_server_key("CFG") == "config-1"
        second, secrets = spec("two")
        runtime.replace_config_server("config-1", second, secrets)
        assert runtime.status("config-1").state == "unchecked"
        assert [t.spec.name for t in runtime.config_tools()] == ["two"]
        assert len(runtime.live_clients()) == 1
    finally:
        runtime.close()


def test_paginated_tool_lists_are_complete(env):
    server = env.add_server(
        "paged", "Paged", tools="t1,t2,t3,t4,t5", FAKE_MCP_PAGE_SIZE="2"
    )
    env.manager.upsert_mcp_binding(env.c["id"], server["id"])
    names = {
        t.spec.metadata["mcp_tool"] for t in env.runtime.agent_tools(env.agent(env.c))
    }
    assert names == {"t1", "t2", "t3", "t4", "t5"}


def test_server_with_zero_tools(env):
    server = env.add_server("empty", "Empty", tools="")
    env.manager.upsert_mcp_binding(env.c["id"], server["id"])
    assert env.tools(env.c) == {}
    status = env.runtime.status("empty")
    assert status.state == "connected"
    assert status.to_json()["tool_count"] == 0


def test_dead_process_is_not_retried_during_a_call(env):
    tool = env.tools(env.b)[BETA_ECHO]
    with env.runtime._state_lock:
        conn = env.runtime._connections["beta"]
    conn.client._transport._process.kill()
    conn.client._transport._process.wait(timeout=5)
    result = tool.execute(text="x")
    assert result.success is False
    assert "not retried" in result.content
    assert env.runtime.status("beta").state == "error"


def test_test_connection_persists_nothing(env):
    spec = build_spec(
        name="Draft",
        transport="stdio",
        command=sys.executable,
        args=[FAKE_SERVER],
        env_keys=["FAKE_MCP_TOOLS"],
    )
    report = env.runtime.test(spec, ServerSecrets(env={"FAKE_MCP_TOOLS": "a,b"}))
    assert report["ok"] is True
    assert [t["name"] for t in report["tools"]] == ["a", "b"]
    assert report["capabilities"]["tools"] is True
    assert env.runtime.live_clients() == []
    assert env.call_log() == []


def test_test_connection_respects_policy(tmp_path):
    runtime = McpRuntime(policy=McpPolicy("restricted"))
    spec = build_spec(name="x", transport="stdio", command=sys.executable)
    report = runtime.test(spec, ServerSecrets())
    assert report["ok"] is False
    assert report["error_code"] == "stdio_unavailable"


def test_env_values_reach_only_the_configured_server(env, monkeypatch):
    monkeypatch.setenv("ALP_TEST_HOST_SECRET", "leak")
    server = env.add_server(
        "secret",
        "Secret",
        FAKE_MCP_SECRET="s3cret",
        FAKE_MCP_SECRET_VALUE="s3cret",
    )
    env.manager.upsert_mcp_binding(env.c["id"], server["id"])
    tool = env.tools(env.c)[managed_tool_name("secret", "echo")]
    assert tool.execute(text="x").content == "secret:echo:x|secret=True"


def test_config_servers_need_an_explicit_grant(tmp_path):
    spec = build_spec(
        name="cfg",
        transport="stdio",
        command=sys.executable,
        args=[FAKE_SERVER],
        env_keys=["FAKE_MCP_NAME"],
    )
    manager = AgentManager(str(tmp_path / "agents.db"))
    runtime = McpRuntime(
        manager=manager,
        config_servers=[
            ConfigServer("config-1", spec, ServerSecrets(env={"FAKE_MCP_NAME": "cfg"}))
        ],
    )
    try:
        agent = manager.create_agent("Any", "simple")
        # A configured server is not granted until the operator selects it.
        assert runtime.agent_tools(agent) == []
        agent = manager.apply_changes(
            agent["id"],
            AgentChanges(config_mcp=(ConfigMcpChange("CFG"),)),
            expected_revision=None,
            actor="test",
        )
        tools = runtime.agent_tools(agent)
        assert [t.spec.name for t in tools] == ["echo"]
        assert tools[0].execute(text="x").content == "cfg:echo:x"
        assert runtime.agent_tools({**agent, "config": {"mcp_tools": False}}) == []

        # Revoked after resolution: the resolved tool refuses the call.
        manager.apply_changes(
            agent["id"],
            AgentChanges(config_mcp=(ConfigMcpChange("cfg", remove=True),)),
            expected_revision=None,
            actor="test",
        )
        assert tools[0].recheck_access() is not None
        assert tools[0].execute(text="y").success is False
        assert runtime.agent_tools(agent) == []
    finally:
        runtime.close()
        manager.close()


def test_close_is_idempotent_and_final(env):
    env.tools(env.a)
    env.runtime.close()
    env.runtime.close()
    assert env.runtime.live_clients() == []
    assert env.runtime.agent_tools(env.agent(env.a)) == []


def test_http_transport_connects_with_the_secret_query(monkeypatch):
    from alp.mcp.runtime import build_transport

    calls = []

    def fake_transport(url, *, token, http_transport):
        calls.append((url, token, http_transport))

    monkeypatch.setattr("alp.mcp.transport.StreamableHTTPTransport", fake_transport)
    spec = build_spec(
        name="h", transport="streamable_http", url="https://a.example/mcp", auth="none"
    )
    build_transport(spec, ServerSecrets(query="api_key=K"))
    build_transport(spec, ServerSecrets())
    assert calls == [
        ("https://a.example/mcp?api_key=K", None, None),
        ("https://a.example/mcp", None, None),
    ]


def test_managed_http_servers_connect_through_the_policy_transport(monkeypatch):
    """Restricted mode pins managed connections; config servers stay direct."""
    from alp.security.ssrf import SSRFGuardTransport

    seen = []

    def fake_transport(url, *, token, http_transport):
        seen.append(http_transport)
        raise RuntimeError("stop before connecting")

    monkeypatch.setattr("alp.mcp.transport.StreamableHTTPTransport", fake_transport)
    monkeypatch.setattr("alp.security.ssrf.check_ssrf", lambda url: None)
    runtime = McpRuntime(policy=McpPolicy("restricted"))
    spec = build_spec(
        name="h", transport="streamable_http", url="https://a.example/mcp", auth="none"
    )
    runtime.test(spec, ServerSecrets())
    runtime.test(spec, ServerSecrets(), enforce_policy=False)
    assert isinstance(seen[0], SSRFGuardTransport)
    assert seen[1] is None
