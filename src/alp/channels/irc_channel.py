"""IRCChannel — IRC adapter using stdlib socket."""

from __future__ import annotations

import logging
import os
import socket
import ssl
import time
from collections.abc import Iterator
from typing import Any, BinaryIO

from alp.channels._stubs import (
    BaseChannel,
    ChannelHandler,
    ChannelStatus,
)
from alp.core.events import EventBus, EventType
from alp.core.registry import ChannelRegistry

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 15.0
# A line may have 512 bytes, including the sender the server puts in front.
_MAX_LINE_BYTES = 380
# Servers disconnect a client that sends many lines at once.
_BURST_LINES = 5
_LINE_PAUSE_SECONDS = 1.0
# The nick or the password was not accepted, or the client is banned.
_SIGN_IN_ERRORS = frozenset({"431", "432", "433", "436", "437", "463", "464", "465"})


class _IRCError(Exception):
    """The server refused the connection or the message."""


def _split_line(line: str, limit: int) -> Iterator[str]:
    """*line* in parts of at most *limit* UTF-8 bytes."""
    data = line.encode("utf-8", errors="replace")
    while len(data) > limit:
        end = limit
        # Not inside a character: its later bytes start with the bits 10.
        while data[end] & 0xC0 == 0x80:
            end -= 1
        yield data[:end].decode()
        data = data[end:]
    yield data.decode()


@ChannelRegistry.register("irc")
class IRCChannel(BaseChannel):
    """IRC channel adapter using stdlib socket (send-only).

    Parameters
    ----------
    server:
        IRC server hostname.  Falls back to ``IRC_SERVER`` env var.
    port:
        IRC server port (default 6667).  Falls back to ``IRC_PORT`` env var.
    nick:
        IRC nickname.  Falls back to ``IRC_NICK`` env var.
    password:
        Optional server password.  Falls back to ``IRC_PASSWORD`` env var.
    use_tls:
        Whether to use TLS for the connection (default ``False``).
    bus:
        Optional event bus for publishing channel events.
    """

    channel_id = "irc"

    def __init__(
        self,
        server: str = "",
        *,
        port: int = 6667,
        nick: str = "",
        password: str = "",
        use_tls: bool = False,
        bus: EventBus | None = None,
    ) -> None:
        self._server = server or os.environ.get("IRC_SERVER", "")
        self._port = int(os.environ.get("IRC_PORT", str(port)))
        self._nick = nick or os.environ.get("IRC_NICK", "")
        self._password = password or os.environ.get("IRC_PASSWORD", "")
        self._use_tls = use_tls
        self._bus = bus
        self._handlers: list[ChannelHandler] = []
        self._status = ChannelStatus.DISCONNECTED

    # -- connection lifecycle ---------------------------------------------------

    def connect(self) -> None:
        """Mark as connected (send-only — no persistent connection)."""
        if not self._server:
            logger.warning("No IRC server configured")
            self._status = ChannelStatus.ERROR
            return
        if not self._nick:
            logger.warning("No IRC nick configured")
            self._status = ChannelStatus.ERROR
            return
        self._status = ChannelStatus.CONNECTED

    def disconnect(self) -> None:
        """Mark as disconnected."""
        self._status = ChannelStatus.DISCONNECTED

    # -- send / receive --------------------------------------------------------

    def send(
        self,
        channel: str,
        content: str,
        *,
        conversation_id: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        """Send *content* to an IRC channel or nick over a new connection.

        IRC has no multi-line messages: each line is sent as its own message.
        """
        if not self._server or not self._nick:
            logger.warning("Cannot send: IRC server or nick not configured")
            return False

        # In IRC a line break ends the command and a space ends the target, so
        # either one would let the text run commands of its own.
        if not channel or any(c in channel for c in "\r\n\0 "):
            logger.warning("Cannot send: %r is not an IRC channel or nick", channel)
            return False
        limit = max(_MAX_LINE_BYTES - len(channel.encode()), 64)
        lines = [
            part
            for line in content.replace("\0", "").replace("\r", "\n").split("\n")
            if line.strip()
            for part in _split_line(line, limit)
        ]
        if not lines:
            return False

        try:
            with self._open() as sock, sock.makefile("rb") as replies:
                self._deliver(sock, replies, channel, lines)
        except (OSError, _IRCError) as exc:
            logger.warning("IRC send through %s failed: %s", self._server, exc)
            return False
        self._publish_sent(channel, content, conversation_id)
        return True

    def _open(self) -> socket.socket:
        sock = socket.create_connection(
            (self._server, self._port), timeout=_TIMEOUT_SECONDS
        )
        if not self._use_tls:
            return sock
        try:
            return ssl.create_default_context().wrap_socket(
                sock, server_hostname=self._server
            )
        except BaseException:
            sock.close()
            raise

    def _deliver(
        self, sock: socket.socket, replies: BinaryIO, target: str, lines: list[str]
    ) -> None:
        """Sign in, send *lines* to *target* and wait until the server has them."""

        def command(line: str) -> None:
            sock.sendall(f"{line}\r\n".encode())

        if self._password:
            command(f"PASS {self._password}")
        command(f"NICK {self._nick}")
        command(f"USER {self._nick} 0 * :{self._nick}")
        self._wait_for(sock, replies, "001", target)
        if target[0] in "#&+!":
            # Most channels take messages from their members only.
            command(f"JOIN {target}")
            self._wait_for(sock, replies, "366", target)
        for index, line in enumerate(lines):
            if index >= _BURST_LINES:
                time.sleep(_LINE_PAUSE_SECONDS)
            command(f"PRIVMSG {target} :{line}")
        # PRIVMSG has no answer of its own. The one to this PING comes after
        # every refusal.
        command("PING :alp")
        self._wait_for(sock, replies, "PONG", target)
        command("QUIT")

    @staticmethod
    def _wait_for(
        sock: socket.socket, replies: BinaryIO, expected: str, target: str
    ) -> None:
        """Read replies up to *expected*, answering the server's PINGs."""
        deadline = time.monotonic() + _TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            raw = replies.readline(8192)
            if not raw:
                raise _IRCError("the server closed the connection")
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            words = line.split(" ")
            if words[0].startswith(("@", ":")):
                words = words[1:]
            if words and words[0].startswith(":"):
                words = words[1:]
            name = words[0].upper() if words else ""
            if name == expected:
                return
            if name == "PING":
                sock.sendall(f"PONG {' '.join(words[1:])}\r\n".encode())
            elif name == "ERROR":
                raise _IRCError(line)
            elif len(name) == 3 and name[0] in "45" and name.isdecimal():
                # Others are harmless: 422, for example, says there is no MOTD.
                about_target = target.casefold() in (w.casefold() for w in words[2:])
                if about_target or name in _SIGN_IN_ERRORS:
                    raise _IRCError(line)
        raise _IRCError(f"no {expected} from the server in time")

    def status(self) -> ChannelStatus:
        """Return the current connection status."""
        return self._status

    def list_channels(self) -> list[str]:
        """Return available channel identifiers."""
        return ["irc"]

    def on_message(self, handler: ChannelHandler) -> None:
        """Register a callback for incoming messages."""
        self._handlers.append(handler)

    # -- internal helpers -------------------------------------------------------

    def _publish_sent(self, channel: str, content: str, conversation_id: str) -> None:
        """Publish a CHANNEL_MESSAGE_SENT event on the bus."""
        if self._bus is not None:
            self._bus.publish(
                EventType.CHANNEL_MESSAGE_SENT,
                {
                    "channel": channel,
                    "content": content,
                    "conversation_id": conversation_id,
                },
            )


__all__ = ["IRCChannel"]
