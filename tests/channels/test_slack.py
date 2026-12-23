"""Tests for the SlackChannel adapter."""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest

from alp.channels._stubs import ChannelStatus
from alp.channels.slack import SlackChannel
from alp.core.events import EventBus, EventType
from alp.core.registry import ChannelRegistry
from tests.channels.channel_test_helpers import make_common_channel_tests


@pytest.fixture(autouse=True)
def _register_slack():
    """Re-register after any registry clear."""
    if not ChannelRegistry.contains("slack"):
        ChannelRegistry.register_value("slack", SlackChannel)


TestCommonChannel = make_common_channel_tests(
    SlackChannel, "slack", constructor_kwargs={"bot_token": "xoxb-test"}
)


class TestInit:
    def test_defaults(self):
        ch = SlackChannel()
        assert ch._token == ""
        assert ch._app_token == ""
        assert ch._status == ChannelStatus.DISCONNECTED

    def test_constructor_token(self):
        ch = SlackChannel(bot_token="xoxb-my-token")
        assert ch._token == "xoxb-my-token"

    def test_env_var_fallback(self):
        with patch.dict(os.environ, {"SLACK_BOT_TOKEN": "xoxb-env"}):
            ch = SlackChannel()
            assert ch._token == "xoxb-env"

    def test_app_token_env_var(self):
        with patch.dict(os.environ, {"SLACK_APP_TOKEN": "xapp-env"}):
            ch = SlackChannel()
            assert ch._app_token == "xapp-env"

    def test_constructor_overrides_env(self):
        with patch.dict(os.environ, {"SLACK_BOT_TOKEN": "xoxb-env"}):
            ch = SlackChannel(bot_token="xoxb-explicit")
            assert ch._token == "xoxb-explicit"


class TestSend:
    def test_send_success(self):
        ch = SlackChannel(bot_token="xoxb-test")

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"ok": True}

        with patch("httpx.post", return_value=mock_response) as mock_post:
            result = ch.send("C1234567890", "Hello Slack!")
            assert result is True
            mock_post.assert_called_once()
            call_args = mock_post.call_args
            url = call_args[0][0]
            assert "slack.com/api/chat.postMessage" in url
            headers = call_args[1]["headers"]
            assert headers["Authorization"] == "Bearer xoxb-test"
            payload = call_args[1]["json"]
            assert payload["channel"] == "C1234567890"
            assert payload["text"] == "Hello Slack!"

    def test_send_with_thread(self):
        ch = SlackChannel(bot_token="xoxb-test")

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"ok": True}

        with patch("httpx.post", return_value=mock_response) as mock_post:
            ch.send("C123", "Reply", conversation_id="1234567890.123456")
            payload = mock_post.call_args[1]["json"]
            assert payload["thread_ts"] == "1234567890.123456"

    def test_send_api_error(self):
        ch = SlackChannel(bot_token="xoxb-test")

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"ok": False, "error": "channel_not_found"}

        with patch("httpx.post", return_value=mock_response):
            result = ch.send("C123", "Hello!")
            assert result is False

    def test_send_http_failure(self):
        ch = SlackChannel(bot_token="xoxb-test")

        mock_response = MagicMock()
        mock_response.status_code = 500

        with patch("httpx.post", return_value=mock_response):
            result = ch.send("C123", "Hello!")
            assert result is False

    def test_send_exception(self):
        ch = SlackChannel(bot_token="xoxb-test")

        with patch("httpx.post", side_effect=ConnectionError("refused")):
            result = ch.send("C123", "Hello!")
            assert result is False

    def test_send_no_token(self):
        ch = SlackChannel()
        result = ch.send("C123", "Hello!")
        assert result is False

    def test_send_publishes_event(self):
        bus = EventBus(record_history=True)
        ch = SlackChannel(bot_token="xoxb-test", bus=bus)

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"ok": True}

        with patch("httpx.post", return_value=mock_response):
            ch.send("C123", "Hello!")

        event_types = [e.event_type for e in bus.history]
        assert EventType.CHANNEL_MESSAGE_SENT in event_types


class TestStatus:
    def test_no_token_connect_error(self):
        ch = SlackChannel()
        ch.connect()
        assert ch.status() == ChannelStatus.ERROR


class TestSocketModeEvents:
    """Bot posts (ALP's own replies included) are never answered."""

    @pytest.fixture
    def deliver(self, monkeypatch):
        import sys
        import types

        listeners: list = []
        received: list = []
        # For each acknowledgement, how many messages were handled before it.
        acks: list[int] = []

        class _Client:
            def __init__(self, **_kwargs):
                self.socket_mode_request_listeners = listeners

            def connect(self):
                pass

            def disconnect(self):
                pass

            def send_socket_mode_response(self, _response):
                acks.append(len(received))

        modules = {
            "slack_sdk.socket_mode": types.SimpleNamespace(SocketModeClient=_Client),
            "slack_sdk.socket_mode.request": types.SimpleNamespace(
                SocketModeRequest=object
            ),
            "slack_sdk.socket_mode.response": types.SimpleNamespace(
                SocketModeResponse=lambda **kw: kw
            ),
            "slack_sdk.web": types.SimpleNamespace(WebClient=lambda **_: None),
        }
        for name, module in modules.items():
            monkeypatch.setitem(sys.modules, name, module)

        ch = SlackChannel(bot_token="xoxb-test", app_token="xapp-test")
        ch.on_message(received.append)
        ch._stop_event.set()
        ch._socket_mode_loop()
        (listener,) = listeners

        def _deliver(event: dict) -> list:
            req = types.SimpleNamespace(
                type="events_api", payload={"event": event}, envelope_id="e1"
            )
            listener(_Client(), req)
            return received

        _deliver.acks = acks
        return _deliver

    def test_a_user_message_is_delivered(self, deliver):
        received = deliver(
            {"type": "message", "user": "U1", "text": "hi", "channel": "D1", "ts": "1"}
        )
        assert [(m.sender, m.conversation_id) for m in received] == [("U1", "D1")]

    def test_a_bot_message_is_not(self, deliver):
        received = deliver(
            {
                "type": "message",
                "user": "U1",
                "bot_id": "B1",
                "text": "ALP's reply",
                "channel": "D1",
                "ts": "2",
            }
        )
        assert received == []

    def test_an_event_is_acknowledged_before_the_agent_runs(self, deliver):
        """Regression: Slack waits three seconds, then sends the event again."""
        received = deliver(
            {"type": "message", "user": "U1", "text": "hi", "channel": "D1", "ts": "1"}
        )
        assert len(received) == 1
        assert deliver.acks == [0]

    def test_a_redelivered_message_is_handled_once(self, deliver):
        event = {"type": "message", "user": "U1", "text": "hi", "channel": "D1"}
        for ts in ("1", "1", "2", "1"):
            received = deliver({**event, "ts": ts})
        other_channel = deliver({**event, "channel": "D2", "ts": "1"})
        assert [m.message_id for m in received[:2]] == ["1", "2"]
        assert len(other_channel) == 3
        assert len(deliver.acks) == 5

    def test_the_memory_of_handled_messages_is_bounded(self, monkeypatch):
        monkeypatch.setattr("alp.channels.slack._MAX_SEEN", 3)
        ch = SlackChannel(bot_token="xoxb-test")
        for ts in range(10):
            assert ch._first_delivery({"channel": "D1", "ts": str(ts)})
        assert [ts for _channel, ts in ch._seen] == ["7", "8", "9"]
