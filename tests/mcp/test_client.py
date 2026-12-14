"""MCPClient against ALP's own MCPServer over the in-process transport."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

import pytest

from alp.mcp.client import MCPClient
from alp.mcp.protocol import PROTOCOL_VERSION, MCPError, MCPResponse
from alp.mcp.server import MCPServer
from alp.mcp.transport import InProcessTransport
from alp.tools._stubs import ToolSpec
from alp.tools.calculator import CalculatorTool
from alp.tools.think import ThinkTool


@pytest.fixture
def client():
    server = MCPServer([CalculatorTool(), ThinkTool()])
    return MCPClient(InProcessTransport(server))


class TestMCPClient:
    def test_discover(self, client):
        result = client.discover()
        assert result["supportedVersions"] == [PROTOCOL_VERSION]
        assert result["resultType"] == "complete"
        assert client.protocol_version == PROTOCOL_VERSION
        assert client.capabilities == {"tools": {}}
        assert client.server_info["name"] == "alp"

    def test_list_tools(self, client):
        tools = client.list_tools()
        assert all(isinstance(t, ToolSpec) for t in tools)
        assert [t.name for t in tools] == ["calculator", "think"]
        for tool in tools:
            assert tool.description
            assert "properties" in tool.parameters
            assert tool.metadata["annotations"]["readOnlyHint"] is True

    def test_list_tools_records_ttl(self, client):
        client.list_tools()
        assert client.tools_ttl_seconds == 300.0

    def test_call_tool_calculator(self, client):
        result = client.call_tool("calculator", {"expression": "10 + 5"})
        assert result["isError"] is False
        assert "15" in result["content"][0]["text"]

    def test_call_tool_think(self, client):
        result = client.call_tool("think", {"thought": "Reasoning step."})
        assert result["isError"] is False
        assert "Reasoning step." in result["content"][0]["text"]

    def test_call_unknown_tool_raises(self, client):
        with pytest.raises(MCPError) as exc_info:
            client.call_tool("nonexistent", {})
        assert exc_info.value.code == -32602
        assert "Unknown tool" in str(exc_info.value)

    def test_invalid_arguments_are_a_tool_error(self, client):
        """Schema violations come back as an isError result, not -32602."""
        result = client.call_tool("think")
        assert result["isError"] is True
        assert "missing required property 'thought'" in result["content"][0]["text"]

    def test_round_trip_without_handshake(self, client):
        """Any method works first: there is no initialize step."""
        result = client.call_tool("calculator", {"expression": "7 * 8"})
        assert "56" in result["content"][0]["text"]
        assert client.list_tools()
        client.close()

    def test_close_is_idempotent(self, client):
        client.close()
        client.close()

    def test_incremental_ids(self, client):
        assert client._next_id() < client._next_id()


class TestConcurrency:
    def test_shared_client_serializes_transport_round_trips(self):
        """Concurrent agents cannot consume one another's MCP responses."""

        class _Probe:
            def __init__(self):
                self.active = 0
                self.max_active = 0
                self.lock = threading.Lock()

            def send(self, request, *, timeout=None):
                with self.lock:
                    self.active += 1
                    self.max_active = max(self.max_active, self.active)
                time.sleep(0.01)
                with self.lock:
                    self.active -= 1
                return MCPResponse(result={"tools": []}, id=request.id)

            def close(self):
                return None

        transport = _Probe()
        shared = MCPClient(transport)
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: shared.list_tools(), range(24)))
        assert transport.max_active == 1

    def test_close_interrupts_blocked_request_and_rejects_queued_request(self):
        """Shutdown reaches the transport without waiting on an in-flight call."""

        class _Blocking:
            def __init__(self):
                self.send_started = threading.Event()
                self.send_released = threading.Event()
                self.close_called = threading.Event()
                self.send_count = 0

            def send(self, request, *, timeout=None):
                self.send_count += 1
                self.send_started.set()
                self.send_released.wait()
                raise RuntimeError("transport closed")

            def close(self):
                self.close_called.set()
                self.send_released.set()

        transport = _Blocking()
        shared = MCPClient(transport)
        with ThreadPoolExecutor(max_workers=3) as pool:
            blocked = pool.submit(shared.list_tools)
            assert transport.send_started.wait(timeout=1)
            queued = pool.submit(shared.list_tools)
            close_call = pool.submit(shared.close)
            try:
                reached = transport.close_called.wait(timeout=1)
            finally:
                transport.send_released.set()
            close_call.result(timeout=1)
            assert reached
            with pytest.raises(RuntimeError, match="transport closed"):
                blocked.result(timeout=1)
            with pytest.raises(RuntimeError, match="MCP client is closed"):
                queued.result(timeout=1)
        assert transport.send_count == 1

    def test_close_retries_transport_cleanup_after_failure(self):
        transport = MagicMock()
        transport.close.side_effect = [RuntimeError("terminate timed out"), None]
        client = MCPClient(transport)
        with pytest.raises(RuntimeError, match="terminate timed out"):
            client.close()
        with pytest.raises(RuntimeError, match="MCP client is closed"):
            client.list_tools()
        client.close()
        client.close()
        assert transport.close.call_count == 2
