"""Tests for building MCP runtimes from ``[tools.mcp]`` configuration."""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from alp.core.config import ALPConfig
from alp.mcp.loader import (
    config_servers_from_config,
    create_config_runtime,
    create_mcp_runtime,
)
from alp.mcp.secrets import McpSecretStore

FAKE_SERVER = str(Path(__file__).with_name("fake_mcp_server.py"))


def _cfg(servers, *, enabled: bool = True, **extra) -> SimpleNamespace:
    blob = servers if isinstance(servers, str) else json.dumps(servers)
    return SimpleNamespace(enabled=enabled, servers=blob, **extra)


def _fake(name: str, tools: str = "echo", **extra) -> dict:
    return {
        "name": name,
        "command": sys.executable,
        "args": [FAKE_SERVER],
        "env": {"FAKE_MCP_NAME": name, "FAKE_MCP_TOOLS": tools},
        **extra,
    }


class TestConfigServers:
    def test_disabled_or_empty_returns_nothing(self, tmp_path):
        assert config_servers_from_config(_cfg([_fake("a")], enabled=False)) == []
        assert config_servers_from_config(_cfg("")) == []

    def test_malformed_json_logs_and_returns_nothing(self, tmp_path, caplog):
        with caplog.at_level(logging.WARNING):
            assert config_servers_from_config(_cfg("[{bad"), config_dir=tmp_path) == []
        assert "Failed to parse MCP servers config" in caplog.text

    def test_keys_names_and_secrets(self, tmp_path):
        servers = config_servers_from_config(
            _cfg(
                [
                    {"name": "web", "url": "https://mcp.example.com/mcp", "token": "t"},
                    {"command": "prog", "env": {"KEY": "v"}},
                ]
            ),
            config_dir=tmp_path,
        )
        assert [(s.key, s.spec.name, s.spec.transport) for s in servers] == [
            ("config-1", "web", "streamable_http"),
            ("config-2", "server-2", "stdio"),
        ]
        assert servers[0].secrets.token == "t"
        assert servers[0].spec.auth == "bearer"
        assert servers[1].secrets.env == {"KEY": "v"}
        assert servers[1].spec.env_keys == ("KEY",)

    def test_invalid_entries_are_skipped_not_fatal(self, tmp_path, caplog):
        with caplog.at_level(logging.WARNING):
            servers = config_servers_from_config(
                _cfg(
                    [
                        {"name": "neither"},
                        {"name": "both", "command": "x", "url": "https://a.example"},
                        {"name": "bad-url", "url": "ftp://a.example"},
                        {"name": "ok", "command": "prog"},
                        {"name": "OK", "command": "dup"},
                    ]
                ),
                config_dir=tmp_path,
            )
        assert [s.spec.name for s in servers] == ["ok"]
        # The key keeps the entry's position so it stays stable across edits
        # of earlier entries' contents.
        assert servers[0].key == "config-4"
        assert "used twice" in caplog.text

    def test_relative_file_resolves_against_config_dir(self, tmp_path):
        (tmp_path / "servers.json").write_text(json.dumps([_fake("f")]))
        servers = config_servers_from_config(_cfg("servers.json"), config_dir=tmp_path)
        assert [s.spec.name for s in servers] == ["f"]

    def test_single_object_file_is_wrapped(self, tmp_path):
        (tmp_path / "one.json").write_text(json.dumps(_fake("solo")))
        servers = config_servers_from_config(_cfg("one.json"), config_dir=tmp_path)
        assert [s.spec.name for s in servers] == ["solo"]

    def test_absolute_file(self, tmp_path):
        target = tmp_path / "abs.json"
        target.write_text(json.dumps([_fake("abs")]))
        servers = config_servers_from_config(
            _cfg(str(target)), config_dir=tmp_path / "elsewhere"
        )
        assert [s.spec.name for s in servers] == ["abs"]

    def test_missing_file_logs_and_returns_nothing(self, tmp_path, caplog):
        with caplog.at_level(logging.WARNING):
            assert (
                config_servers_from_config(_cfg("missing.json"), config_dir=tmp_path)
                == []
            )
        assert "Failed to parse MCP servers config" in caplog.text

    def test_relative_path_cannot_escape_config_dir(self, tmp_path):
        outside = tmp_path / "outside.json"
        outside.write_text(json.dumps([_fake("x")]))
        home = tmp_path / "home"
        home.mkdir()
        assert (
            config_servers_from_config(_cfg("../outside.json"), config_dir=home) == []
        )

    def test_default_config_dir_is_the_alp_home(self, tmp_path, monkeypatch):
        monkeypatch.setattr("alp.core.paths.get_config_dir", lambda: tmp_path)
        (tmp_path / "servers.json").write_text(json.dumps([_fake("home")]))
        servers = config_servers_from_config(_cfg("servers.json"))
        assert [s.spec.name for s in servers] == ["home"]

    def test_relative_cwd_resolves_against_config_dir(self, tmp_path):
        (tmp_path / "work").mkdir()
        servers = config_servers_from_config(
            _cfg([{"name": "c", "command": "prog", "cwd": "work"}]),
            config_dir=tmp_path,
        )
        assert servers[0].spec.cwd == str((tmp_path / "work").resolve())


class TestConfigRuntime:
    def test_connects_and_exposes_upstream_names(self, tmp_path):
        runtime = create_config_runtime(
            _cfg([_fake("one", "echo,reverse")]), config_dir=tmp_path
        )
        try:
            tools = runtime.config_tools()
            assert sorted(t.spec.name for t in tools) == ["echo", "reverse"]
            result = next(t for t in tools if t.spec.name == "echo").execute(text="hi")
            assert result.success
            assert result.content == "one:echo:hi"
            assert runtime.status("config-1").state == "connected"
        finally:
            runtime.close()
        assert runtime.live_clients() == []

    def test_allowed_names_and_server_filters(self, tmp_path):
        runtime = create_config_runtime(
            _cfg(
                [
                    _fake("a", "echo,keep,drop", exclude_tools=["drop"]),
                    _fake("b", "other,only", include_tools=["only"]),
                ]
            ),
            config_dir=tmp_path,
        )
        try:
            names = sorted(t.spec.name for t in runtime.config_tools())
            assert names == ["echo", "keep", "only"]
            allowed = runtime.config_tools(allowed_names={"keep", "only"})
            assert sorted(t.spec.name for t in allowed) == ["keep", "only"]
        finally:
            runtime.close()

    def test_one_failing_server_does_not_hide_others(self, tmp_path, caplog):
        broken = _fake("broken")
        broken["env"]["FAKE_MCP_EXIT"] = "init"
        with caplog.at_level(logging.WARNING):
            runtime = create_config_runtime(
                _cfg([broken, _fake("good")]), config_dir=tmp_path
            )
        try:
            assert [t.spec.name for t in runtime.config_tools()] == ["echo"]
            assert runtime.status("config-1").state == "error"
            assert runtime.status("config-1").error_code == "process_exited"
            assert runtime.status("config-2").state == "connected"
            assert "unavailable" in caplog.text
        finally:
            runtime.close()

    def test_duplicate_tool_names_across_config_servers_first_wins(self, tmp_path):
        runtime = create_config_runtime(
            _cfg([_fake("first"), _fake("second")]), config_dir=tmp_path
        )
        try:
            tools = runtime.config_tools()
            assert [t.spec.name for t in tools] == ["echo"]
            assert tools[0].execute(text="x").content == "first:echo:x"
        finally:
            runtime.close()

    def test_without_connect_nothing_starts_until_used(self, tmp_path):
        runtime = create_config_runtime(
            _cfg([_fake("lazy")]), config_dir=tmp_path, connect=False
        )
        try:
            assert runtime.live_clients() == []
            assert [t.spec.name for t in runtime.config_tools()] == ["echo"]
            assert len(runtime.live_clients()) == 1
        finally:
            runtime.close()


class TestFullRuntime:
    def _config(self, **mcp) -> ALPConfig:
        config = ALPConfig()
        for key, value in mcp.items():
            setattr(config.tools.mcp, key, value)
        return config

    @pytest.mark.parametrize(
        ("bind_host", "mode"),
        [(None, "local"), ("127.0.0.1", "local"), ("0.0.0.0", "restricted")],
    )
    def test_policy_follows_bind_host(self, tmp_path, bind_host, mode):
        runtime = create_mcp_runtime(
            self._config(),
            bind_host=bind_host,
            secret_store=McpSecretStore(tmp_path / "s.json"),
        )
        assert runtime.policy.mode == mode
        runtime.close()

    def test_config_servers_are_not_restricted_by_policy(self, tmp_path):
        """config.toml is operator configuration; stdio works on any bind."""
        config = self._config(servers=json.dumps([_fake("op")]))
        config._config_dir = tmp_path
        runtime = create_mcp_runtime(
            config,
            bind_host="0.0.0.0",
            secret_store=McpSecretStore(tmp_path / "s.json"),
        )
        try:
            assert runtime.policy.mode == "restricted"
            assert [t.spec.name for t in runtime.config_tools()] == ["echo"]
        finally:
            runtime.close()

    def test_owner_collects_orphaned_secrets(self, tmp_path):
        from alp.agents.manager import AgentManager
        from alp.mcp.specs import ServerSecrets

        store = McpSecretStore(tmp_path / "s.json")
        store.put("orphan.1", ServerSecrets(token="x"))
        manager = AgentManager(str(tmp_path / "agents.db"))
        try:
            runtime = create_mcp_runtime(
                self._config(), manager=manager, secret_store=store, owner=True
            )
            runtime.close()
        finally:
            manager.close()
        assert store.get("orphan.1").is_empty()
