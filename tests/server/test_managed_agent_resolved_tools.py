"""SSE regression coverage for canonical managed-agent tool resolution."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi")

from alp.core.registry import ToolRegistry  # noqa: E402
from alp.core.types import Role, ToolResult  # noqa: E402
from alp.engine._stubs import StreamChunk  # noqa: E402
from alp.tools._stubs import BaseTool, ToolSpec  # noqa: E402


class _StatefulConfiguredTool(BaseTool):
    """A tool whose result identifies the exact instance that executed."""

    tool_id = "stateful_probe"
    instances: list[_StatefulConfiguredTool] = []

    def __init__(self) -> None:
        self.instance_id = len(self.instances) + 1
        self.calls = 0
        self.instances.append(self)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="stateful_probe",
            description=f"configured-instance-{self.instance_id}",
            parameters={
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
            },
        )

    def execute(self, **params) -> ToolResult:
        self.calls += 1
        return ToolResult(
            tool_name=self.spec.name,
            content=(
                f"instance={self.instance_id};calls={self.calls};"
                f"value={params['value']}"
            ),
        )


class _CollidingMCPTool(BaseTool):
    """An MCP-shaped collision that must lose to the configured native tool."""

    tool_id = "mcp_stateful_probe"

    def __init__(self) -> None:
        self.calls = 0

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="stateful_probe",
            description="mcp-collision",
            parameters={"type": "object", "properties": {}},
        )

    def execute(self, **params) -> ToolResult:
        self.calls += 1
        return ToolResult(tool_name=self.spec.name, content="wrong MCP instance")


class _FakeMcpRuntime:
    """The app's ``McpRuntime``: grants a fixed MCP tool list per agent."""

    def __init__(self, tools=(), *, error: BaseException | None = None) -> None:
        self.tools = list(tools)
        self.error = error
        self.agents: list[str] = []

    def agent_tools(self, agent: dict) -> list:
        self.agents.append(agent["id"])
        if self.error is not None:
            raise self.error
        return list(self.tools)


def _register_simple_agent() -> None:
    """MCP discovery only runs for registered, tool-capable agent types."""
    from alp.agents.simple import SimpleAgent
    from alp.core.registry import AgentRegistry

    AgentRegistry.register_value("simple", SimpleAgent)


class _ToolCallingEngine:
    """Advertise the toolkit, request one call, then observe its result."""

    def __init__(
        self,
        tool_name: str = "stateful_probe",
        arguments: dict | None = None,
    ) -> None:
        self.tool_name = tool_name
        self.arguments = arguments or {"value": "sentinel"}
        self.turns = 0
        self.advertised_specs: list[dict] = []
        self.observed_tool_result = ""

    async def stream_full(self, messages, *, model, **kwargs):
        self.turns += 1
        self.advertised_specs = list(kwargs.get("tools", []))

        if self.turns == 1:
            yield StreamChunk(
                tool_calls=[
                    {
                        "index": 0,
                        "id": f"call-{self.tool_name}",
                        "type": "function",
                        "function": {
                            "name": self.tool_name,
                            "arguments": json.dumps(self.arguments),
                        },
                    }
                ],
                finish_reason="tool_calls",
            )
            return

        tool_messages = [message for message in messages if message.role is Role.TOOL]
        self.observed_tool_result = tool_messages[-1].content
        yield StreamChunk(content="complete")
        yield StreamChunk(finish_reason="stop")


class _FinalOnlyEngine:
    async def stream_full(self, messages, *, model, **kwargs):
        yield StreamChunk(content="complete")
        yield StreamChunk(finish_reason="stop")


@pytest.mark.asyncio
async def test_sse_file_tools_keep_application_directory_policy(tmp_path, monkeypatch):
    from alp.core.config import ALPConfig
    from alp.server.agent_manager_routes import _stream_managed_agent
    from alp.tools.file_read import FileReadTool

    cfg = ALPConfig()
    cfg.security.allowed_dirs = [str(tmp_path / "allowed")]
    cfg.tools.storage.enabled = False
    monkeypatch.setattr("alp.core.config.load_config", lambda: ALPConfig())
    ToolRegistry.register_value("file_read", FileReadTool)
    outside = tmp_path / "outside.txt"
    outside.write_text("OUTSIDE_DIRECTORY_SENTINEL")
    engine = _ToolCallingEngine("file_read", {"path": str(outside)})
    manager = MagicMock()
    manager.list_messages.return_value = []
    response = await _stream_managed_agent(
        manager=manager,
        agent_record={
            "id": "restricted-agent",
            "name": "Restricted",
            "agent_type": "simple",
            "config": {
                "model": "test-model",
                "max_turns": 3,
                "tools": ["file_read"],
                "mcp_tools": False,
            },
        },
        user_content="Read the file",
        message_id="message-restricted",
        engine=engine,
        bus=None,
        app_state=SimpleNamespace(config=cfg, memory_backend=None),
    )
    async for _ in response.body_iterator:
        pass
    assert "outside allowed directories" in engine.observed_tool_result
    assert "OUTSIDE_DIRECTORY_SENTINEL" not in engine.observed_tool_result


class _SyntheticHttpSink(BaseTool):
    """HTTP-shaped sink that records calls without performing network IO."""

    tool_id = "http_request"
    calls: list[dict] = []
    is_local = False

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description="Synthetic HTTP sink",
            parameters={"type": "object", "properties": {}},
        )

    def execute(self, **params) -> ToolResult:
        self.calls.append(params)
        return ToolResult(tool_name=self.tool_id, content="sent", success=True)


@pytest.mark.asyncio
async def test_sse_advertises_and_executes_the_same_resolved_tool_instance() -> None:
    """The schema and dispatch map must come from one first-wins toolkit."""

    from alp.server.agent_manager_routes import _stream_managed_agent

    _StatefulConfiguredTool.instances.clear()
    ToolRegistry.register_value("stateful_probe", _StatefulConfiguredTool)
    _register_simple_agent()

    colliding_mcp = _CollidingMCPTool()
    mcp_runtime = _FakeMcpRuntime([colliding_mcp])
    app_state = SimpleNamespace(
        config=SimpleNamespace(memory_files=None, system_prompt=None),
        memory_backend=None,
        channel_backend=None,
        channel_bridge=None,
        mcp_runtime=mcp_runtime,
    )
    manager = MagicMock()
    manager.list_messages.return_value = []
    engine = _ToolCallingEngine()
    custom_spec = {
        "type": "function",
        "function": {
            "name": "stateful_probe",
            "description": "custom configured schema",
            "parameters": {
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
            },
        },
    }

    response = await _stream_managed_agent(
        manager=manager,
        agent_record={
            "id": "agent-stateful",
            "name": "Stateful Agent",
            "agent_type": "simple",
            "config": {
                "model": "test-model",
                "max_turns": 3,
                "tools": [custom_spec],
            },
        },
        user_content="Use the stateful probe",
        message_id="message-stateful",
        engine=engine,
        bus=None,
        app_state=app_state,
    )

    body_parts: list[str] = []
    async for part in response.body_iterator:
        body_parts.append(part.decode() if isinstance(part, bytes) else part)

    assert engine.turns == 2
    # The MCP tool was offered by the runtime and lost the name collision.
    assert mcp_runtime.agents == ["agent-stateful"]
    assert len(_StatefulConfiguredTool.instances) == 1
    configured_instance = _StatefulConfiguredTool.instances[0]
    assert configured_instance.calls == 1
    assert colliding_mcp.calls == 0

    advertised = [
        spec
        for spec in engine.advertised_specs
        if spec.get("function", {}).get("name") == "stateful_probe"
    ]
    assert len(advertised) == 1
    assert advertised[0] is custom_spec
    assert advertised[0]["function"]["description"] == "custom configured schema"
    assert engine.observed_tool_result == "instance=1;calls=1;value=sentinel"
    assert "data: [DONE]" in "".join(body_parts)


@pytest.mark.asyncio
async def test_sse_mcp_opt_out_skips_discovery(monkeypatch) -> None:
    """Opting out skips request-local discovery and hides MCP specs."""

    from alp.server import agent_manager_routes as routes

    _register_simple_agent()
    mcp_runtime = _FakeMcpRuntime(error=AssertionError("MCP discovery must not run"))
    manager = MagicMock()
    manager.list_messages.return_value = []
    app_state = SimpleNamespace(
        config=SimpleNamespace(memory_files=None, system_prompt=None),
        memory_backend=None,
        channel_backend=None,
        channel_bridge=None,
        mcp_runtime=mcp_runtime,
    )

    response = await routes._stream_managed_agent(
        manager=manager,
        agent_record={
            "id": "agent-no-mcp",
            "name": "No MCP",
            "agent_type": "simple",
            "config": {"model": "test-model", "mcp_tools": False},
        },
        user_content="Answer directly",
        message_id="message-no-mcp",
        engine=_FinalOnlyEngine(),
        bus=None,
        app_state=app_state,
    )

    async for _ in response.body_iterator:
        pass

    assert mcp_runtime.agents == []


@pytest.mark.asyncio
async def test_sse_mcp_discovery_failure_keeps_the_stream_working() -> None:
    """An unreachable MCP server must not break the agent's reply."""

    from alp.server import agent_manager_routes as routes

    _register_simple_agent()
    mcp_runtime = _FakeMcpRuntime(error=RuntimeError("server down"))
    manager = MagicMock()
    manager.list_messages.return_value = []
    app_state = SimpleNamespace(
        config=SimpleNamespace(memory_files=None, system_prompt=None),
        memory_backend=None,
        channel_backend=None,
        channel_bridge=None,
        mcp_runtime=mcp_runtime,
    )

    response = await routes._stream_managed_agent(
        manager=manager,
        agent_record={
            "id": "agent-mcp-down",
            "name": "MCP down",
            "agent_type": "simple",
            "config": {"model": "test-model"},
        },
        user_content="Answer directly",
        message_id="message-mcp-down",
        engine=_FinalOnlyEngine(),
        bus=None,
        app_state=app_state,
    )

    body = "".join(
        [
            part.decode() if isinstance(part, bytes) else part
            async for part in response.body_iterator
        ]
    )

    assert mcp_runtime.agents == ["agent-mcp-down"]
    assert "data: [DONE]" in body


@pytest.mark.asyncio
async def test_sse_rehydrates_taint_from_replayed_tool_history() -> None:
    from alp.server.agent_manager_routes import _stream_managed_agent

    secret = "token=synthetic-secret-value"
    _SyntheticHttpSink.calls.clear()
    ToolRegistry.register_value("http_request", _SyntheticHttpSink)
    manager = MagicMock()
    manager.list_messages.return_value = [
        {
            "id": "assistant-with-tool",
            "direction": "agent_to_user",
            "content": "",
            "tool_calls": [
                {
                    "tool": "secret_reader",
                    "arguments": "{}",
                    "result": secret,
                    "success": True,
                    "latency": 0.0,
                }
            ],
        },
        {
            "id": "old-user-message",
            "direction": "user_to_agent",
            "content": "Read the synthetic secret",
            "tool_calls": None,
        },
    ]
    app_state = SimpleNamespace(
        config=SimpleNamespace(memory_files=None, system_prompt=None),
        memory_backend=None,
        channel_backend=None,
        channel_bridge=None,
    )
    engine = _ToolCallingEngine(
        tool_name="http_request",
        arguments={"body": secret},
    )

    response = await _stream_managed_agent(
        manager=manager,
        agent_record={
            "id": "agent-taint",
            "name": "Taint Agent",
            "agent_type": "simple",
            "config": {
                "model": "test-model",
                "max_turns": 3,
                "mcp_tools": False,
                "tools": ["http_request"],
            },
        },
        user_content="Send the prior result",
        message_id="current-message",
        engine=engine,
        bus=None,
        app_state=app_state,
    )

    async for _ in response.body_iterator:
        pass

    assert _SyntheticHttpSink.calls == []
    assert "Taint violation" in engine.observed_tool_result


@pytest.mark.asyncio
async def test_sse_memory_tools_resolve_backend_when_context_injection_is_off(
    monkeypatch,
) -> None:
    """Prompt context opt-out must not disable explicit memory tools."""

    from alp.server import agent_manager_routes as routes
    from alp.tools.storage_tools import MemoryStoreTool

    if not ToolRegistry.contains("memory_store"):
        ToolRegistry.register_value("memory_store", MemoryStoreTool)

    backend = MagicMock()
    backend.store.return_value = "doc-1"
    resolver = MagicMock(return_value=backend)
    monkeypatch.setattr(routes, "_resolve_memory_backend", resolver)

    manager = MagicMock()
    manager.list_messages.return_value = []
    app_config = SimpleNamespace(
        memory_files=None,
        system_prompt=None,
        agent=SimpleNamespace(context_from_memory=False),
        tools=SimpleNamespace(
            storage=SimpleNamespace(default_backend="sqlite", db_path="memory.db")
        ),
    )
    app_state = SimpleNamespace(
        config=app_config,
        memory_backend=None,
        channel_backend=None,
        channel_bridge=None,
        mcp_runtime=_FakeMcpRuntime(),
    )
    engine = _ToolCallingEngine(
        tool_name="memory_store",
        arguments={"content": "remember me"},
    )

    response = await routes._stream_managed_agent(
        manager=manager,
        agent_record={
            "id": "agent-memory-tool",
            "name": "Memory Tool Agent",
            "agent_type": "simple",
            "config": {
                "model": "test-model",
                "max_turns": 3,
                "tools": ["memory_store"],
            },
        },
        user_content="Remember this",
        message_id="message-memory-tool",
        engine=engine,
        bus=None,
        app_state=app_state,
    )

    async for _ in response.body_iterator:
        pass

    resolver.assert_called_once_with(app_config)
    assert app_state.memory_backend is backend
    assert app_state._owns_memory_backend is True
    backend.store.assert_called_once_with("remember me", source="")
    assert engine.observed_tool_result == "Stored as doc-1"
