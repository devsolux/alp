"""Tests for find_tools/call_tool and the resolver's tool budget."""

from __future__ import annotations

import json
from types import SimpleNamespace

from alp.agents.tool_catalog import CallToolTool, FindToolsTool
from alp.agents.tool_resolver import DEFAULT_MAX_ADVERTISED_TOOLS, resolve_agent_tools
from alp.connectors.agent_tools import ConnectorTool
from alp.core.types import ToolResult
from alp.tools._stubs import BaseTool, ToolSpec


def _connector_tool(name: str, description: str, *, writes: bool = False):
    return ConnectorTool(
        connector_id=name.split("_")[0],
        connector_name=name.split("_")[0].title(),
        name=name,
        description=description,
        handler=lambda **kwargs: {"tool": name, "args": kwargs},
        parameters={"type": "object", "properties": {"title": {"type": "string"}}},
        writes=writes,
        timeout_seconds=90.0,
    )


class _McpTool(BaseTool):
    def __init__(self, name: str) -> None:
        self.tool_id = name

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description="An MCP server tool",
            category="mcp",
            metadata={"mcp_server_id": "srv"},
        )

    def execute(self, **params) -> ToolResult:
        return ToolResult(tool_name=self.tool_id, content="mcp", success=True)


def _catalog():
    tools = [
        _connector_tool(
            "reminders_create", "Create a reminder in a list.", writes=True
        ),
        _connector_tool("reminders_search", "Search reminders by text."),
        _connector_tool("gmail_create_draft", "Create an email draft.", writes=True),
        _connector_tool("gsheets_update_values", "Update values in a spreadsheet."),
    ]
    return {tool.spec.name: tool for tool in tools}


class TestFindTools:
    def test_best_matches_first_with_schemas(self):
        result = FindToolsTool(_catalog()).execute(query="create reminder")
        matches = json.loads(result.content)
        assert matches[0]["name"] == "reminders_create"
        assert matches[0]["changes_data"] is True
        assert matches[0]["input_schema"]["properties"] == {"title": {"type": "string"}}
        assert {m["name"] for m in matches} >= {
            "reminders_create",
            "gmail_create_draft",
        }

    def test_limit_and_no_match(self):
        tool = FindToolsTool(_catalog())
        assert len(json.loads(tool.execute(query="create", limit=1).content)) == 1
        empty = tool.execute(query="zebra")
        assert empty.success is True
        assert "No tool matches" in empty.content
        assert tool.execute(query="").success is False

    def test_spec_names_the_groups(self):
        description = FindToolsTool(_catalog()).spec.description
        assert "4 tools" in description
        assert "reminders (2)" in description


def _call(catalog, **arguments):
    """Run call_tool the only way it runs: through the guarded executor."""
    from alp.core.types import ToolCall
    from alp.tools._stubs import ToolExecutor

    executor = ToolExecutor([CallToolTool(catalog)])
    return executor.execute(
        ToolCall(id="1", name="call_tool", arguments=json.dumps(arguments))
    )


class TestCallTool:
    def test_runs_the_named_tool(self, approving_run):
        # A connector write asks first; the run approves it.
        result = _call(_catalog(), name="reminders_create", arguments={"title": "Milk"})
        assert result.success is True
        assert result.tool_name == "call_tool"
        assert json.loads(result.content) == {
            "tool": "reminders_create",
            "args": {"title": "Milk"},
        }
        assert result.metadata["called_tool"] == "reminders_create"

    def test_json_string_arguments(self):
        result = _call(_catalog(), name="reminders_search", arguments='{"title": "x"}')
        assert result.success is True

    def test_unknown_tool_and_bad_arguments(self):
        catalog = _catalog()
        assert _call(catalog, name="nope").success is False
        assert _call(catalog, name="reminders_create", arguments=[1]).success is False
        assert _call(catalog, name="reminders_create", arguments="{").success is False

    def test_direct_execution_is_refused(self):
        result = CallToolTool(_catalog()).execute(name="reminders_create")
        assert result.success is False

    def test_timeout_covers_the_slowest_tool(self):
        assert CallToolTool(_catalog()).spec.timeout_seconds == 90.0

    def test_checks_the_capabilities_of_the_tool_it_runs(self):
        from alp.core.types import ToolCall
        from alp.security.capabilities import CapabilityPolicy
        from alp.tools._stubs import ToolExecutor

        class _Privileged(_McpTool):
            @property
            def spec(self) -> ToolSpec:
                return ToolSpec(
                    name=self.tool_id,
                    description="needs more",
                    required_capabilities=["code:execute"],
                )

        catalog = {**_catalog(), "run_code": _Privileged("run_code")}
        assert CallToolTool(catalog).spec.required_capabilities == ["tool:invoke"]
        policy = CapabilityPolicy(default_deny=True)
        policy.grant("agent-1", "tool:invoke")
        executor = ToolExecutor(
            [CallToolTool(catalog)], capability_policy=policy, agent_id="agent-1"
        )
        denied = executor.execute(
            ToolCall(id="1", name="call_tool", arguments='{"name": "run_code"}')
        )
        assert denied.success is False
        assert "code:execute" in denied.content

    def test_a_policy_denying_one_tool_blocks_call_tool(self):
        from alp.core.types import ToolCall
        from alp.security.capabilities import CapabilityPolicy
        from alp.tools._stubs import ToolExecutor

        policy = CapabilityPolicy()
        policy.grant("agent-1", "tool:invoke")
        executor = ToolExecutor(
            [CallToolTool(_catalog())],
            capability_policy=policy,
            agent_id="agent-1",
        )
        allowed = executor.execute(
            ToolCall(id="1", name="call_tool", arguments='{"name": "reminders_search"}')
        )
        assert allowed.success is True
        policy.deny("agent-1", "tool:invoke")
        denied = executor.execute(
            ToolCall(id="2", name="call_tool", arguments='{"name": "reminders_search"}')
        )
        assert denied.success is False


def _resolve(connector_tools, mcp_tools=(), *, budget=None, config=None):
    app_config = (
        SimpleNamespace(tools=SimpleNamespace(max_advertised_tools=budget))
        if budget is not None
        else None
    )
    return resolve_agent_tools(
        {"id": "a1", "name": "A", "agent_type": "simple", "config": config or {}},
        engine=None,
        model="",
        connector_tools=connector_tools,
        mcp_tools=mcp_tools,
        app_config=app_config,
    )


class TestResolverBudget:
    def test_under_budget_everything_is_advertised(self):
        resolved = _resolve(list(_catalog().values()), [_McpTool("mcp_srv_echo")])
        assert list(resolved.by_name) == [
            "reminders_create",
            "reminders_search",
            "gmail_create_draft",
            "gsheets_update_values",
            "mcp_srv_echo",
        ]

    def test_over_budget_tools_are_found_and_called(self):
        search = _connector_tool("connectors_search", "Search indexed data.")
        resolved = _resolve(
            [search, *_catalog().values()], [_McpTool("mcp_srv_echo")], budget=3
        )
        assert list(resolved.by_name) == [
            "connectors_search",
            "find_tools",
            "call_tool",
        ]
        from alp.core.types import ToolCall
        from alp.tools._stubs import ToolExecutor

        executor = ToolExecutor(list(resolved.by_name.values()))
        called = executor.execute(
            ToolCall(id="1", name="call_tool", arguments='{"name": "mcp_srv_echo"}')
        )
        assert called.content == "mcp"
        found = json.loads(
            resolved.by_name["find_tools"].execute(query="spreadsheet values").content
        )
        assert found[0]["name"] == "gsheets_update_values"

    def test_zero_budget_always_defers(self):
        resolved = _resolve(list(_catalog().values()), budget=0)
        assert list(resolved.by_name) == ["find_tools", "call_tool"]

    def test_default_budget(self):
        tools = [
            _connector_tool(f"demo_tool_{i}", "A demo tool.")
            for i in range(DEFAULT_MAX_ADVERTISED_TOOLS + 1)
        ]
        assert list(_resolve(tools).by_name) == ["find_tools", "call_tool"]
        assert len(_resolve(tools[:-1]).by_name) == DEFAULT_MAX_ADVERTISED_TOOLS

    def test_connector_tools_opt_out(self):
        resolved = _resolve(
            list(_catalog().values()),
            [_McpTool("mcp_srv_echo")],
            config={"connector_tools": False},
        )
        assert list(resolved.by_name) == ["mcp_srv_echo"]

    def test_connector_tools_win_over_mcp_names(self):
        clash = _McpTool("reminders_create")
        resolved = _resolve(list(_catalog().values()), [clash])
        assert isinstance(resolved.by_name["reminders_create"], ConnectorTool)
