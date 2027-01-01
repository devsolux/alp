"""GmailChannel: send and receive mail through the Gmail REST API with OAuth2.

The channel uses ``googleapiclient`` against ``gmail.googleapis.com``, not
Google's Gmail MCP server that the Gmail connector reads through
(:mod:`alp.connectors.google_mcp`). The MCP server offers ``send_message``
and ``reply`` only on ``/mcp/v1``, where Google asks the user to approve each
message through MCP form elicitation. ALP's MCP client offers no elicitation,
and ``/mcp/v1self`` has no tool that sends mail, so an unattended channel
cannot send through MCP.
"""

from __future__ import annotations

import base64
import logging
import os
import threading
from collections.abc import Iterator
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

# The most messages.list returns at once. Unread mail from senders ALP does
# not answer stays unread, so it must not crowd out the rest.
_MAX_UNREAD = 500


def _save_token(path: str, token: str) -> None:
    """Write the OAuth token readable by its owner only.

    Not ``secure_write_text``: that also restricts the directory, which the
    user chose here and may share with other files.
    """
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as token_file:
        # The mode above applies to a new file only.
        os.chmod(path, 0o600)
        token_file.write(token)


def _leaf_parts(part: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The parts that hold content. Mail with attachments nests its text."""
    children = part.get("parts")
    if not children:
        yield part
        return
    for child in children:
        yield from _leaf_parts(child)


def _body_text(payload: dict[str, Any]) -> str:
    """The plain text of a message, or its HTML as text when it has only that."""
    from alp.connectors.html_text import html_to_text

    for mime_type in ("text/plain", "text/html"):
        for part in _leaf_parts(payload):
            data = part.get("body", {}).get("data")
            # Only an attachment has a file name.
            if (
                part.get("mimeType", "text/plain") != mime_type
                or part.get("filename")
                or not data
            ):
                continue
            text = base64.urlsafe_b64decode(data).decode("utf-8", errors="replace")
            if text.strip():
                return html_to_text(text) if mime_type == "text/html" else text
    return ""


@ChannelRegistry.register("gmail")
class GmailChannel(BaseChannel):
    """Native Gmail channel adapter using the Gmail API with OAuth2.

    Parameters
    ----------
    credentials_path:
        Path to the OAuth2 ``credentials.json`` file.
        Falls back to ``GMAIL_CREDENTIALS_PATH`` env var.
    token_path:
        Path to the stored OAuth2 token file.
        Falls back to ``GMAIL_TOKEN_PATH`` env var.
    user_id:
        Gmail user ID (default ``"me"`` for the authenticated user).
    poll_interval:
        Seconds between inbox polls (default 30).
    bus:
        Optional event bus for publishing channel events.
    """

    channel_id = "gmail"

    def __init__(
        self,
        credentials_path: str = "",
        *,
        token_path: str = "",
        user_id: str = "me",
        poll_interval: int = 30,
        bus: EventBus | None = None,
    ) -> None:
        self._credentials_path = credentials_path or os.environ.get(
            "GMAIL_CREDENTIALS_PATH",
            "",
        )
        self._token_path = token_path or os.environ.get(
            "GMAIL_TOKEN_PATH",
            "",
        )
        self._user_id = user_id
        self._poll_interval = poll_interval
        self._bus = bus
        self._handlers: list[ChannelHandler] = []
        self._status = ChannelStatus.DISCONNECTED
        self._service: Any = None
        self._listener_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        # Per thread, the address of its last successful send.
        self._sent = threading.local()

    # -- connection lifecycle ---------------------------------------------------

    def connect(self) -> None:
        """Load OAuth2 credentials and build the Gmail API service."""
        if not self._credentials_path and not self._token_path:
            logger.warning("No Gmail credentials configured")
            self._status = ChannelStatus.ERROR
            return

        self._stop_event.clear()
        self._status = ChannelStatus.CONNECTING

        try:
            from google.oauth2.credentials import Credentials
            from google_auth_oauthlib.flow import InstalledAppFlow
            from googleapiclient.discovery import build

            SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]

            creds: Any = None
            if self._token_path and os.path.exists(self._token_path):
                creds = Credentials.from_authorized_user_file(
                    self._token_path,
                    SCOPES,
                )

            if not creds or not creds.valid:
                if creds and creds.expired and creds.refresh_token:
                    from google.auth.transport.requests import Request

                    creds.refresh(Request())
                elif self._credentials_path and os.path.exists(
                    self._credentials_path,
                ):
                    flow = InstalledAppFlow.from_client_secrets_file(
                        self._credentials_path,
                        SCOPES,
                    )
                    creds = flow.run_local_server(port=0)
                else:
                    logger.warning("Gmail credentials not found or invalid")
                    self._status = ChannelStatus.ERROR
                    return

                # Save token for future use
                if self._token_path and creds:
                    _save_token(self._token_path, creds.to_json())

            self._service = build("gmail", "v1", credentials=creds)
            self._status = ChannelStatus.CONNECTED
            logger.info("Gmail channel connected")

            # Start polling thread
            self._listener_thread = threading.Thread(
                target=self._poll_loop,
                daemon=True,
            )
            self._listener_thread.start()
        except ImportError:
            logger.warning(
                "Google API libraries not installed; "
                "install with: uv sync --extra channel-gmail",
            )
            self._status = ChannelStatus.ERROR
        except Exception:
            logger.debug("Gmail connect failed", exc_info=True)
            self._status = ChannelStatus.ERROR

    def disconnect(self) -> None:
        """Stop the polling thread and clear the service."""
        self._stop_event.set()
        if self._listener_thread is not None:
            self._listener_thread.join(timeout=5.0)
            self._listener_thread = None
        self._service = None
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
        """Send an email via the Gmail API.

        ``channel`` is the recipient email address.
        """
        if self._service is None:
            logger.warning("Cannot send: Gmail service not connected")
            return False

        try:
            msg = MIMEText(content)
            msg["To"] = channel
            msg["From"] = self._user_id
            msg["Subject"] = (metadata or {}).get(
                "subject",
                "Message from ALP",
            )

            raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
            body: dict[str, Any] = {"raw": raw}
            if conversation_id:
                body["threadId"] = conversation_id

            self._service.users().messages().send(
                userId=self._user_id,
                body=body,
            ).execute()

            self._sent.to = channel
            self._publish_sent(channel, content, conversation_id)
            return True
        except Exception:
            logger.debug("Gmail send failed", exc_info=True)
            return False

    def status(self) -> ChannelStatus:
        """Return the current connection status."""
        if self._status == ChannelStatus.CONNECTED and self._service is None:
            return ChannelStatus.ERROR
        return self._status

    def list_channels(self) -> list[str]:
        """Return available channel identifiers."""
        return ["inbox"]

    def on_message(self, handler: ChannelHandler) -> None:
        """Register a callback for incoming Gmail messages."""
        self._handlers.append(handler)

    # -- internal helpers -------------------------------------------------------

    def _poll_loop(self) -> None:
        """Poll Gmail inbox for unread messages."""
        # The unread messages looked at so far: ID -> answered or not.
        seen: dict[str, bool] = {}
        while not self._stop_event.is_set():
            try:
                if self._service is None:
                    break

                results = (
                    self._service.users()
                    .messages()
                    .list(userId=self._user_id, q="is:unread", maxResults=_MAX_UNREAD)
                    .execute()
                )
                unread = [ref["id"] for ref in results.get("messages", [])]
                for msg_id in seen.keys() - set(unread):
                    del seen[msg_id]

                for msg_id in unread:
                    if self._stop_event.is_set():
                        break
                    if msg_id in seen:
                        if seen[msg_id]:
                            self._mark_read(msg_id)
                        continue
                    msg = (
                        self._service.users()
                        .messages()
                        .get(userId=self._user_id, id=msg_id, format="full")
                        .execute()
                    )

                    headers = {
                        h["name"]: h["value"]
                        for h in msg.get("payload", {}).get("headers", [])
                    }

                    body = _body_text(msg.get("payload", {}))

                    # Per the send contract the reply goes to the sender's
                    # address (conversation_id) and is threaded through the
                    # Gmail threadId (message_id), which send() passes on.
                    seen[msg_id] = False
                    sender = parseaddr(headers.get("From", ""))[1]
                    if "SENT" in msg.get("labelIds", []):
                        # This account wrote it, e.g. a reply ALP sent to the
                        # same address; answering it would loop.
                        pass
                    elif sender and not body.strip():
                        logger.info("An email from %s has no text to answer", sender)
                    elif sender:
                        seen[msg_id] = self._dispatch(
                            ChannelMessage(
                                channel="gmail",
                                sender=sender,
                                content=body,
                                message_id=msg.get("threadId", ""),
                                conversation_id=sender,
                                metadata={"gmail_message_id": msg_id},
                            )
                        )
                    else:
                        logger.debug("Skipping a Gmail message without a sender")

                    # The mailbox is the owner's own: only a message that got
                    # an answer is marked as read.
                    if seen[msg_id]:
                        self._mark_read(msg_id)

            except Exception:
                logger.debug("Gmail poll error", exc_info=True)

            self._stop_event.wait(self._poll_interval)

    def _mark_read(self, msg_id: str) -> None:
        self._service.users().messages().modify(
            userId=self._user_id,
            id=msg_id,
            body={"removeLabelIds": ["UNREAD"]},
        ).execute()

    def _dispatch(self, cm: ChannelMessage) -> bool:
        """Hand *cm* to every handler; whether one of them answered it."""
        self._sent.to = None
        for handler in self._handlers:
            try:
                handler(cm)
            except Exception:
                logger.exception("Gmail handler error")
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


__all__ = ["GmailChannel"]
