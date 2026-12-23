"""EmailChannel — SMTP/IMAP email adapter (stdlib only, zero extra deps)."""

from __future__ import annotations

import email
import imaplib
import logging
import os
import smtplib
import ssl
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

# An unresponsive mail server must fail, not hold a send or the poll thread.
_TIMEOUT_SECONDS = 30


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
        Whether to use TLS (default ``True``). The server's certificate must
        be valid for its host name and issued by a trusted authority.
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
        # Per thread, the address of its last successful send.
        self._sent = threading.local()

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

            with smtplib.SMTP(
                self._smtp_host, self._smtp_port, timeout=_TIMEOUT_SECONDS
            ) as server:
                if self._use_tls:
                    server.starttls(context=ssl.create_default_context())
                if self._use_tls or self._password:
                    server.login(self._username, self._password)
                server.send_message(msg)

            self._sent.to = channel
            self._publish_sent(channel, content, conversation_id)
            return True
        except Exception as exc:
            logger.warning(
                "Email send through %s failed: %s",
                self._smtp_host,
                type(exc).__name__,
            )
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

    def _open_imap(self) -> imaplib.IMAP4:
        if self._use_tls:
            return imaplib.IMAP4_SSL(
                self._imap_host,
                self._imap_port,
                ssl_context=ssl.create_default_context(),
                timeout=_TIMEOUT_SECONDS,
            )
        return imaplib.IMAP4(self._imap_host, self._imap_port, timeout=_TIMEOUT_SECONDS)

    def _imap_poll_loop(self) -> None:
        """Poll IMAP INBOX for new messages."""
        # The unread messages looked at so far: UID -> answered or not.
        seen: dict[bytes, bool] = {}
        failing = False
        while not self._stop_event.is_set():
            try:
                with self._open_imap() as imap:
                    imap.login(self._username, self._password)
                    imap.select("INBOX")
                    self._answer_unread(imap, seen)
                failing = False
            except Exception as exc:
                # Once per outage: a wrong password fails on every poll.
                if not failing:
                    logger.warning(
                        "Email channel can't read %s: %s", self._imap_host, exc
                    )
                failing = True
                logger.debug("IMAP poll error", exc_info=True)

            self._stop_event.wait(30.0)

    def _answer_unread(self, imap: imaplib.IMAP4, seen: dict[bytes, bool]) -> None:
        """Hand each new unread email to the handlers, once.

        The mailbox is the owner's own, so only an email that got an answer is
        marked as read. *seen* keeps the others from being handled again on
        every poll.
        """
        _, data = imap.uid("SEARCH", "UNSEEN")
        unread = (data[0] or b"").split()
        for uid in seen.keys() - set(unread):
            del seen[uid]
        for uid in unread:
            if self._stop_event.is_set():
                break
            if uid not in seen:
                # BODY.PEEK: a plain fetch marks the email as read.
                _, msg_data = imap.uid("FETCH", uid, "(BODY.PEEK[])")
                if not msg_data or not isinstance(msg_data[0], tuple):
                    continue
                seen[uid] = False
                cm = self._to_message(msg_data[0][1])
                if cm is not None:
                    seen[uid] = self._dispatch(cm)
            if seen[uid]:
                imap.uid("STORE", uid, "+FLAGS", r"(\Seen)")

    def _to_message(self, raw: bytes) -> ChannelMessage | None:
        """The email as a channel message, or None when it is not answered."""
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

        # The reply goes to the From address and the session is keyed by it;
        # In-Reply-To is chosen by whoever wrote the email, so it never
        # decides either.
        sender = parseaddr(str(parsed.get("From", "")))[1]
        if not sender:
            logger.debug("Skipping an email without a From address")
            return None
        if sender.casefold() == self._username.casefold():
            # A reply ALP sent to its own address; answering it would loop.
            return None
        return ChannelMessage(
            channel="email",
            sender=sender,
            content=body,
            message_id=" ".join(str(parsed.get("Message-ID", "")).split()),
            conversation_id=sender,
        )

    def _dispatch(self, cm: ChannelMessage) -> bool:
        """Hand *cm* to every handler; whether one of them answered it."""
        self._sent.to = None
        for handler in self._handlers:
            try:
                handler(cm)
            except Exception:
                logger.exception("Email handler error")
        answered = self._sent.to == cm.conversation_id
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
        return answered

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
