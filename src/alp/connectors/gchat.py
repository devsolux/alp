"""Google Chat connector: message sync through Google's Chat MCP server.

The connector talks to ``chatmcp.googleapis.com`` (see
:mod:`alp.connectors.google_mcp`) with the shared Google OAuth token:

- ``search_conversations`` names the spaces, group chats and direct messages
  (best effort: a failure only leaves the names out).
- ``search_messages`` lists the messages created after *since* in every
  conversation, 100 a page. A first sync starts at ``_FIRST_SYNC_START``,
  which covers all of Chat's history and keeps the query the same between
  runs, so an interrupted first sync can resume from its page token.

Each message with text becomes one ``message`` document,
``gchat:spaces/<space>/messages/<message>``. Messages without text (only an
attachment, for example) are skipped. Agents get the server's own tools
(``gchat_<tool>``, see :func:`~alp.connectors.google_mcp.google_agent_tools`);
the ``/mcp/v1self`` endpoint has no tool that sends a message.

All MCP calls go through :func:`_chat_mcp`, which tests replace.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.google_auth import (
    exchange_google_code,
    google_auth_url,
    google_connected,
)
from alp.connectors.google_mcp import (
    GoogleMcpSession,
    GoogleMcpToolError,
    google_agent_tools,
)
from alp.connectors.oauth import delete_tokens
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

logger = logging.getLogger(__name__)

_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "gchat.json")
# search_messages allows at most 100 messages a page.
_MESSAGES_PER_PAGE = 100
# search_conversations allows at most 1000 conversations a page; it pages
# only when searching by participants, so more pages are a safety bound.
_CONVERSATIONS_PER_PAGE = 1000
_MAX_CONVERSATION_PAGES = 10
# The start of a first sync: before Google Chat existed, so it covers every
# message, and fixed, so the query (and its page tokens) stays the same
# between runs.
_FIRST_SYNC_START = "2000-01-01T00:00:00Z"
_DIRECT_MESSAGE = "DIRECT_MESSAGE"


def _chat_mcp(credentials_path: str) -> GoogleMcpSession:
    """Open a session with Google's Chat MCP server."""
    return GoogleMcpSession(
        "chat", credentials_path=credentials_path, display_name="Google Chat"
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _rfc3339(value: datetime) -> str:
    return to_utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")


def _created(message: Mapping[str, Any]) -> datetime | None:
    raw = _text(message.get("createTime"))
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _conversation_id(message_id: str) -> str:
    """``spaces/AAA`` from ``spaces/AAA/messages/BBB``."""
    parts = message_id.split("/")
    return "/".join(parts[:2]) if len(parts) >= 2 and parts[0] == "spaces" else ""


def _conversations(chat: GoogleMcpSession) -> dict[str, tuple[str, str]]:
    """Map each conversation ID to its display name and type, best effort."""
    names: dict[str, tuple[str, str]] = {}
    page_token: str | None = None
    try:
        for _ in range(_MAX_CONVERSATION_PAGES):
            arguments: dict[str, Any] = {"pageSize": _CONVERSATIONS_PER_PAGE}
            if page_token:
                arguments["pageToken"] = page_token
            page = chat.call("search_conversations", arguments)
            conversations = page.get("conversations")
            for item in conversations if isinstance(conversations, list) else []:
                if not isinstance(item, dict):
                    continue
                conversation_id = _text(item.get("conversationId"))
                if conversation_id:
                    names[conversation_id] = (
                        _text(item.get("displayName")),
                        _text(item.get("conversationType")),
                    )
            next_page = page.get("nextPageToken")
            if not isinstance(next_page, str) or not next_page:
                break
            page_token = next_page
    except GoogleMcpToolError as exc:
        # Names are a nicety: without them the conversation ID is shown.
        logger.warning("Google Chat: could not name the conversations: %s", exc)
    return names


def _message_document(
    message: Mapping[str, Any], conversations: Mapping[str, tuple[str, str]]
) -> Document | None:
    message_id = _text(message.get("messageId"))
    body = _text(message.get("plaintextBody"))
    if not message_id or not body:
        return None
    conversation_id = _conversation_id(message_id)
    name, kind = conversations.get(conversation_id, ("", ""))
    channel = name or (
        "Direct message" if kind == _DIRECT_MESSAGE else conversation_id or None
    )

    sender = message.get("sender") if isinstance(message.get("sender"), dict) else {}
    email = _text(sender.get("email")).lower()
    sender_name = _text(sender.get("displayName"))
    if sender_name and email:
        author = f"{sender_name} <{email}>"
    else:
        author = sender_name or email

    attachments = message.get("attachments")
    filenames = [
        _text(item.get("filename"))
        for item in (attachments if isinstance(attachments, list) else [])
        if isinstance(item, dict) and _text(item.get("filename"))
    ]
    return Document(
        doc_id=f"gchat:{message_id}",
        source="gchat",
        source_id=message_id,
        doc_type="message",
        content=body,
        title=channel or "Google Chat",
        author=author,
        participants=[email] if email else [],
        participants_raw=[author] if author else [],
        timestamp=_created(message) or datetime.now(UTC),
        thread_id=_text(message.get("threadId")) or None,
        channel=channel,
        # Google documents no stable link to a single Chat message.
        url=None,
        metadata={
            "message_id": message_id,
            "conversation_id": conversation_id,
            "conversation_type": kind,
            "sender_id": _text(sender.get("userId")),
            "sender_type": _text(sender.get("userType")),
            "threaded_reply": message.get("threadedReply") is True,
            "attachments": filenames,
        },
    )


# ---------------------------------------------------------------------------
# GChatConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("gchat")
class GChatConnector(BaseConnector):
    """Sync Google Chat messages through Google's Chat MCP server.

    Parameters
    ----------
    credentials_path:
        The Google OAuth token file. Defaults to
        ``<config dir>/connectors/gchat.json``.
    """

    connector_id = "gchat"
    display_name = "Google Chat"
    auth_type = "oauth"

    def __init__(self, credentials_path: str = "") -> None:
        self._credentials_path = credentials_path or _DEFAULT_CREDENTIALS_PATH
        self._items_synced: int = 0
        self._last_sync: datetime | None = None
        self._last_cursor: str | None = None

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """Whether an access token is stored (a client ID alone is not a sign-in)."""
        return google_connected(self._credentials_path)

    def disconnect(self) -> None:
        """Delete the stored credentials file."""
        delete_tokens(self._credentials_path)

    def auth_url(self) -> str:
        """Return the Google consent URL for every Google connector's scopes."""
        return google_auth_url(self._credentials_path)

    def handle_callback(self, code: str) -> None:
        """Exchange a Google authorization code for tokens and save them.

        The code must come from a consent page that redirected to the CLI
        callback (``http://127.0.0.1:8789/callback``); see
        :func:`~alp.connectors.google_auth.exchange_google_code`.
        """
        exchange_google_code(self.connector_id, code, self._credentials_path)

    def agent_tools(self) -> list[BaseTool]:
        """The Chat MCP server's tools (``gchat_<tool>``) while connected."""
        if not self.is_connected():
            return []
        return google_agent_tools(
            "chat",
            credentials_path=self._credentials_path,
            connector_id=self.connector_id,
            connector_name=self.display_name,
            session_factory=lambda path: _chat_mcp(path),
        )

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Yield one ``message`` document per Chat message with text.

        Parameters
        ----------
        since:
            Only messages created after this time. Naive values are local
            time.
        cursor:
            A ``search_messages`` page token from an interrupted sync with the
            same *since*.
        """
        since_utc = to_utc(since) if since is not None else None
        start_time = _rfc3339(since_utc) if since_utc else _FIRST_SYNC_START
        page_token = cursor
        seen_tokens: set[str] = set()
        synced = 0

        with _chat_mcp(self._credentials_path) as chat:
            conversations = _conversations(chat)
            while True:
                arguments: dict[str, Any] = {
                    "searchParameters": {"startTime": start_time},
                    "pageSize": _MESSAGES_PER_PAGE,
                }
                if page_token:
                    arguments["pageToken"] = page_token
                page = chat.call("search_messages", arguments)

                messages = page.get("messages")
                for message in messages if isinstance(messages, list) else []:
                    if not isinstance(message, dict):
                        continue
                    doc = _message_document(message, conversations)
                    if doc is None:
                        continue
                    if since_utc is not None and doc.timestamp < since_utc:
                        continue
                    synced += 1
                    yield doc

                next_page = page.get("nextPageToken")
                if not isinstance(next_page, str) or not next_page:
                    self._last_cursor = None
                    break
                if next_page in seen_tokens:
                    raise RuntimeError(
                        "Google Chat returned the same page twice; the sync "
                        "stopped to avoid a loop."
                    )
                seen_tokens.add(next_page)
                page_token = next_page
                self._last_cursor = next_page

        self._items_synced = synced
        self._last_sync = datetime.now(UTC)

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            last_sync=self._last_sync,
            cursor=self._last_cursor,
        )
