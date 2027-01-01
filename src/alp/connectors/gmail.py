"""Gmail connector: mail sync and mailbox actions through Google's Gmail MCP server.

The connector talks to ``gmailmcp.googleapis.com`` (see
:mod:`alp.connectors.google_mcp`) with the shared Google OAuth token:

- ``search_threads`` lists the threads that match the sync query, 50 a page.
- ``get_thread`` (``PLAIN_TEXT``) returns each thread's messages with their
  plain-text bodies. Each message becomes one ``email`` document,
  ``gmail:<message id>``.
- ``get_message`` (``FULL_CONTENT``) is called only for a message without a
  plain-text body; its HTML body is reduced to text.
- ``trash_message`` and ``unlabel_message`` (``INBOX``) back
  :meth:`GmailConnector.delete_message` and
  :meth:`GmailConnector.archive_message`, which the proactive agent calls
  after the user approves.

Agents get the server's own tools (``gmail_<tool>``, see
:func:`~alp.connectors.google_mcp.google_agent_tools`); the ``/mcp/v1self``
endpoint has no tool that sends, replies to or forwards mail.

All MCP calls go through :func:`_gmail_mcp`, which tests replace.
"""

from __future__ import annotations

import email.utils
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.google_auth import (
    exchange_google_code,
    google_auth_url,
    google_connected,
)
from alp.connectors.google_mcp import GoogleMcpSession, google_agent_tools
from alp.connectors.html_text import html_to_text
from alp.connectors.oauth import delete_tokens
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "gmail.json")
# search_threads allows at most 50 threads a page.
_THREADS_PER_PAGE = 50

# Order matters: a message tagged both SENT and INBOX (rare) reads as SENT,
# the more specific origin. INBOX is last so it acts as the default.
_PRIMARY_LABELS = ("SENT", "DRAFT", "SPAM", "TRASH", "INBOX")
# Messages with these labels are not indexed, as a mailbox search skips them.
_SKIPPED_LABELS = frozenset({"SPAM", "TRASH"})


def _gmail_mcp(credentials_path: str) -> GoogleMcpSession:
    """Open a session with Google's Gmail MCP server."""
    return GoogleMcpSession(
        "gmail", credentials_path=credentials_path, display_name="Gmail"
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _search_query(since: datetime | None, unread_only: bool) -> str:
    """Build the Gmail search query for a sync.

    ``after:`` takes a calendar day and matches from midnight, in a time zone
    Gmail picks. Asking from the day before *since* covers any offset; the
    sync drops messages that arrived before *since* after fetching them.
    """
    parts: list[str] = []
    if since is not None:
        day = (to_utc(since) - timedelta(days=1)).date()
        parts.append(f"after:{day:%Y/%m/%d}")
    if unread_only:
        parts.append("is:unread")
    return " ".join(parts)


def _strings(value: Any) -> list[str]:
    """The non-empty strings of a JSON list (anything else reads as empty)."""
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _addresses(values: list[str]) -> list[str]:
    """Lowercase email addresses from address strings (``a@b`` or ``Name <a@b>``)."""
    return [addr.lower() for _, addr in email.utils.getaddresses(values) if addr]


def _display_names(message: Mapping[str, Any]) -> dict[str, str]:
    """Map each lowercase address to the display name its header gave it."""
    names: dict[str, str] = {}
    entries = message.get("addressDisplayNames")
    if not isinstance(entries, list):
        return names
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        address = entry.get("emailAddress")
        name = entry.get("displayName")
        if isinstance(address, str) and isinstance(name, str) and name.strip():
            names.setdefault(address.strip().lower(), name.strip())
    return names


def _formatted(values: list[str], names: Mapping[str, str]) -> list[str]:
    """Address strings as ``Name <address>`` where a display name is known."""
    formatted: list[str] = []
    for name, addr in email.utils.getaddresses(values):
        if not addr:
            continue
        display = name or names.get(addr.lower(), "")
        # Not formataddr: it would MIME-encode a non-ASCII name.
        formatted.append(f"{display} <{addr}>" if display else addr)
    return formatted


def _arrival(message: Mapping[str, Any]) -> datetime | None:
    """When Gmail received the message (``internalDate``), in UTC."""
    internal = message.get("internalDate")
    if isinstance(internal, (str, int)) and str(internal).isdigit():
        return datetime.fromtimestamp(int(internal) / 1000, tz=UTC)
    return None


def _timestamp(message: Mapping[str, Any]) -> datetime:
    """When the message was sent, as an aware UTC datetime."""
    date = message.get("date")
    if isinstance(date, str) and date:
        try:
            parsed = datetime.fromisoformat(date)
        except ValueError:
            parsed = None
        if parsed is not None:
            return (
                parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
            )
    return _arrival(message) or datetime.now(UTC)


def _select_channel(label_ids: list[str]) -> str | None:
    """Pick the most specific Gmail system folder this message lives in."""
    label_set = set(label_ids)
    for label in _PRIMARY_LABELS:
        if label in label_set:
            return label
    return None


def _native_id(value: str, prefix: str) -> str:
    """Accept a native id or a ``<prefix>:<id>`` document id; return the id."""
    value = value.strip()
    if value.startswith(f"{prefix}:"):
        value = value[len(prefix) + 1 :]
    if not value:
        raise ValueError("A Gmail message id is required.")
    return value


# ---------------------------------------------------------------------------
# GmailConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("gmail")
class GmailConnector(BaseConnector):
    """Sync Gmail messages through Google's Gmail MCP server.

    Parameters
    ----------
    credentials_path:
        The Google OAuth token file. Defaults to
        ``<config dir>/connectors/gmail.json``.
    """

    connector_id = "gmail"
    display_name = "Gmail"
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
        """The Gmail MCP server's tools (``gmail_<tool>``) while connected."""
        if not self.is_connected():
            return []
        return google_agent_tools(
            "gmail",
            credentials_path=self._credentials_path,
            connector_id=self.connector_id,
            connector_name=self.display_name,
            session_factory=lambda path: _gmail_mcp(path),
        )

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
        unread_only: bool = False,
    ) -> Iterator[Document]:
        """Yield one ``email`` document per message.

        Parameters
        ----------
        since:
            Only messages that arrived at or after this time. Naive values are
            local time. A message can arrive long after its own date (held by a
            mail server, imported), so that date does not count.
        cursor:
            A ``search_threads`` page token from an interrupted sync with the
            same *since*.
        unread_only:
            Only unread messages (the morning digest's "unacted" mode).
        """
        since_utc = to_utc(since) if since is not None else None
        query = _search_query(since, unread_only)
        page_token = cursor
        synced = 0

        with _gmail_mcp(self._credentials_path) as gmail:
            while True:
                arguments: dict[str, Any] = {
                    "pageSize": _THREADS_PER_PAGE,
                    "view": "THREAD_VIEW_IDS_ONLY",
                }
                if query:
                    arguments["query"] = query
                if page_token:
                    arguments["pageToken"] = page_token
                page = gmail.call("search_threads", arguments)

                threads = page.get("threads")
                for thread in threads if isinstance(threads, list) else []:
                    thread_id = thread.get("id") if isinstance(thread, dict) else None
                    if not isinstance(thread_id, str) or not thread_id:
                        continue
                    detail = gmail.call(
                        "get_thread",
                        {"threadId": thread_id, "messageFormat": "PLAIN_TEXT"},
                    )
                    messages = detail.get("messages")
                    for message in messages if isinstance(messages, list) else []:
                        if not isinstance(message, dict):
                            continue
                        labels = _strings(message.get("labelIds"))
                        if _SKIPPED_LABELS.intersection(labels):
                            continue
                        if unread_only and "UNREAD" not in labels:
                            continue
                        timestamp = _timestamp(message)
                        arrived = _arrival(message) or timestamp
                        if since_utc is not None and arrived < since_utc:
                            continue
                        doc = self._document(gmail, message, thread_id, timestamp)
                        if doc is None:
                            continue
                        synced += 1
                        yield doc

                next_page = page.get("nextPageToken")
                if not isinstance(next_page, str) or not next_page:
                    self._last_cursor = None
                    break
                page_token = next_page
                self._last_cursor = next_page

        self._items_synced = synced
        self._last_sync = datetime.now(UTC)

    def _document(
        self,
        gmail: GoogleMcpSession,
        message: Mapping[str, Any],
        thread_id: str,
        timestamp: datetime,
    ) -> Document | None:
        msg_id = message.get("id")
        if not isinstance(msg_id, str) or not msg_id:
            return None

        names = _display_names(message)
        sender = _strings([message.get("sender")])
        to = _strings(message.get("toRecipients"))
        cc = _strings(message.get("ccRecipients"))
        from_display = _formatted(sender, names)
        participants_raw = from_display + _formatted(to, names) + _formatted(cc, names)
        participants = _addresses(sender + to + cc)

        subject = message.get("subject")
        snippet = message.get("snippet")
        labels = _strings(message.get("labelIds"))
        view_url = message.get("viewUrl")
        native_thread = message.get("threadId")

        return Document(
            doc_id=f"gmail:{msg_id}",
            source="gmail",
            source_id=msg_id,
            doc_type="email",
            content=self._body(gmail, message, msg_id),
            title=subject if isinstance(subject, str) else "",
            author=from_display[0] if from_display else "",
            participants=participants,
            participants_raw=participants_raw,
            timestamp=timestamp,
            thread_id=native_thread if isinstance(native_thread, str) else thread_id,
            channel=_select_channel(labels),
            url=(
                view_url
                if isinstance(view_url, str) and view_url.startswith("https://")
                else f"https://mail.google.com/mail/u/0/#all/{msg_id}"
            ),
            metadata={
                "message_id": msg_id,
                "labels": labels,
                "snippet": snippet if isinstance(snippet, str) else "",
                "history_id": str(message.get("historyId") or ""),
                "size_estimate": message.get("sizeEstimate")
                if isinstance(message.get("sizeEstimate"), int)
                else 0,
            },
        )

    @staticmethod
    def _body(gmail: GoogleMcpSession, message: Mapping[str, Any], msg_id: str) -> str:
        """The message text. A message without a plain-text body is fetched
        again with its HTML body, which is reduced to text."""
        body = message.get("plaintextBody")
        if isinstance(body, str) and body.strip():
            return body.strip()
        full = gmail.call(
            "get_message", {"messageId": msg_id, "messageFormat": "FULL_CONTENT"}
        )
        html = full.get("htmlBody")
        if isinstance(html, str) and html.strip():
            return html_to_text(html)
        plain = full.get("plaintextBody")
        return plain.strip() if isinstance(plain, str) else ""

    # ------------------------------------------------------------------
    # Mailbox actions (the proactive agent, after the user approves)
    # ------------------------------------------------------------------

    def delete_message(self, msg_id: str) -> None:
        """Move a message to Trash, where Gmail keeps it for 30 days.

        *msg_id* is the Gmail message id or the document id ``gmail:<id>``.
        """
        message_id = _native_id(msg_id, "gmail")
        with _gmail_mcp(self._credentials_path) as gmail:
            gmail.call("trash_message", {"messageId": message_id}, read_only=False)

    def archive_message(self, msg_id: str) -> None:
        """Archive a message: remove the ``INBOX`` label."""
        message_id = _native_id(msg_id, "gmail")
        with _gmail_mcp(self._credentials_path) as gmail:
            gmail.call(
                "unlabel_message",
                {"messageId": message_id, "labelIds": ["INBOX"]},
                read_only=False,
            )

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            last_sync=self._last_sync,
            cursor=self._last_cursor,
        )
