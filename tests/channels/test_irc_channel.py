"""Tests for the IRCChannel adapter."""

from __future__ import annotations

import contextlib
import os
import socket
import threading
from unittest.mock import patch

import pytest

from alp.channels._stubs import ChannelStatus
from alp.channels.irc_channel import IRCChannel
from alp.core.events import EventBus, EventType
from alp.core.registry import ChannelRegistry
from tests.channels.channel_test_helpers import make_common_channel_tests


@pytest.fixture(autouse=True)
def _register_irc():
    """Re-register after any registry clear."""
    if not ChannelRegistry.contains("irc"):
        ChannelRegistry.register_value("irc", IRCChannel)


TestCommonChannel = make_common_channel_tests(
    IRCChannel,
    "irc",
    constructor_kwargs={
        "server": "irc.example.com",
        "nick": "alp",
        "password": "pass123",
    },
)


class TestInit:
    def test_defaults(self):
        ch = IRCChannel()
        assert ch._server == ""
        assert ch._nick == ""
        assert ch._password == ""
        assert ch._port == 6667
        assert ch._status == ChannelStatus.DISCONNECTED

    def test_constructor_params(self):
        ch = IRCChannel(server="irc.example.com", nick="alp", password="pass123")
        assert ch._server == "irc.example.com"
        assert ch._nick == "alp"
        assert ch._password == "pass123"

    def test_env_var_fallback(self):
        with patch.dict(
            os.environ,
            {
                "IRC_SERVER": "irc.env.com",
                "IRC_NICK": "envbot",
                "IRC_PASSWORD": "envpass",
                "IRC_PORT": "6697",
            },
        ):
            ch = IRCChannel()
            assert ch._server == "irc.env.com"
            assert ch._nick == "envbot"
            assert ch._password == "envpass"
            assert ch._port == 6697

    def test_constructor_overrides_env(self):
        with patch.dict(
            os.environ,
            {
                "IRC_SERVER": "irc.env.com",
                "IRC_NICK": "envbot",
                "IRC_PASSWORD": "envpass",
            },
        ):
            ch = IRCChannel(
                server="irc.explicit.com",
                nick="explicit",
                password="explicit-pass",
            )
            assert ch._server == "irc.explicit.com"
            assert ch._nick == "explicit"
            assert ch._password == "explicit-pass"


class _Server:
    """An IRC server for one client. It welcomes, lets join, and answers PING."""

    def __init__(self, replies: dict[str, str] | None = None) -> None:
        self.replies = {
            "USER": "PING :check\r\n:s 001 alp :Welcome\r\n:s 422 alp :No MOTD",
            "JOIN": ":s 353 alp = #ops :alp\r\n:s 366 alp #ops :End of names",
            "PING": ":s PONG s :alp",
            **(replies or {}),
        }
        self.lines: list[str] = []
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        client, _ = self._listener.accept()
        # After a refusal the client leaves without reading the rest.
        with (
            contextlib.suppress(ConnectionResetError),
            client,
            client.makefile("rb") as received,
        ):
            for raw in received:
                line = raw.decode().rstrip("\r\n")
                self.lines.append(line)
                answer = self.replies.get(line.split(" ")[0])
                if answer:
                    client.sendall(f"{answer}\r\n".encode())
                if line == "QUIT" or (answer or "").startswith("ERROR"):
                    return

    def close(self) -> list[str]:
        """Every line the client sent."""
        self._thread.join(timeout=10)
        self._listener.close()
        return self.lines


@pytest.fixture
def send(monkeypatch):
    """Send through a real socket; the result and the lines the server got."""
    monkeypatch.setattr("alp.channels.irc_channel._LINE_PAUSE_SECONDS", 0)

    def _send(content: str, to: str = "#ops", *, bus=None, **replies: str):
        server = _Server(replies)
        ch = IRCChannel(
            server="127.0.0.1", port=server.port, nick="alp", password="pw", bus=bus
        )
        ok = ch.send(to, content)
        return ok, server.close()

    return _send


class TestSend:
    def test_signs_in_joins_and_sends(self, send):
        ok, lines = send("Hello!")
        assert ok is True
        assert lines == [
            "PASS pw",
            "NICK alp",
            "USER alp 0 * :alp",
            "PONG :check",
            "JOIN #ops",
            "PRIVMSG #ops :Hello!",
            "PING :alp",
            "QUIT",
        ]

    def test_a_person_is_written_to_without_joining(self, send):
        ok, lines = send("Hello!", to="boss")
        assert ok is True
        assert "PRIVMSG boss :Hello!" in lines
        assert not [line for line in lines if line.startswith("JOIN")]

    def test_line_breaks_start_no_commands(self, send):
        """Regression: the second line of a message ran as an IRC command."""
        ok, lines = send("Summary:\nJOIN #secret\r\n\rPRIVMSG boss :I quit\x00")
        assert ok is True
        assert [line for line in lines if "secret" in line or "boss" in line] == [
            "PRIVMSG #ops :JOIN #secret",
            "PRIVMSG #ops :PRIVMSG boss :I quit",
        ]

    @pytest.mark.parametrize("target", ["", "#a\r\nQUIT", "#a b", "#a\0"])
    def test_an_unsafe_target_is_refused(self, target):
        ch = IRCChannel(server="127.0.0.1", port=1, nick="alp")
        with patch("socket.create_connection") as connect:
            assert ch.send(target, "Hello!") is False
        connect.assert_not_called()

    def test_a_long_line_is_split_between_characters(self, send):
        text = "ü" * 1000
        ok, lines = send(text)
        parts = [line for line in lines if line.startswith("PRIVMSG")]
        assert ok is True
        assert all(len(part.encode()) <= 400 for part in parts)
        assert "".join(part.removeprefix("PRIVMSG #ops :") for part in parts) == text

    @pytest.mark.parametrize(
        "replies",
        [
            {"USER": ":s 433 * alp :Nickname is already in use"},
            {"USER": "ERROR :Closing link"},
            {"JOIN": ":s 473 alp #ops :Cannot join channel (+i)"},
            {"PRIVMSG": ":s 404 alp #ops :Cannot send to channel"},
        ],
    )
    def test_a_refusal_is_a_failure(self, send, replies):
        """Regression: nobody read the answers, so every send succeeded."""
        bus = EventBus(record_history=True)
        ok, _ = send("Hello!", bus=bus, **{"QUIT": "", **replies})
        assert ok is False
        assert not bus.history

    def test_send_failure_exception(self):
        ch = IRCChannel(server="127.0.0.1", nick="alp")
        with patch("socket.create_connection", side_effect=ConnectionError("refused")):
            assert ch.send("#channel", "Hello!") is False

    def test_send_no_config(self):
        ch = IRCChannel()
        result = ch.send("#channel", "Hello!")
        assert result is False

    def test_send_publishes_event(self, send):
        bus = EventBus(record_history=True)
        send("Hello!", bus=bus)
        event_types = [e.event_type for e in bus.history]
        assert EventType.CHANNEL_MESSAGE_SENT in event_types


class TestStatus:
    def test_no_server_connect_error(self):
        ch = IRCChannel()
        ch.connect()
        assert ch.status() == ChannelStatus.ERROR
