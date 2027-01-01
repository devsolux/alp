"""Test ChannelBridge routes to DeepResearchAgent."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import MagicMock

from alp.core.types import ToolResult
from alp.tools._stubs import BaseTool, ToolSpec

# [channel.twilio] allowed_senders = ["+15551234567"]
CHANNEL_CONFIG = SimpleNamespace(
    twilio=SimpleNamespace(allowed_senders=["+15551234567"])
)


def test_handle_chat_uses_deep_research_agent() -> None:
    """When a DeepResearch agent is configured, route through it."""
    from alp.server.channel_bridge import ChannelBridge
    from alp.server.session_store import SessionStore

    mock_agent = MagicMock()
    mock_agent.fork.return_value.run.return_value = MagicMock(
        content="Found 3 results about Spain."
    )

    bridge = ChannelBridge(
        channels={},
        session_store=SessionStore(db_path=":memory:"),
        bus=MagicMock(),
        channel_config=CHANNEL_CONFIG,
        deep_research_agent=mock_agent,
    )

    result = bridge.handle_incoming(
        sender_id="+15551234567",
        content="When was my last trip to Spain?",
        channel_type="twilio",
    )

    assert "Spain" in result
    mock_agent.fork.return_value.run.assert_called_once()


def test_handle_chat_prefers_the_system_handler() -> None:
    """With a system, chat goes through the handler wire_channel installs."""
    from alp.server.channel_bridge import ChannelBridge
    from alp.server.session_store import SessionStore

    mock_system = MagicMock()
    mock_system.answer_channel_message.return_value = "Generic response"
    mock_agent = MagicMock()

    bridge = ChannelBridge(
        channels={},
        session_store=SessionStore(db_path=":memory:"),
        bus=MagicMock(),
        channel_config=CHANNEL_CONFIG,
        system=mock_system,
        deep_research_agent=mock_agent,
    )

    result = bridge.handle_incoming(
        sender_id="+15551234567",
        content="Hello",
        channel_type="twilio",
    )

    assert result == "Generic response"
    mock_system.answer_channel_message.assert_called_once()
    mock_agent.fork.assert_not_called()


class _KnowledgeSearch(BaseTool):
    tool_id = "knowledge_search"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="knowledge_search",
            description="Search",
            parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        )

    def execute(self, **params) -> ToolResult:
        return ToolResult(tool_name="knowledge_search", content="a hit", success=True)


def test_senders_at_the_same_time_do_not_share_a_run() -> None:
    """Regression: all senders ran on one agent, so its loop guard counted the
    same search by several of them as one run that repeats itself."""
    from alp.agents.deep_research import DeepResearchAgent
    from alp.server.channel_bridge import ChannelBridge
    from alp.server.session_store import SessionStore

    senders = [f"+1555000000{i}" for i in range(4)]
    together = threading.Barrier(len(senders), timeout=10)

    def generate(messages, **kwargs):
        together.wait()
        results = [m.text for m in messages if m.role == "tool"]
        if len(results) == 2:
            return {"content": ", ".join(results), "usage": {}}
        search = {"name": "knowledge_search", "arguments": json.dumps({"query": "x"})}
        return {"content": "", "tool_calls": [{"id": "c", **search}], "usage": {}}

    bridge = ChannelBridge(
        channels={},
        session_store=SessionStore(db_path=":memory:"),
        bus=MagicMock(),
        channel_config=SimpleNamespace(
            sendblue=SimpleNamespace(allowed_senders=senders)
        ),
        deep_research_agent=DeepResearchAgent(
            engine=SimpleNamespace(engine_id="fake", is_cloud=False, generate=generate),
            model="m",
            tools=[_KnowledgeSearch()],
        ),
    )

    with ThreadPoolExecutor(len(senders)) as pool:
        answers = pool.map(
            lambda sender: bridge.handle_incoming(sender, "Any invoice?", "sendblue"),
            senders,
        )

    assert list(answers) == ["a hit, a hit"] * len(senders)
