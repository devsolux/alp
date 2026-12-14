"""MCPClient request shape and result validation, against a mock transport."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

import alp
from alp.mcp import client as client_module
from alp.mcp.client import MCPClient, header_values, mcp_header_paths
from alp.mcp.protocol import (
    META_CLIENT_CAPABILITIES,
    META_CLIENT_INFO,
    META_PROTOCOL_VERSION,
    PROTOCOL_VERSION,
    MCPError,
    MCPRequest,
    MCPResponse,
    MCPTransportError,
)
from alp.tools._stubs import ToolSpec

OBJECT = {"type": "object", "properties": {}}


def _discover(versions=(PROTOCOL_VERSION,), **extra):
    return {
        "resultType": "complete",
        "supportedVersions": list(versions),
        "capabilities": {"tools": {}},
        "ttlMs": 1000,
        "cacheScope": "public",
        **extra,
    }


@pytest.fixture
def transport():
    mock = MagicMock(spec=["send", "close"])
    mock.send.return_value = MCPResponse(result=_discover())
    return mock


def _sent(transport, index=-1) -> MCPRequest:
    return transport.send.call_args_list[index][0][0]


class TestRequestMeta:
    def test_every_request_carries_meta(self, transport):
        client = MCPClient(transport)
        client.discover()
        transport.send.return_value = MCPResponse(result={"tools": []})
        client.list_tools()
        transport.send.return_value = MCPResponse(result={"content": []})
        client.call_tool("t", {})
        for call in transport.send.call_args_list:
            meta = call[0][0].params["_meta"]
            assert meta[META_PROTOCOL_VERSION] == PROTOCOL_VERSION
            assert meta[META_CLIENT_CAPABILITIES] == {}
            assert meta[META_CLIENT_INFO]["name"] == "alp"
            assert meta[META_CLIENT_INFO]["version"] == alp.__version__

    def test_no_handshake_or_notifications(self, transport):
        client = MCPClient(transport)
        client.discover()
        assert [
            _sent(transport, i).method for i in range(transport.send.call_count)
        ] == ["server/discover"]
        for name in (
            "initialize",
            "notify",
            "on_tools_changed",
            "consume_tools_changed",
        ):
            assert not hasattr(client, name)

    def test_request_line_is_single_compact_json(self, transport):
        client = MCPClient(transport)
        client.discover()
        line = _sent(transport).to_json()
        assert "\n" not in line
        assert json.loads(line)["method"] == "server/discover"


class TestDiscover:
    def test_stores_capabilities_and_server_info(self, transport):
        info = {"name": "srv", "version": "2.0", "title": "Server"}
        transport.send.return_value = MCPResponse(
            result=_discover(_meta={"io.modelcontextprotocol/serverInfo": info})
        )
        client = MCPClient(transport)
        client.discover()
        assert client.capabilities == {"tools": {}}
        assert client.protocol_version == PROTOCOL_VERSION
        assert client.server_info == info

    def test_refuses_server_without_the_revision(self, transport):
        transport.send.return_value = MCPResponse(result=_discover(("2025-11-25",)))
        client = MCPClient(transport)
        with pytest.raises(MCPTransportError) as exc_info:
            client.discover()
        assert exc_info.value.code == "unsupported_protocol"
        assert "2025-11-25" in str(exc_info.value)
        assert client.protocol_version is None

    def test_unsupported_version_error_maps_to_unsupported_protocol(self, transport):
        transport.send.return_value = MCPResponse.error_response(
            1, -32022, "Unsupported", {"supported": ["2099-01-01"], "requested": "x"}
        )
        with pytest.raises(MCPTransportError) as exc_info:
            MCPClient(transport).discover()
        assert exc_info.value.code == "unsupported_protocol"
        assert "2099-01-01" in str(exc_info.value)

    def test_legacy_server_method_not_found_is_unsupported(self, transport):
        transport.send.return_value = MCPResponse.error_response(1, -32601, "nope")
        with pytest.raises(MCPTransportError) as exc_info:
            MCPClient(transport).discover()
        assert exc_info.value.code == "unsupported_protocol"
        assert transport.send.call_count == 1  # no fallback to initialize

    def test_timeout_names_the_likely_cause(self, transport):
        transport.send.side_effect = MCPTransportError("timeout", "slow")
        with pytest.raises(MCPTransportError) as exc_info:
            MCPClient(transport).discover()
        assert exc_info.value.code == "timeout"
        assert "server/discover" in str(exc_info.value)

    @pytest.mark.parametrize(
        "result",
        [
            {"resultType": "complete", "capabilities": {}},
            {"resultType": "complete", "supportedVersions": "x", "capabilities": {}},
            {"resultType": "complete", "supportedVersions": [PROTOCOL_VERSION]},
            {**_discover(), "resultType": "input_required"},
            {**_discover(), "resultType": "mystery"},
            [],
        ],
    )
    def test_invalid_discover_results(self, transport, result):
        transport.send.return_value = MCPResponse(result=result)
        with pytest.raises(MCPTransportError) as exc_info:
            MCPClient(transport).discover()
        assert exc_info.value.code == "protocol"


class TestListTools:
    def test_parses_tool_specs(self, transport):
        transport.send.return_value = MCPResponse(
            result={
                "tools": [
                    {
                        "name": "get_entities",
                        "description": "Get HA entities",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"domain": {"type": "string"}},
                        },
                        "annotations": {"readOnlyHint": True, "bogus": 1},
                    },
                    {"name": "call_service", "inputSchema": OBJECT},
                ]
            }
        )
        client = MCPClient(transport)
        tools = client.list_tools()
        assert all(isinstance(t, ToolSpec) for t in tools)
        assert [t.name for t in tools] == ["get_entities", "call_service"]
        assert tools[0].metadata["annotations"] == {"readOnlyHint": True}

    def test_ttl_is_clamped(self, transport):
        client = MCPClient(transport)
        transport.send.return_value = MCPResponse(result={"tools": [], "ttlMs": 0})
        client.list_tools()
        assert client.tools_ttl_seconds == client_module.MIN_TOOLS_TTL_SECONDS
        transport.send.return_value = MCPResponse(result={"tools": [], "ttlMs": 10**9})
        client.list_tools()
        assert client.tools_ttl_seconds == client_module.MAX_TOOLS_TTL_SECONDS
        transport.send.return_value = MCPResponse(result={"tools": [], "ttlMs": 60_000})
        client.list_tools()
        assert client.tools_ttl_seconds == 60.0

    def test_paginates_and_stops_on_repeated_cursor(self, transport):
        pages = [
            {"tools": [{"name": "a", "inputSchema": OBJECT}], "nextCursor": "p2"},
            {"tools": [{"name": "b", "inputSchema": OBJECT}], "nextCursor": "p2"},
        ]
        transport.send.side_effect = [MCPResponse(result=p) for p in pages]
        assert [t.name for t in MCPClient(transport).list_tools()] == ["a", "b"]
        assert _sent(transport).params["cursor"] == "p2"

    @pytest.mark.parametrize(
        "tool",
        [
            {"name": "", "inputSchema": OBJECT},
            {"name": "x" * 200, "inputSchema": OBJECT},
            {"name": "bad", "inputSchema": {"type": "array"}},
            {"name": "bad", "inputSchema": {"type": "object", "$ref": "https://e.x/s"}},
            {
                "name": "bad",
                "inputSchema": {"$schema": "http://example.com/x", "type": "object"},
            },
            {"name": "bad", "inputSchema": OBJECT, "outputSchema": {"type": "string"}},
            {
                "name": "bad",
                "inputSchema": {
                    "type": "object",
                    "properties": {"r": {"type": "object", "x-mcp-header": "R"}},
                },
            },
            "not-a-tool",
        ],
    )
    def test_unusable_tools_are_skipped(self, transport, tool):
        transport.send.return_value = MCPResponse(
            result={"tools": [tool, {"name": "ok", "inputSchema": OBJECT}]}
        )
        client = MCPClient(transport)
        assert [t.name for t in client.list_tools()] == ["ok"]
        assert len(client.skipped_tools) == 1

    def test_duplicate_names_are_skipped(self, transport):
        transport.send.return_value = MCPResponse(
            result={
                "tools": [
                    {"name": "a", "inputSchema": OBJECT},
                    {"name": "a", "inputSchema": OBJECT},
                ]
            }
        )
        client = MCPClient(transport)
        assert [t.name for t in client.list_tools()] == ["a"]
        assert client.skipped_tools == ["a"]

    def test_output_schema_kept_in_metadata(self, transport):
        out = {"type": "object", "properties": {"n": {"type": "integer"}}}
        transport.send.return_value = MCPResponse(
            result={
                "tools": [{"name": "a", "inputSchema": OBJECT, "outputSchema": out}]
            }
        )
        (spec,) = MCPClient(transport).list_tools()
        assert spec.metadata["outputSchema"] == out

    @pytest.mark.parametrize(
        "result",
        [
            {"tools": "x"},
            {"resultType": "input_required", "tools": []},
            {"resultType": 1},
        ],
    )
    def test_invalid_list_results(self, transport, result):
        transport.send.return_value = MCPResponse(result=result)
        with pytest.raises(MCPTransportError) as exc_info:
            MCPClient(transport).list_tools()
        assert exc_info.value.code == "protocol"


class TestCallTool:
    def test_call_tool_sends_name_and_arguments(self, transport):
        transport.send.return_value = MCPResponse(
            result={"content": [{"type": "text", "text": "ok"}], "isError": False}
        )
        result = MCPClient(transport).call_tool("get_entities", {"domain": "light"})
        req = _sent(transport)
        assert req.method == "tools/call"
        assert req.params["name"] == "get_entities"
        assert req.params["arguments"] == {"domain": "light"}
        assert result["isError"] is False

    def test_call_tool_no_arguments(self, transport):
        transport.send.return_value = MCPResponse(result={"content": []})
        MCPClient(transport).call_tool("noop")
        assert _sent(transport).params["arguments"] == {}

    def test_header_params_from_declared_arguments(self, transport):
        schema = {
            "type": "object",
            "properties": {
                "region": {"type": "string", "x-mcp-header": "Region"},
                "opts": {
                    "type": "object",
                    "properties": {"n": {"type": "integer", "x-mcp-header": "Count"}},
                },
            },
        }
        transport.send.return_value = MCPResponse(
            result={"tools": [{"name": "t", "inputSchema": schema}]}
        )
        client = MCPClient(transport)
        client.list_tools()
        transport.send.return_value = MCPResponse(result={"content": []})
        client.call_tool("t", {"region": "eu", "opts": {"n": 3}})
        assert _sent(transport).header_params == {"Region": "eu", "Count": 3}

    def test_errors_raise_mcp_error(self, transport):
        transport.send.return_value = MCPResponse.error_response(
            1, -32602, "Unknown tool"
        )
        with pytest.raises(MCPError) as exc_info:
            MCPClient(transport).call_tool("x")
        assert exc_info.value.code == -32602


class TestHeaderPaths:
    def test_rejects_duplicate_case_insensitive(self):
        schema = {
            "type": "object",
            "properties": {
                "a": {"type": "string", "x-mcp-header": "Region"},
                "b": {"type": "string", "x-mcp-header": "region"},
            },
        }
        assert mcp_header_paths(schema) is None

    def test_rejects_non_token(self):
        schema = {
            "type": "object",
            "properties": {"a": {"type": "string", "x-mcp-header": "Bad Name"}},
        }
        assert mcp_header_paths(schema) is None

    def test_rejects_declaration_outside_properties(self):
        schema = {
            "type": "object",
            "properties": {
                "a": {"type": "array", "items": {"type": "string", "x-mcp-header": "A"}}
            },
        }
        assert mcp_header_paths(schema) is None

    def test_values_skip_null_and_unsafe_integers(self):
        paths = {"A": ["a"], "B": ["b"], "C": ["c"]}
        assert header_values(paths, {"a": None, "b": 2**60, "c": True}) == {"C": True}


class TestContextManager:
    def test_closes_on_exit(self, transport):
        with MCPClient(transport):
            pass
        transport.close.assert_called_once()

    def test_closes_on_exception(self, transport):
        with pytest.raises(ValueError):
            with MCPClient(transport):
                raise ValueError("boom")
        transport.close.assert_called_once()
