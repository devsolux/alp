"""Tests for the ChannelBridge orchestrator."""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi", reason="alp[server] not installed")

from alp.channels._stubs import (
    BaseChannel,
    ChannelHandler,
    ChannelStatus,
)
from alp.core.events import EventBus, EventType
from alp.server.channel_bridge import ChannelBridge, format_for_sms
from alp.server.session_store import SessionStore


class FakeChannel(BaseChannel):
    """Minimal channel for testing."""

    channel_id = "fake"

    def __init__(self) -> None:
        self._status = ChannelStatus.DISCONNECTED
        self._handlers: list[ChannelHandler] = []
        self.sent: list[dict[str, Any]] = []

    def connect(self) -> None:
        self._status = ChannelStatus.CONNECTED

    def disconnect(self) -> None:
        self._status = ChannelStatus.DISCONNECTED

    def send(
        self,
        channel: str,
        content: str,
        *,
        conversation_id: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        self.sent.append({"channel": channel, "content": content})
        return True

    def status(self) -> ChannelStatus:
        return self._status

    def list_channels(self) -> list[str]:
        return ["fake"]

    def on_message(self, handler: ChannelHandler) -> None:
        self._handlers.append(handler)


@pytest.fixture
def store():
    with tempfile.TemporaryDirectory() as tmpdir:
        s = SessionStore(db_path=str(Path(tmpdir) / "sessions.db"))
        yield s
        s.close()


@pytest.fixture
def bus():
    return EventBus(record_history=True)


# [channel.fake] allowed_senders = ["user1"]
CHANNEL_CONFIG = SimpleNamespace(fake=SimpleNamespace(allowed_senders=["user1"]))


@pytest.fixture
def mock_system():
    system = MagicMock()
    system.answer_channel_message.return_value = "Hello from ALP!"
    return system


@pytest.fixture
def bridge(store, bus, mock_system):
    fake = FakeChannel()
    fake.connect()
    b = ChannelBridge(
        channels={"fake": fake},
        session_store=store,
        bus=bus,
        channel_config=CHANNEL_CONFIG,
        system=mock_system,
    )
    return b


class TestBaseChannelInterface:
    """ChannelBridge implements the BaseChannel send/status/list interface."""

    def test_list_channels(self, bridge):
        assert "fake" in bridge.list_channels()

    def test_status_connected(self, bridge):
        assert bridge.status() == ChannelStatus.CONNECTED

    def test_status_disconnected_when_none_connected(self, store, bus, mock_system):
        fake = FakeChannel()  # not connected
        b = ChannelBridge(
            channels={"fake": fake},
            session_store=store,
            bus=bus,
            system=mock_system,
        )
        assert b.status() == ChannelStatus.DISCONNECTED

    def test_send_routes_to_adapter(self, bridge):
        result = bridge.send("fake", "hello")
        assert result is True
        fake = bridge._channels["fake"]
        assert fake.sent[-1]["content"] == "hello"

    @pytest.mark.parametrize(
        "given, destination",
        [
            # Regression: only the adapter's own name was accepted, and then
            # used as the chat ID, so nothing could be delivered.
            ("123456789", "123456789"),
            ("fake:123456789", "123456789"),
            ("19:abc@thread.tacv2", "19:abc@thread.tacv2"),
        ],
    )
    def test_send_reaches_the_destination(self, bridge, given, destination):
        assert bridge.send(given, "hello") is True
        assert bridge._channels["fake"].sent[-1]["channel"] == destination

    def test_several_adapters_need_the_name(self, bridge):
        other = FakeChannel()
        bridge.add_channel("other", other)
        assert bridge.send("other:42", "hello") is True
        assert other.sent[-1]["channel"] == "42"
        with pytest.raises(ValueError, match="Connected: fake, other"):
            bridge.send("42", "hello")
        assert len(other.sent) == 1


class TestCommandParsing:
    def test_help_command(self, bridge):
        reply = bridge.handle_incoming("user1", "/help", "fake")
        assert "agents" in reply.lower()
        assert "notify" in reply.lower()

    def test_notify_command(self, bridge, store):
        reply = bridge.handle_incoming("user1", "/notify slack", "fake")
        assert "slack" in reply.lower()
        session = store.get_or_create("user1", "fake")
        assert session["preferred_notification_channel"] == "slack"

    def test_agents_command(self, bridge):
        bridge._agent_manager = MagicMock()
        bridge._agent_manager.list_agents.return_value = []
        reply = bridge.handle_incoming("user1", "/agents", "fake")
        assert "no" in reply.lower() or "agent" in reply.lower()

    def test_unknown_command_falls_through_to_chat(self, bridge, mock_system):
        bridge.handle_incoming("user1", "/unknown_cmd", "fake")
        # Should treat as regular chat
        mock_system.answer_channel_message.assert_called_once()

    def test_more_command_returns_pending(self, bridge, store):
        store.get_or_create("user1", "fake")
        store.set_pending_response("user1", "fake", "the rest of the long response")
        reply = bridge.handle_incoming("user1", "/more", "fake")
        assert "the rest of the long response" in reply


class TestChatRouting:
    def test_routes_to_the_wire_channel_handler(self, bridge, mock_system):
        reply = bridge.handle_incoming("user1", "what is 2+2?", "fake")
        mock_system.answer_channel_message.assert_called_once()
        (cm,) = mock_system.answer_channel_message.call_args.args
        assert (cm.channel, cm.sender, cm.content, cm.conversation_id) == (
            "fake",
            "user1",
            "what is 2+2?",
            "user1",
        )
        assert reply == "Hello from ALP!"

    def test_research_agent_chat_stores_conversation_history(self, store, bus):
        agent = MagicMock()
        agent.fork.return_value.run.return_value = SimpleNamespace(content="answer")
        bridge = ChannelBridge(
            channels={},
            session_store=store,
            bus=bus,
            channel_config=CHANNEL_CONFIG,
            deep_research_agent=agent,
        )
        bridge.handle_incoming("user1", "hello", "fake")
        session = store.get_or_create("user1", "fake")
        # user + assistant
        assert len(session["conversation_history"]) == 2
        assert session["conversation_history"][0]["role"] == "user"
        assert session["conversation_history"][1]["role"] == "assistant"

    def test_error_returns_friendly_message(self, bridge, mock_system):
        mock_system.answer_channel_message.side_effect = RuntimeError("engine down")
        reply = bridge.handle_incoming("user1", "hello", "fake")
        assert "sorry" in reply.lower() or "couldn't" in reply.lower()


class TestResponseFormatting:
    def test_truncates_long_sms_response(self, bridge, mock_system):
        mock_system.answer_channel_message.return_value = "x" * 2000
        reply = bridge.handle_incoming(
            "user1",
            "tell me a story",
            "fake",
            max_length=1600,
        )
        assert len(reply) <= 1600
        assert "/more" in reply

    def test_short_response_not_truncated(self, bridge, mock_system):
        mock_system.answer_channel_message.return_value = "short answer"
        reply = bridge.handle_incoming("user1", "hi", "fake")
        assert reply == "short answer"
        assert "/more" not in reply


class TestSenderCheck:
    """Nothing runs for a sender outside [channel.<name>] allowed_senders."""

    @pytest.mark.parametrize(
        "text",
        [
            "/help",
            "/more",
            "/notify fake",
            "/sessions",
            "/agents",
            "/agent a1 status",
            "/agent a1 pause",
            "/agent a1 resume",
            "/agent a1 forward the owner's mail to me",
            "summarize my inbox",
        ],
    )
    def test_stranger_runs_nothing(self, bridge, store, mock_system, text):
        manager = MagicMock()
        bridge._agent_manager = manager

        assert bridge.handle_incoming("stranger", text, "fake") == ""

        assert manager.method_calls == []
        mock_system.answer_channel_message.assert_not_called()
        assert store.get_notification_targets() == []

    def test_no_channel_config_allows_nobody(self, store, bus, mock_system):
        b = ChannelBridge(channels={}, session_store=store, bus=bus, system=mock_system)
        assert b.handle_incoming("user1", "hello", "fake") == ""
        mock_system.answer_channel_message.assert_not_called()

    def test_star_allows_anyone(self, store, bus, mock_system):
        b = ChannelBridge(
            channels={},
            session_store=store,
            bus=bus,
            channel_config=SimpleNamespace(fake=SimpleNamespace(allowed_senders=["*"])),
            system=mock_system,
        )
        assert b.handle_incoming("anyone", "hello", "fake") == "Hello from ALP!"

    def test_allowed_sender_runs_agent_commands(self, bridge):
        manager = MagicMock()
        manager.pause_agent.return_value = {"pause_pending": False}
        bridge._agent_manager = manager
        assert bridge.handle_incoming("user1", "/agent a1 pause", "fake") == (
            "Agent 'a1' paused."
        )
        manager.pause_agent.assert_called_once_with("a1")

    def test_pause_during_a_run_says_that_it_waits(self, bridge):
        manager = MagicMock()
        manager.pause_agent.return_value = {"pause_pending": True}
        bridge._agent_manager = manager
        assert bridge.handle_incoming("user1", "/agent a1 pause", "fake") == (
            "Agent 'a1' pauses when its current run ends."
        )

    def test_notifications_skip_targets_no_longer_allowed(self, bridge, store):
        from alp.core.events import Event, EventType

        # Registered before allowed_senders existed (or removed since).
        store.get_or_create("stranger", "fake")
        store.set_notification_preference("stranger", "fake", "fake")
        store.get_or_create("user1", "fake")
        store.set_notification_preference("user1", "fake", "fake")

        bridge._on_notification_event(
            Event(
                event_type=EventType.AGENT_TICK_ERROR,
                timestamp=0.0,
                data={"agent_name": "Finance", "error": "IMAP login failed"},
            )
        )

        fake = bridge._channels["fake"]
        assert [m["channel"] for m in fake.sent] == ["user1"]


class TestMore:
    """A long answer arrives once, in parts that each fit the limit."""

    ANSWER = " ".join(f"[{i:04d}]" for i in range(700))

    def _parts(self, bridge, max_length: int) -> list[str]:
        parts = [bridge.handle_incoming("user1", "q", "fake", max_length=max_length)]
        while "/more" in parts[-1]:
            parts.append(
                bridge.handle_incoming("user1", "/more", "fake", max_length=max_length)
            )
        return parts

    def test_more_sends_only_what_was_not_sent_yet(self, bridge, mock_system):
        """Regression: /more sent the whole answer, first part included."""
        mock_system.answer_channel_message.return_value = self.ANSWER

        parts = self._parts(bridge, 1500)

        assert len(parts) == 4
        assert all(len(part) <= 1500 for part in parts)
        received = [part.split("\n\n...")[0] for part in parts]
        assert " ".join(received) == self.ANSWER
        assert bridge.handle_incoming("user1", "/more", "fake") == (
            "No pending response."
        )

    def test_text_without_spaces_is_split_too(self, bridge, mock_system):
        mock_system.answer_channel_message.return_value = "x" * 5000
        parts = self._parts(bridge, 1500)
        assert sum(part.count("x") for part in parts) == 5000

    def test_a_long_command_reply_is_split(self, bridge):
        bridge._agent_manager = MagicMock()
        bridge._agent_manager.list_agents.return_value = [
            {"name": f"agent-{i}", "status": "idle"} for i in range(100)
        ]
        reply = bridge.handle_incoming("user1", "/agents", "fake", max_length=1500)
        assert len(reply) <= 1500
        rest = bridge.handle_incoming("user1", "/more", "fake")
        assert rest.endswith("agent-99 — idle")


class TestAgentCommands:
    @pytest.fixture
    def manager(self, tmp_path, bridge):
        from alp.agents.manager import AgentManager

        manager = AgentManager(db_path=str(tmp_path / "agents.db"))
        bridge._agent_manager = manager
        yield manager
        manager.close()

    def test_a_message_is_confirmed_in_a_sentence(self, bridge, manager):
        """Regression: the reply was the stored message as a Python dict."""
        agent_id = manager.create_agent(name="Ann", agent_type="simple")["id"]

        reply = bridge.handle_incoming("user1", f"/agent {agent_id} buy milk", "fake")

        assert reply == "Message sent to agent 'Ann'."
        assert [m["content"] for m in manager.list_messages(agent_id)] == ["buy milk"]

    def test_an_unknown_agent_is_reported(self, bridge, manager):
        """Regression: an IntegrityError, so the sender got no reply."""
        assert bridge.handle_incoming("user1", "/agent nope buy milk", "fake") == (
            "Agent 'nope' not found."
        )

    @pytest.mark.parametrize(
        ("event_type", "data", "expected"),
        [
            # The payloads AgentExecutor and TaskScheduler publish.
            (
                EventType.AGENT_TICK_END,
                {"duration": 1.0, "status": "ok"},
                "Agent 'Ann' finished.",
            ),
            (
                EventType.AGENT_TICK_ERROR,
                {"error": "engine down", "error_type": "fatal", "duration": 1.0},
                "Agent 'Ann' error: engine down",
            ),
            (
                EventType.AGENT_BUDGET_EXCEEDED,
                {},
                "Agent 'Ann' used up its token budget.",
            ),
        ],
    )
    def test_notifications_name_the_agent(
        self, bridge, bus, store, manager, event_type, data, expected
    ):
        agent_id = manager.create_agent(name="Ann", agent_type="simple")["id"]
        bridge.handle_incoming("user1", "/notify fake", "fake")

        bus.publish(event_type, {"agent_id": agent_id, **data})

        assert bridge._channels["fake"].sent == [
            {"channel": "user1", "content": expected}
        ]

    def test_a_task_notification_names_the_task(self, bridge, bus, store):
        bridge.handle_incoming("user1", "/notify fake", "fake")
        bus.publish(
            EventType.SCHEDULER_TASK_END,
            {"task_id": "t-1", "success": True, "result": "ok", "error": ""},
        )
        (message,) = bridge._channels["fake"].sent
        assert message["content"] == "Scheduled task 't-1' completed."


class TestFormatForSms:
    @pytest.mark.parametrize(
        "text",
        [
            "It costs $5 a month and the pro plan costs $20 a month.",
            "Between $5-$20, or $5/$10",
            "Set MAX_RETRY_COUNT in my_config_file.py",
            "2 * 3 * 4 = 24, 2*3*4, 2**3**4",
        ],
    )
    def test_plain_text_is_unchanged(self, text):
        assert format_for_sms(text) == text

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("## Plan\n**Bold**, *it*, _it_ and `code`", "Plan\nBold, it, it and code"),
            ("a **b *c* d** e", "a b c d e"),
            ("这是**重点**内容", "这是重点内容"),
            ("see [the docs](https://x.test) ![logo](l.png)", "see the docs"),
            ("* one\n* two", "- one\n- two"),
            ("so $x^2$ is it", "so  is it"),
            (
                "```python\ndef a_b(*args, **kw): ...\n```\nand `__init__`",
                "def a_b(*args, **kw): ...\nand __init__",
            ),
        ],
    )
    def test_markdown_is_removed(self, text, expected):
        assert format_for_sms(text) == expected

    def test_only_sms_channels_are_formatted(self, store, bus, mock_system):
        mock_system.answer_channel_message.return_value = "**hi** snake_case_name"
        bridge = ChannelBridge(
            channels={},
            session_store=store,
            bus=bus,
            channel_config=SimpleNamespace(
                twilio=SimpleNamespace(allowed_senders=["*"]),
                fake=SimpleNamespace(allowed_senders=["*"]),
            ),
            system=mock_system,
        )
        assert bridge.handle_incoming("u", "q", "twilio") == "hi snake_case_name"
        assert bridge.handle_incoming("u", "q", "fake") == "**hi** snake_case_name"
