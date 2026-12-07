"""SystemBuilder wiring of the MCP runtime (SDK, ``alp agent run``)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

from alp.core.config import ALPConfig
from alp.mcp.runtime import McpRuntime

FAKE_SERVER = str(Path(__file__).with_name("fake_mcp_server.py"))


def _fake(name: str, tools: str = "echo") -> dict:
    return {
        "name": name,
        "command": sys.executable,
        "args": [FAKE_SERVER],
        "env": {"FAKE_MCP_NAME": name, "FAKE_MCP_TOOLS": tools},
    }


def _resolve(builder, config):
    with patch("alp.mcp.server.MCPServer") as mcp_server_cls:
        mcp_server_cls.return_value.get_tools.return_value = []
        return builder._resolve_tools(
            config, engine=MagicMock(), model="test-model", memory_backend=None
        )


def test_builder_retains_full_mcp_pool_for_managed_agents() -> None:
    """Primary-agent tool filters must not trim the config MCP pool."""
    from alp.system import SystemBuilder

    config = ALPConfig()
    config.tools.mcp.servers = json.dumps([_fake("cfg", "echo,mcp_only")])
    builder = SystemBuilder(config).tools(["echo"])
    try:
        primary = _resolve(builder, config)
        assert [t.spec.name for t in primary] == ["echo"]
        assert sorted(t.spec.name for t in builder._mcp_tools) == ["echo", "mcp_only"]
        assert isinstance(builder._mcp_runtime, McpRuntime)
        assert builder._mcp_runtime.policy.mode == "local"
    finally:
        builder._clear_mcp_discovery_state(close_clients=True)


def test_builder_wires_security_context_into_internal_mcp_server() -> None:
    """The builder's MCP construction site must not drop dispatch gates."""
    from alp.system import SystemBuilder

    config = ALPConfig()
    config.security.allowed_dirs = ["/sandbox"]
    policy, limiter, bus = object(), object(), object()
    builder = SystemBuilder(config)

    with patch("alp.mcp.server.MCPServer") as mcp_server_cls:
        mcp_server_cls.return_value.get_tools.return_value = []
        builder._resolve_tools(
            config,
            engine=MagicMock(),
            model="test-model",
            memory_backend=None,
            bus=bus,
            capability_policy=policy,
            rate_limiter=limiter,
        )
    builder._clear_mcp_discovery_state(close_clients=True)

    mcp_server_cls.assert_called_once_with(
        bus=bus,
        capability_policy=policy,
        rate_limiter=limiter,
        agent_id="system:mcp",
        allowed_dirs=["/sandbox"],
    )


def test_builder_global_mcp_disable_prevents_discovery() -> None:
    from alp.system import SystemBuilder

    config = ALPConfig()
    config.tools.mcp.enabled = False
    config.tools.mcp.servers = json.dumps([_fake("disabled")])
    builder = SystemBuilder(config)
    with patch("alp.mcp.runtime.MCPClient") as client_cls:
        _resolve(builder, config)
    client_cls.assert_not_called()
    assert builder._mcp_tools == []
    assert builder._mcp_runtime.policy.mode == "off"
    builder._clear_mcp_discovery_state(close_clients=True)


def test_builder_resolves_external_file_from_config_directory(tmp_path) -> None:
    from alp.system import SystemBuilder

    (tmp_path / "mcp-servers.json").write_text(json.dumps([_fake("file-server")]))
    config = ALPConfig()
    config.tools.mcp.servers = "mcp-servers.json"
    config._config_dir = tmp_path
    builder = SystemBuilder(config)
    try:
        _resolve(builder, config)
        assert [t.spec.name for t in builder._mcp_tools] == ["echo"]
        server = builder._mcp_runtime.config_server("config-1")
        assert server is not None and server.spec.name == "file-server"
    finally:
        builder._clear_mcp_discovery_state(close_clients=True)


def test_reused_builder_gives_each_system_its_own_runtime() -> None:
    """Each built system exclusively owns its MCP runtime and closes it."""
    from alp.system import SystemBuilder

    config = ALPConfig()
    config.telemetry.enabled = False
    config.traces.enabled = False
    config.skills.enabled = False
    config.agent_manager.enabled = False
    config.tools.mcp.servers = json.dumps([_fake("shared")])

    engine = MagicMock(spec=["health", "can_serve", "generate", "list_models", "close"])
    engine.health.return_value = True
    builder = (
        SystemBuilder(config)
        .engine_instance(engine)
        .model("test-model")
        .tools([])
        .telemetry(False)
        .traces(False)
        .speech(False)
    )
    with patch.object(builder, "_resolve_memory", return_value=None):
        first = builder.build()
        first_runtime = first.mcp_runtime
        assert [t.spec.name for t in first.mcp_tools] == ["echo"]
        assert builder._mcp_runtime is None and builder._mcp_tools == []
        first.close()
        assert first_runtime.closed

        second = builder.build()
    try:
        assert second.mcp_runtime is not first_runtime
        assert not second.mcp_runtime.closed
        assert second.mcp_tools[0].execute(text="x").content == "shared:echo:x"
    finally:
        second.close()
    assert second.mcp_runtime.closed


def test_failed_build_closes_the_runtime() -> None:
    from alp.system import SystemBuilder

    config = ALPConfig()
    config.tools.mcp.servers = json.dumps([_fake("orphan")])
    builder = SystemBuilder(config)
    created: list[McpRuntime] = []
    real_create = __import__("alp.mcp.loader", fromlist=["x"]).create_mcp_runtime

    def _tracking(*args, **kwargs):
        runtime = real_create(*args, **kwargs)
        created.append(runtime)
        return runtime

    def _boom():
        _resolve(builder, config)
        raise RuntimeError("later build step failed")

    with (
        patch("alp.mcp.loader.create_mcp_runtime", side_effect=_tracking),
        patch.object(builder, "_build", side_effect=_boom),
    ):
        try:
            builder.build()
        except RuntimeError:
            pass
    assert created and created[0].closed
    assert builder._mcp_runtime is None
