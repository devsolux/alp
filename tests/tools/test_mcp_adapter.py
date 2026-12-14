"""Tests for the MCP tool adapter — round-trip through MCPServer + MCPClient."""

from __future__ import annotations

import pytest

from alp.mcp.client import MCPClient
from alp.mcp.server import MCPServer
from alp.mcp.transport import InProcessTransport
from alp.tools._stubs import ToolSpec
from alp.tools.calculator import CalculatorTool
from alp.tools.mcp_adapter import MCPToolAdapter, MCPToolProvider
from alp.tools.think import ThinkTool


@pytest.fixture
def server():
    """Create an MCP server with calculator and think tools."""
    return MCPServer([CalculatorTool(), ThinkTool()])


@pytest.fixture
def client(server):
    """Create an MCP client connected to the server via in-process transport."""
    transport = InProcessTransport(server)
    c = MCPClient(transport)
    c.discover()
    return c


class TestMCPToolAdapter:
    def test_adapter_spec(self, client):
        spec = ToolSpec(
            name="calculator",
            description="Evaluate a math expression",
            parameters={
                "type": "object",
                "properties": {"expression": {"type": "string"}},
            },
        )
        adapter = MCPToolAdapter(client, spec)
        assert adapter.spec.name == "calculator"
        assert adapter.spec.description == "Evaluate a math expression"

    def test_adapter_execute_success(self, client):
        spec = ToolSpec(
            name="calculator",
            description="Calculator",
            parameters={},
        )
        adapter = MCPToolAdapter(client, spec)
        result = adapter.execute(expression="2+2")
        assert result.success is True
        assert "4" in result.content
        assert result.tool_name == "calculator"

    def test_adapter_execute_think(self, client):
        spec = ToolSpec(
            name="think",
            description="Think tool",
            parameters={},
        )
        adapter = MCPToolAdapter(client, spec)
        result = adapter.execute(thought="Let me analyze this.")
        assert result.success is True
        assert "analyze" in result.content

    def test_adapter_execute_error(self, client):
        spec = ToolSpec(
            name="calculator",
            description="Calculator",
            parameters={},
        )
        adapter = MCPToolAdapter(client, spec)
        result = adapter.execute(expression="1/0")
        assert result.success is True
        assert result.content == "inf"

    def test_adapter_unknown_tool(self, client):
        spec = ToolSpec(
            name="nonexistent",
            description="Does not exist",
            parameters={},
        )
        adapter = MCPToolAdapter(client, spec)
        result = adapter.execute(x="y")
        assert result.success is False
        assert "error" in result.content.lower() or "MCP" in result.content

    def test_adapter_tool_id(self, client):
        spec = ToolSpec(name="calculator", description="Calc", parameters={})
        adapter = MCPToolAdapter(client, spec)
        assert adapter.tool_id == "mcp_adapter"


class TestMCPToolProvider:
    def test_discover_returns_adapters(self, client):
        provider = MCPToolProvider(client)
        tools = provider.discover()
        assert len(tools) == 2
        names = {t.spec.name for t in tools}
        assert "calculator" in names
        assert "think" in names

    def test_discovered_tools_are_base_tool(self, client):
        from alp.tools._stubs import BaseTool

        provider = MCPToolProvider(client)
        tools = provider.discover()
        for tool in tools:
            assert isinstance(tool, BaseTool)

    def test_discovered_tool_execution(self, client):
        provider = MCPToolProvider(client)
        tools = provider.discover()
        calc = next(t for t in tools if t.spec.name == "calculator")
        result = calc.execute(expression="3*7")
        assert result.success is True
        assert "21" in result.content


class TestMCPAdapterRoundTrip:
    """End-to-end: Server → InProcessTransport → Client → Adapter → execute."""

    def test_full_round_trip(self):
        server = MCPServer([CalculatorTool(), ThinkTool()])
        transport = InProcessTransport(server)
        client = MCPClient(transport)
        client.discover()
        provider = MCPToolProvider(client)
        tools = provider.discover()

        calc = next(t for t in tools if t.spec.name == "calculator")
        result = calc.execute(expression="10+20")
        assert result.success is True
        assert "30" in result.content

    def test_round_trip_error_handling(self):
        server = MCPServer([CalculatorTool()])
        transport = InProcessTransport(server)
        client = MCPClient(transport)
        client.discover()
        provider = MCPToolProvider(client)
        tools = provider.discover()

        calc = tools[0]
        result = calc.execute(expression="1/0")
        assert result.success is True
        assert result.content == "inf"

    def test_empty_server_discover(self):
        server = MCPServer([])
        transport = InProcessTransport(server)
        client = MCPClient(transport)
        client.discover()
        provider = MCPToolProvider(client)
        tools = provider.discover()
        assert tools == []


class TestRenderToolResult:
    """``render_tool_result`` treats every upstream result as untrusted."""

    def test_text_blocks_are_joined(self):
        from alp.tools.mcp_adapter import render_tool_result

        text, is_error = render_tool_result(
            {
                "resultType": "complete",
                "content": [
                    {"type": "text", "text": "a"},
                    {"type": "text", "text": "b"},
                ],
                "isError": False,
            }
        )
        assert not is_error
        assert "a" in text and "b" in text

    def test_input_required_is_an_error(self):
        from alp.tools.mcp_adapter import render_tool_result

        text, is_error = render_tool_result(
            {"resultType": "input_required", "inputRequests": {}}
        )
        assert is_error
        assert "more input" in text

    @pytest.mark.parametrize(
        "result",
        [
            {"resultType": "mystery", "content": []},
            {"resultType": 3, "content": []},
            {"content": "text"},
            {"content": [], "isError": "no"},
            [],
            None,
        ],
    )
    def test_malformed_results_are_errors(self, result):
        from alp.tools.mcp_adapter import MALFORMED_RESULT, render_tool_result

        assert render_tool_result(result) == (MALFORMED_RESULT, True)

    def test_unknown_blocks_become_placeholders(self):
        from alp.tools.mcp_adapter import render_tool_result

        text, is_error = render_tool_result(
            {"content": [{"type": "hologram"}, "x"], "isError": False}
        )
        assert not is_error
        assert "[unsupported content block]" in text
        assert "[invalid content block]" in text

    def test_output_schema_is_enforced(self):
        from alp.tools.mcp_adapter import render_tool_result

        schema = {
            "type": "object",
            "properties": {"n": {"type": "integer"}},
            "required": ["n"],
        }
        ok = {"content": [], "structuredContent": {"n": 1}, "isError": False}
        assert render_tool_result(ok, output_schema=schema) == ('{"n": 1}', False)
        bad = {"content": [], "structuredContent": {"n": "x"}, "isError": False}
        assert render_tool_result(bad, output_schema=schema)[1] is True
        missing = {"content": [{"type": "text", "text": "hi"}], "isError": False}
        assert render_tool_result(missing, output_schema=schema)[1] is True

    def test_tool_errors_skip_output_schema(self):
        from alp.tools.mcp_adapter import render_tool_result

        result = {"content": [{"type": "text", "text": "nope"}], "isError": True}
        assert render_tool_result(result, output_schema={"type": "object"}) == (
            "nope",
            True,
        )
