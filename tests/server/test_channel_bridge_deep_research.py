"""Test ChannelBridge routes to DeepResearchAgent."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

# [channel.twilio] allowed_senders = ["+15551234567"]
CHANNEL_CONFIG = SimpleNamespace(
    twilio=SimpleNamespace(allowed_senders=["+15551234567"])
)


def test_handle_chat_uses_deep_research_agent() -> None:
    """When a DeepResearch agent is configured, route through it."""
    from alp.server.channel_bridge import ChannelBridge
    from alp.server.session_store import SessionStore

    mock_agent = MagicMock()
    mock_agent.run.return_value = MagicMock(content="Found 3 results about Spain.")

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
    mock_agent.run.assert_called_once()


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
    mock_agent.run.assert_not_called()
