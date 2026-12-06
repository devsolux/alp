"""Regression test for #753: a failed MCP handshake in
``SystemBuilder._discover_external_mcp`` must not leak the spawned
subprocess / HTTP client.

When ``initialize()`` raises (malformed JSON output, auth errors, protocol
issues), the client must still be closed. Nothing else holds a reference to
it, so a missed ``close()`` leaves the underlying ``StdioTransport``
subprocess or ``StreamableHTTPTransport`` connection pool running
indefinitely.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from alp.core.config import ALPConfig
from alp.system.builder import SystemBuilder


@pytest.fixture
def _mock_mcp_stack():
    """Patch MCPClient / transports / MCPToolProvider so no real I/O happens."""
    with (
        patch("alp.mcp.client.MCPClient") as MockClient,
        patch("alp.mcp.transport.StreamableHTTPTransport") as MockHttp,
        patch("alp.mcp.transport.StdioTransport") as MockStdio,
        patch("alp.tools.mcp_adapter.MCPToolProvider") as MockProvider,
    ):
        MockProvider.return_value.discover.return_value = []
        MockClient.return_value.initialize.return_value = None
        yield {
            "client": MockClient,
            "http": MockHttp,
            "stdio": MockStdio,
            "provider": MockProvider,
        }


def test_failed_initialize_closes_the_client(_mock_mcp_stack, caplog):
    builder = SystemBuilder(config=ALPConfig())

    bad_client = MagicMock()
    bad_client.initialize.side_effect = RuntimeError("handshake failed")
    bad_client.close.side_effect = RuntimeError("cleanup failed")
    _mock_mcp_stack["client"].return_value = bad_client

    with (
        caplog.at_level("WARNING"),
        pytest.raises(RuntimeError, match="handshake failed"),
    ):
        builder._discover_external_mcp({"name": "broken", "url": "http://broken"})

    assert bad_client not in builder._mcp_clients
    bad_client.close.assert_called_once()
    assert any("cleanup failed" in record.getMessage() for record in caplog.records)
