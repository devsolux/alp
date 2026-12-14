"""ALP's inbound MCP server core (``alp.mcp.server``), binding-independent."""

from __future__ import annotations

import pytest

from alp.core.events import EventBus, EventType
from alp.core.types import ToolResult
from alp.mcp import identity
from alp.mcp.protocol import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    META_CLIENT_CAPABILITIES,
    META_PROTOCOL_VERSION,
    META_SERVER_INFO,
    METHOD_NOT_FOUND,
    PROTOCOL_VERSION,
    UNSUPPORTED_PROTOCOL_VERSION,
)
from alp.mcp.server import (
    CACHE_SCOPE,
    DEFAULT_EXPOSED_TOOLS,
    LIST_TTL_MS,
    MCPServer,
    exposure_problem,
    select_tools,
)
from alp.tools._stubs import BaseTool, ToolSpec
from alp.tools.calculator import CalculatorTool
from alp.tools.catalog import builtin_tools
from alp.tools.think import ThinkTool


def _meta(version: str = PROTOCOL_VERSION) -> dict:
    return {META_PROTOCOL_VERSION: version, META_CLIENT_CAPABILITIES: {}}


def _msg(method: str, params: dict | None = None, id=1, *, meta: bool = True) -> dict:
    body = dict(params or {})
    if meta:
        body["_meta"] = _meta()
    return {"jsonrpc": "2.0", "id": id, "method": method, "params": body}


class _ProbeTool(BaseTool):
    tool_id = "probe"

    def __init__(self, name: str, capabilities: list[str], *, boom: bool = False):
        self._name = name
        self._capabilities = capabilities
        self._boom = boom
        self.executed = False

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self._name,
            description="security enforcement probe",
            parameters={"type": "object", "properties": {}},
            required_capabilities=self._capabilities,
        )

    def execute(self, **params) -> ToolResult:
        self.executed = True
        if self._boom:
            raise RuntimeError("secret path /Users/someone/.ssh/id_rsa")
        return ToolResult(tool_name=self._name, content="executed", success=True)


class _DenyPolicy:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def check(self, agent_id: str, capability: str, resource: str) -> bool:
        self.calls.append((agent_id, capability, resource))
        return False


class _RecordingLimiter:
    def __init__(self, allowed: bool = True) -> None:
        self.allowed = allowed
        self.keys: list[str] = []

    def check(self, key: str) -> tuple[bool, float]:
        self.keys.append(key)
        return self.allowed, 0.0 if self.allowed else 1.0


@pytest.fixture
def server():
    return MCPServer([CalculatorTool(), ThinkTool()])


class TestSecurityGates:
    def test_capability_is_fail_closed_and_auditable(self):
        tool = _ProbeTool("admin_probe", ["system:admin"])
        policy = _DenyPolicy()
        limiter = _RecordingLimiter()
        bus = EventBus(record_history=True)
        server = MCPServer(
            [tool], bus=bus, capability_policy=policy, rate_limiter=limiter
        )

        resp = server.handle(_msg("tools/call", {"name": "admin_probe"}, 100))

        assert resp.result["isError"] is True
        assert "system:admin" in resp.result["content"][0]["text"]
        assert tool.executed is False
        assert limiter.keys == ["mcp:stdio:admin_probe"]
        assert policy.calls == [("mcp:stdio", "system:admin", "admin_probe")]
        denied = [e for e in bus.history if e.event_type == EventType.CAPABILITY_DENIED]
        assert len(denied) == 1
        assert denied[0].data["agent_id"] == "mcp:stdio"

    def test_binding_names_the_agent(self):
        tool = _ProbeTool("admin_probe", ["system:admin"])
        policy = _DenyPolicy()
        server = MCPServer([tool], binding="http", capability_policy=policy)
        server.handle(_msg("tools/call", {"name": "admin_probe"}))
        assert policy.calls[0][0] == "mcp:http"

    def test_canonical_capability_cannot_be_removed(self):
        tool = _ProbeTool("channel_send", [])
        policy = _DenyPolicy()
        server = MCPServer([tool], capability_policy=policy)
        resp = server.handle(_msg("tools/call", {"name": "channel_send"}, 101))
        assert resp.result["isError"] is True
        assert tool.executed is False
        assert policy.calls == [("mcp:stdio", "channel:send", "channel_send")]

    def test_rate_limit_is_fail_closed(self):
        tool = _ProbeTool("probe", [])
        limiter = _RecordingLimiter(allowed=False)
        server = MCPServer([tool], rate_limiter=limiter)
        resp = server.handle(_msg("tools/call", {"name": "probe"}, 102))
        assert resp.result["isError"] is True
        assert "Rate limit exceeded" in resp.result["content"][0]["text"]
        assert tool.executed is False

    def test_tool_exception_does_not_leak_internals(self):
        tool = _ProbeTool("boom", [], boom=True)
        resp = MCPServer([tool]).handle(_msg("tools/call", {"name": "boom"}))
        text = resp.result["content"][0]["text"]
        assert resp.result["isError"] is True
        assert text == "'boom' failed with an internal error."
        assert ".ssh" not in text

    def test_each_request_gets_a_fresh_run(self, server):
        assert server.new_run() is not server.new_run()


class TestRequestValidation:
    def test_legacy_initialize_names_the_supported_revision(self, server):
        resp = server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {}},
            }
        )
        assert resp.error["code"] == UNSUPPORTED_PROTOCOL_VERSION
        assert resp.error["data"] == {
            "supported": [PROTOCOL_VERSION],
            "requested": "2025-11-25",
        }
        assert (
            server.check_request(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
            ).http_status
            == 400
        )

    @pytest.mark.parametrize("method", ["ping", "resources/list", "logging/setLevel"])
    def test_other_methods_are_not_found(self, server, method):
        resp = server.handle(_msg(method))
        assert resp.error["code"] == METHOD_NOT_FOUND
        assert not server.has_method(method)

    def test_missing_meta_is_invalid_params(self, server):
        resp = server.handle(_msg("tools/list", meta=False))
        assert resp.error["code"] == INVALID_PARAMS
        assert server.check_request(_msg("tools/list", meta=False)).http_status == 400

    def test_missing_capabilities_is_invalid_params(self, server):
        msg = _msg("tools/list")
        del msg["params"]["_meta"][META_CLIENT_CAPABILITIES]
        assert server.handle(msg).error["code"] == INVALID_PARAMS

    def test_other_version_is_unsupported(self, server):
        msg = _msg("tools/list")
        msg["params"]["_meta"][META_PROTOCOL_VERSION] = "2025-06-18"
        resp = server.handle(msg)
        assert resp.error["code"] == UNSUPPORTED_PROTOCOL_VERSION
        assert resp.error["data"]["requested"] == "2025-06-18"

    def test_notifications_and_responses_get_no_reply(self, server):
        assert server.handle({"jsonrpc": "2.0", "method": "notifications/x"}) is None
        assert server.handle({"jsonrpc": "2.0", "id": 1, "result": {}}) is None

    @pytest.mark.parametrize(
        "message",
        [
            {"jsonrpc": "2.0", "id": True, "method": "tools/list"},
            {"jsonrpc": "1.0", "id": 1, "method": "tools/list"},
            [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}],
        ],
    )
    def test_invalid_messages(self, server, message):
        assert server.handle(message).error["code"] == INVALID_REQUEST

    def test_ids_are_preserved(self, server):
        assert server.handle(_msg("tools/list", id=42)).id == 42
        assert server.handle(_msg("tools/list", id="req-abc")).id == "req-abc"


class TestDiscoverAndList:
    def test_discover(self, server):
        result = server.handle(_msg("server/discover")).result
        assert result["resultType"] == "complete"
        assert result["supportedVersions"] == [PROTOCOL_VERSION]
        assert result["capabilities"] == {"tools": {}}
        assert result["ttlMs"] == LIST_TTL_MS
        assert result["cacheScope"] == CACHE_SCOPE

    @pytest.mark.parametrize(
        ("method", "params"),
        [
            ("server/discover", {}),
            ("tools/list", {}),
            ("tools/call", {"name": "think", "arguments": {"thought": "x"}}),
        ],
    )
    def test_every_result_carries_server_info(self, server, method, params):
        result = server.handle(_msg(method, params)).result
        assert result["_meta"][META_SERVER_INFO] == identity.server_info()
        assert result["resultType"] == "complete"

    def test_tools_list(self, server):
        result = server.handle(_msg("tools/list")).result
        assert [t["name"] for t in result["tools"]] == ["calculator", "think"]
        assert result["ttlMs"] == LIST_TTL_MS
        assert result["cacheScope"] == CACHE_SCOPE
        assert "nextCursor" not in result
        for tool in result["tools"]:
            assert tool["description"]
            assert tool["inputSchema"]["type"] == "object"
            assert tool["annotations"] == {"readOnlyHint": True, "openWorldHint": False}

    def test_unknown_cursor_is_invalid_params(self, server):
        resp = server.handle(_msg("tools/list", {"cursor": "abc"}))
        assert resp.error["code"] == INVALID_PARAMS

    def test_empty_server(self):
        assert MCPServer([]).handle(_msg("tools/list")).result["tools"] == []


class TestToolsCall:
    def test_calculator(self, server):
        resp = server.handle(
            _msg(
                "tools/call",
                {"name": "calculator", "arguments": {"expression": "3*(4+5)"}},
            )
        )
        assert resp.result["isError"] is False
        assert resp.result["content"] == [{"type": "text", "text": "27.0"}]

    def test_think(self, server):
        resp = server.handle(
            _msg("tools/call", {"name": "think", "arguments": {"thought": "Step 1"}})
        )
        assert resp.result["isError"] is False
        assert "Step 1" in resp.result["content"][0]["text"]

    def test_unknown_tool(self, server):
        resp = server.handle(_msg("tools/call", {"name": "nonexistent"}))
        assert resp.error["code"] == INVALID_PARAMS
        assert "Unknown tool" in resp.error["message"]

    @pytest.mark.parametrize(
        "params",
        [
            {"arguments": {}},
            {"name": 5},
            {"name": "think", "arguments": "x"},
            {"name": "think", "arguments": {"thought": "x"}, "inputResponses": {}},
            {"name": "think", "arguments": {"thought": "x"}, "requestState": "s"},
        ],
    )
    def test_malformed_calls_are_invalid_params(self, server, params):
        assert server.handle(_msg("tools/call", params)).error["code"] == INVALID_PARAMS

    @pytest.mark.parametrize(
        "arguments",
        [{}, {"expression": 5}, {"expression": None}],
    )
    def test_schema_violations_are_tool_errors(self, server, arguments):
        resp = server.handle(
            _msg("tools/call", {"name": "calculator", "arguments": arguments})
        )
        assert resp.error is None
        assert resp.result["isError"] is True
        assert resp.result["content"][0]["text"].startswith("Invalid arguments:")


class TestExposurePolicy:
    @pytest.fixture
    def catalog(self):
        return builtin_tools()

    def test_defaults_are_servable_everywhere(self, catalog):
        for network in (False, True):
            chosen, refused = select_tools(
                catalog, DEFAULT_EXPOSED_TOOLS, unauthenticated_network=network
            )
            assert [t.spec.name for t in chosen] == sorted(DEFAULT_EXPOSED_TOOLS)
            assert refused == {}

    @pytest.mark.parametrize(
        "name",
        [
            "shell_exec",
            "code_interpreter",
            "file_write",
            "memory_store",
            "channel_send",
            "record_decision",
            "http_request",
            "browser_click",
            "browser_type",
        ],
    )
    def test_effectful_tools_are_refused(self, catalog, name):
        chosen, refused = select_tools(catalog, [name])
        assert chosen == []
        assert name in refused

    def test_capability_tools_are_refused_over_http(self, catalog):
        chosen, refused = select_tools(
            catalog, ["file_read"], unauthenticated_network=True
        )
        assert chosen == []
        assert "file:read" in refused["file_read"]
        chosen, _ = select_tools(catalog, ["file_read"])
        assert [t.spec.name for t in chosen] == ["file_read"]

    def test_unknown_names_are_reported(self, catalog):
        assert select_tools(catalog, ["nope"])[1] == {"nope": "no such tool"}

    def test_foreign_tools_are_refused(self):
        assert (
            exposure_problem(_ProbeTool("x", []))
            == "only ALP's own tools can be served"
        )

    def test_control_tools_are_never_in_the_catalog(self, catalog):
        from alp.tools._stubs import is_control_tool

        assert not any(is_control_tool(tool) for tool in catalog)
