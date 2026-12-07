"""Regression tests for #753: a failed MCP handshake during
``SystemBuilder`` tool resolution must not leak the spawned subprocess /
HTTP client.

When ``initialize()`` raises (malformed output, auth errors, protocol
issues), the client must still be closed. Nothing else holds a reference to
it, so a missed ``close()`` leaves the underlying ``StdioTransport``
subprocess or ``StreamableHTTPTransport`` connection pool running
indefinitely. The builder's MCP runtime must also be closed when no system
takes ownership of it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from alp.core.config import ALPConfig
from alp.mcp.protocol import MCPTransportError
from alp.system.builder import SystemBuilder

FAKE_SERVER = str(Path(__file__).resolve().parents[1] / "mcp" / "fake_mcp_server.py")


class _FailingClient:
    """An ``MCPClient`` whose handshake and cleanup both fail."""

    instances: list[_FailingClient] = []

    def __init__(self, transport) -> None:
        self.transport = transport
        self.close_calls = 0
        _FailingClient.instances.append(self)

    def initialize(self, *args, **kwargs):
        raise MCPTransportError("protocol", "handshake failed")

    def close(self) -> None:
        self.close_calls += 1
        raise RuntimeError("cleanup failed")


def _config_with_servers(tmp_path: Path, servers: list[dict]) -> ALPConfig:
    config = ALPConfig()
    config.tools.mcp.enabled = True
    config.tools.mcp.servers = json.dumps(servers)
    config._config_dir = tmp_path
    return config


def _resolve(builder: SystemBuilder, config: ALPConfig):
    return builder._resolve_tools(config, MagicMock(), "m", None)


def test_failed_initialize_closes_the_client(tmp_path, monkeypatch, caplog):
    _FailingClient.instances = []
    monkeypatch.setattr("alp.mcp.runtime.MCPClient", _FailingClient)
    monkeypatch.setattr(
        "alp.mcp.runtime.build_transport", lambda spec, secrets: object()
    )
    config = _config_with_servers(
        tmp_path, [{"name": "broken", "url": "http://broken.invalid/mcp"}]
    )
    builder = SystemBuilder(config=config)

    with caplog.at_level("WARNING"):
        tools = _resolve(builder, config)

    # Discovery failure is isolated: the build continues without the server.
    assert [t for t in tools if getattr(t, "server_key", None)] == []
    (client,) = _FailingClient.instances
    assert client.close_calls == 1
    runtime = builder._mcp_runtime
    assert runtime.live_clients() == []
    status = runtime.status("config-1")
    assert status.state == "error"
    assert status.error_code == "protocol"
    assert any("unavailable" in record.getMessage() for record in caplog.records)
    # A close() failure in cleanup is swallowed, not raised from the build.
    builder._clear_mcp_discovery_state(close_clients=True)
    assert builder._mcp_runtime is None


def test_server_that_exits_during_handshake_leaves_no_connection(tmp_path):
    config = _config_with_servers(
        tmp_path,
        [
            {
                "name": "exits",
                "command": sys.executable,
                "args": [FAKE_SERVER],
                "env": {"FAKE_MCP_EXIT": "init"},
            }
        ],
    )
    builder = SystemBuilder(config=config)

    tools = _resolve(builder, config)

    runtime = builder._mcp_runtime
    try:
        assert [t for t in tools if getattr(t, "server_key", None)] == []
        assert runtime.live_clients() == []
        assert runtime.status("config-1").error_code == "process_exited"
    finally:
        runtime.close()


def test_failed_build_closes_the_runtime(tmp_path, monkeypatch):
    """No system took ownership, so the builder must close what it opened."""
    runtime = MagicMock()
    runtime.config_tools.return_value = []
    monkeypatch.setattr(
        "alp.mcp.loader.create_mcp_runtime", lambda *args, **kwargs: runtime
    )
    config = _config_with_servers(tmp_path, [])
    builder = SystemBuilder(config=config)

    def failing_build():
        _resolve(builder, config)
        raise RuntimeError("build failed after MCP discovery")

    monkeypatch.setattr(builder, "_build", failing_build)

    with pytest.raises(RuntimeError, match="build failed"):
        builder.build()

    runtime.close.assert_called_once()
    assert builder._mcp_runtime is None
