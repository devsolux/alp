"""XMPPChannel — XMPP/Jabber adapter via slixmpp."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from typing import Any

from alp.channels._stubs import (
    BaseChannel,
    ChannelHandler,
    ChannelStatus,
)
from alp.core.events import EventBus, EventType
from alp.core.registry import ChannelRegistry

logger = logging.getLogger(__name__)

_TIMEOUT_SECONDS = 20.0


@ChannelRegistry.register("xmpp")
class XMPPChannel(BaseChannel):
    """XMPP (Jabber) messaging channel adapter.

    Uses the XMPP protocol via ``slixmpp``.

    Parameters
    ----------
    jid:
        XMPP JID (e.g. ``bot@example.com``).  Falls back to ``XMPP_JID``
        env var.
    password:
        XMPP account password.  Falls back to ``XMPP_PASSWORD`` env var.
    server:
        Optional XMPP server hostname override.  Falls back to
        ``XMPP_SERVER`` env var.
    port:
        XMPP server port (default 5222).  Falls back to ``XMPP_PORT`` env var.
    bus:
        Optional event bus for publishing channel events.
    """

    channel_id = "xmpp"

    def __init__(
        self,
        jid: str = "",
        *,
        password: str = "",
        server: str = "",
        port: int = 5222,
        bus: EventBus | None = None,
    ) -> None:
        self._jid = jid or os.environ.get("XMPP_JID", "")
        self._password = password or os.environ.get("XMPP_PASSWORD", "")
        self._server = server or os.environ.get("XMPP_SERVER", "")
        self._port = int(os.environ.get("XMPP_PORT", str(port)))
        self._bus = bus
        self._handlers: list[ChannelHandler] = []
        self._status = ChannelStatus.DISCONNECTED

    # -- connection lifecycle ---------------------------------------------------

    def connect(self) -> None:
        """Validate credentials and mark as connected."""
        if not self._jid or not self._password:
            logger.warning("No XMPP jid or password configured")
            self._status = ChannelStatus.ERROR
            return
        try:
            import slixmpp  # noqa: F401
        except ImportError:
            raise ImportError(
                "slixmpp not installed. Install with: uv sync --extra channel-xmpp"
            )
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
        """Send an XMPP message.

        Parameters
        ----------
        channel:
            Recipient JID (user or MUC room).
        content:
            Text message content.
        """
        if not self._jid or not self._password:
            logger.warning("Cannot send: no XMPP credentials configured")
            return False

        msg_type = (metadata or {}).get("type", "chat")
        errors: list[BaseException] = []

        def run() -> None:
            try:
                asyncio.run(self._deliver(channel, content, msg_type))
            except Exception as exc:
                errors.append(exc)

        # In a thread of its own: the caller may already run an event loop.
        thread = threading.Thread(target=run, name="alp-xmpp-send", daemon=True)
        thread.start()
        thread.join()
        if errors:
            logger.warning("XMPP send failed: %r", errors[0])
            return False
        self._publish_sent(channel, content, conversation_id)
        return True

    async def _deliver(self, to: str, content: str, msg_type: str) -> None:
        """Sign in, send one message and wait until the server has it."""
        import slixmpp

        xmpp = slixmpp.ClientXMPP(self._jid, self._password)
        xmpp.register_plugin("xep_0199")
        signed_in = asyncio.get_running_loop().create_future()
        reason = "no connection to the server"

        def note(error: object) -> None:
            nonlocal reason
            reason = str(error) or reason

        def refused(_event: object) -> None:
            if not signed_in.done():
                signed_in.set_exception(
                    ConnectionError("the server refused the sign-in")
                )

        def started(_event: object) -> None:
            if not signed_in.done():
                signed_in.set_result(None)

        xmpp.add_event_handler("connection_failed", note)
        xmpp.add_event_handler("failed_all_auth", refused)
        xmpp.add_event_handler("session_start", started)
        address = (self._server, self._port) if self._server else ()
        try:
            async with asyncio.timeout(_TIMEOUT_SECONDS):
                # slixmpp would go on trying; the result is then the next attempt.
                if await xmpp.connect(*address) is not None:
                    raise ConnectionError(reason)
                await signed_in
                if xmpp.transport.get_extra_info("ssl_object") is None:
                    raise ConnectionError("the server offers no encryption")
                if msg_type == "groupchat":
                    # A room takes messages from the people in it only.
                    xmpp.register_plugin("xep_0045")
                    await xmpp["xep_0045"].join_muc_wait(
                        slixmpp.JID(to), xmpp.boundjid.user, maxstanzas=0
                    )
                xmpp.send_message(mto=to, mbody=content, mtype=msg_type)
                # The server answers in order, so it has read the message by then.
                await xmpp["xep_0199"].ping(timeout=_TIMEOUT_SECONDS)
        except TimeoutError:
            raise ConnectionError("the server did not answer in time") from None
        finally:
            await xmpp.disconnect()

    def status(self) -> ChannelStatus:
        """Return the current connection status."""
        return self._status

    def list_channels(self) -> list[str]:
        """Return available channel identifiers."""
        return ["xmpp"]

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


__all__ = ["XMPPChannel"]
