"""EmailChannel — SMTP/IMAP email adapter (stdlib only, zero extra deps)."""

from __future__ import annotations

import logging
import os
import smtplib
import threading
from email.mime.text import MIMEText
from email.utils import parseaddr
from typing import Any

from alp.channels._stubs import (
    BaseChannel,
    ChannelHandler,
    ChannelMessage,
    ChannelStatus,
)
from alp.core.events import EventBus, EventType
from alp.core.registry import ChannelRegistry

logger = logging.getLogger(__name__)


@ChannelRegistry.register("email")
class EmailChannel(BaseChannel):
    """Email channel adapter using stdlib ``smtplib`` and ``imaplib``.

    Parameters
    ----------
    smtp_host:
        SMTP server hostname.
    smtp_port:
        SMTP server port (default 587 for STARTTLS).
    imap_host:
        IMAP server hostname for incoming messages.
    imap_port:
        IMAP server port (default 993 for SSL).
    username:
        Email username.  Falls back to ``EMAIL_USERNAME`` env var.
    password:
        Email password.  Falls back to ``EMAIL_PASSWORD`` env var.
    use_tls:
        Whether to use TLS (default ``True``).
    bus:
        Optional event bus for publishing channel events.
    """

    channel_id = "email"

    def __init__(
        self,
        smtp_host: str = "",
        smtp_port: int = 587,
        *,
        imap_host: str = "",
        imap_port: int = 993,
        username: str = "",
        password: str = "",
        use_tls: bool = True,
        bus: EventBus | None = None,
    ) -> None:
        self._smtp_host = smtp_host
        self._smtp_port = smtp_port
        self._imap_host = imap_host
        self._imap_port = imap_port
        self._username = username or os.environ.get("EMAIL_USERNAME", "")
        self._password = password or os.environ.get("EMAIL_PASSWORD", "")
        self._use_tls = use_tls
        self._bus = bus
        self._handlers: list[ChannelHandler] = []
        self._status = ChannelStatus.DISCONNECTED
        self._listener_thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    # -- connection lifecycle ---------------------------------------------------

    def connect(self) -> None:
        """Start IMAP polling for incoming messages (if configured)."""
        if not self._smtp_host or not self._username:
            logger.warning("Email channel not fully configured")
            self._status = ChannelStatus.ERROR
            return

        self._stop_event.clear()
        self._status = ChannelStatus.CONNECTING

        if self._imap_host:
            self._listener_thread = threading.Thread(
                target=self._imap_poll_loop,
                daemon=True,
            )
            self._listener_thread.start()

        self._status = ChannelStatus.CONNECTED
        logger.info("Email channel connected (SMTP: %s)", self._smtp_host)

    def disconnect(self) -> None:
        """Stop the IMAP listener thread."""
        self._stop_event.set()
        if self._listener_thread is not None:
            self._listener_thread.join(timeout=5.0)
            self._listener_thread = None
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
        """Send an email via SMTP.

        ``channel`` is the recipient address. ``conversation_id`` is the
        ``Message-ID`` of the email this answers: it becomes the reply's
        ``In-Reply-To`` and ``References``, so mail clients thread it.
        """
        if not self._smtp_host or not self._username:
            logger.warning("Cannot send: email not configured")
            return False

        try:
            msg = MIMEText(content)
            msg["From"] = self._username
            msg["To"] = channel
            msg["Subject"] = (metadata or {}).get(
                "subject",
                "Message from ALP",
            )
            # Unfold the header value: a line break would start a new header.
            reply_to_id = " ".join(conversation_id.split())
            if reply_to_id:
                msg["In-Reply-To"] = reply_to_id
                msg["References"] = reply_to_id

            if self._use_tls:
                with smtplib.SMTP(self._smtp_host, self._smtp_port) as server:
                    server.starttls()
                    server.login(self._username, self._password)
                    server.send_message(msg)
            else:
                with smtplib.SMTP(self._smtp_host, self._smtp_port) as server:
                    if self._password:
                        server.login(self._username, self._password)
                    server.send_message(msg)

            self._publish_sent(channel, content, conversation_id)
            return True
        except Exception:
            logger.debug("Email send failed", exc_info=True)
            return False

    def status(self) -> ChannelStatus:
        """Return the current connection status."""
        return self._status

    def list_channels(self) -> list[str]:
        """Return available channel identifiers."""
        return ["email"]

    def on_message(self, handler: ChannelHandler) -> None:
        """Register a callback for incoming email messages."""
        self._handlers.append(handler)

    # -- internal helpers -------------------------------------------------------

    def _imap_poll_loop(self) -> None:
        """Poll IMAP INBOX for new messages."""
        import email
        import imaplib

        while not self._stop_event.is_set():
            try:
                if self._use_tls:
                    imap = imaplib.IMAP4_SSL(
                        self._imap_host,
                        self._imap_port,
                    )
                else:
                    imap = imaplib.IMAP4(self._imap_host, self._imap_port)

                imap.login(self._username, self._password)
                imap.select("INBOX")

                _, data = imap.search(None, "UNSEEN")
                for num in data[0].split():
                    _, msg_data = imap.fetch(num, "(RFC822)")
                    if msg_data[0] is None:
                        continue
                    raw = msg_data[0][1]
                    parsed = email.message_from_bytes(raw)
                    body = ""
                    if parsed.is_multipart():
                        for part in parsed.walk():
                            if part.get_content_type() == "text/plain":
                                body = part.get_payload(decode=True).decode(
                                    errors="replace",
                                )
                                break
                    else:
                        body = parsed.get_payload(decode=True).decode(
                            errors="replace",
                        )

                    # The reply goes to the From address and the session is
                    # keyed by it; In-Reply-To is chosen by whoever wrote the
                    # email, so it never decides either.
                    sender = parseaddr(str(parsed.get("From", "")))[1]
                    if not sender:
                        logger.debug("Skipping an email without a From address")
                        continue
                    if sender.casefold() == self._username.casefold():
                        # A reply ALP sent to its own address; answering it
                        # would loop.
                        continue
                    cm = ChannelMessage(
                        channel="email",
                        sender=sender,
                        content=body,
                        message_id=" ".join(str(parsed.get("Message-ID", "")).split()),
                        conversation_id=sender,
                    )
                    for handler in self._handlers:
                        try:
                            handler(cm)
                        except Exception:
                            logger.exception("Email handler error")
                    if self._bus is not None:
                        self._bus.publish(
                            EventType.CHANNEL_MESSAGE_RECEIVED,
                            {
                                "channel": cm.channel,
                                "sender": cm.sender,
                                "content": cm.content,
                                "message_id": cm.message_id,
                            },
                        )

                imap.close()
                imap.logout()
            except Exception:
                logger.debug("IMAP poll error", exc_info=True)

            self._stop_event.wait(30.0)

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


__all__ = ["EmailChannel"]
