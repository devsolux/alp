"""Outlook / Microsoft 365 connector: the inbox through Microsoft Graph.

Signs in with the Microsoft identity platform's authorization code flow with
PKCE (``OAUTH_PROVIDERS["microsoft"]``: the delegated Microsoft Graph permission
``Mail.Read`` plus ``offline_access``) and reads the inbox with a delta query,
``GET /me/mailFolders/inbox/messages/delta``. The sign-in runs in
``/v1/connectors/outlook/oauth/start`` and its callback, or in
``alp connect outlook``: each keeps the PKCE verifier until it redeems the code.

A sync follows ``@odata.nextLink`` pages until Graph returns an
``@odata.deltaLink``. That link is the change cursor: SyncEngine stores it, and
the next sync asks Graph only for messages created or changed since. A 401
refreshes the access token once with the stored refresh token and retries.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.html_text import html_to_text
from alp.connectors.oauth import (
    MICROSOFT_MAIL_SCOPES,
    MICROSOFT_TOKEN_ENDPOINT,
    OAUTH_PROVIDERS,
    call_with_token_refresh,
    delete_tokens,
    pkce_sign_in_hint,
    stored_token,
)
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry
from alp.tools._stubs import ToolSpec

logger = logging.getLogger(__name__)

_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "outlook.json")

_GRAPH_HOST = "graph.microsoft.com"
_GRAPH_API_BASE = f"https://{_GRAPH_HOST}/v1.0"
_INBOX_DELTA_URL = f"{_GRAPH_API_BASE}/me/mailFolders/inbox/messages/delta"
# Query options must be set on the first delta request; Graph carries them in
# the nextLink and deltaLink it returns.
_MESSAGE_FIELDS = (
    "id,internetMessageId,conversationId,subject,from,toRecipients,"
    "ccRecipients,receivedDateTime,body,webLink"
)
# Messages per delta page (``Prefer: odata.maxpagesize``).
_PAGE_SIZE = 50


def _graph_get(
    token: str, url: str, params: dict[str, str] | None = None
) -> dict[str, Any]:
    """GET a Microsoft Graph URL and return its JSON object."""
    resp = httpx.get(
        url,
        params=params,
        headers=[
            ("Authorization", f"Bearer {token}"),
            # Bodies as plain text; without it Graph returns HTML.
            ("Prefer", 'outlook.body-content-type="text"'),
            ("Prefer", f"odata.maxpagesize={_PAGE_SIZE}"),
        ],
        timeout=30.0,
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict):
        raise RuntimeError("Microsoft Graph returned a response that is not an object")
    return data


def _graph_refresh_token(
    client_id: str, client_secret: str, refresh_token: str
) -> dict[str, Any]:
    """Run the identity platform's ``refresh_token`` grant.

    The response carries a new refresh token that replaces the stored one.
    """
    resp = httpx.post(
        MICROSOFT_TOKEN_ENDPOINT,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
            "scope": " ".join(MICROSOFT_MAIL_SCOPES),
        },
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


def _is_graph_link(url: str) -> bool:
    """Whether *url* is a Microsoft Graph v1.0 address the token may go to.

    A stored cursor and the links in a response are followed with the access
    token, so anything else is refused.
    """
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and parts.hostname == _GRAPH_HOST
        and port in (None, 443)
        and not parts.username
        and not parts.password
        and parts.path.startswith("/v1.0/")
    )


def _sync_state_expired(exc: httpx.HTTPStatusError) -> bool:
    """Whether Graph refused a delta link because its sync state is gone.

    Graph answers ``410 Gone`` when the client must start a full sync again,
    and a 4xx error with the code ``syncStateNotFound`` when a token expired.
    """
    status = exc.response.status_code
    if status == 410:
        return True
    if not 400 <= status < 500 or status in (401, 403, 429):
        return False
    try:
        body = exc.response.json()
    except ValueError:
        return False
    error = body.get("error") if isinstance(body, dict) else None
    return isinstance(error, dict) and error.get("code") == "syncStateNotFound"


def _recipient(value: Any) -> tuple[str, str]:
    """Return ``(name, address)`` from a Graph ``recipient`` object."""
    email = value.get("emailAddress") if isinstance(value, dict) else None
    if not isinstance(email, dict):
        return "", ""
    name = email.get("name")
    address = email.get("address")
    return (
        name.strip() if isinstance(name, str) else "",
        address.strip() if isinstance(address, str) else "",
    )


def _format_recipient(name: str, address: str) -> str:
    if name and address and name != address:
        return f"{name} <{address}>"
    return address or name


def _received_at(message: dict[str, Any]) -> datetime:
    """When the message arrived, as an aware UTC datetime (Graph sends UTC)."""
    raw = message.get("receivedDateTime")
    if isinstance(raw, str):
        try:
            return datetime.fromisoformat(raw).astimezone(UTC)
        except ValueError:
            pass
    return datetime.now(UTC)


def _message_text(message: dict[str, Any]) -> str | None:
    """The message body as plain text, or ``None`` when it was not returned."""
    body = message.get("body")
    if not isinstance(body, dict):
        return None
    content = body.get("content")
    if not isinstance(content, str):
        return ""
    if str(body.get("contentType", "")).lower() == "html":
        return html_to_text(content)
    return content.strip()


@ConnectorRegistry.register("outlook")
class OutlookConnector(BaseConnector):
    """Sync the Outlook inbox through Microsoft Graph delta queries."""

    connector_id = "outlook"
    display_name = "Outlook / Microsoft 365"
    auth_type = "oauth"
    indexed_sources = ("outlook",)

    def __init__(self, *, credentials_path: str = "") -> None:
        self._credentials_path = credentials_path or _DEFAULT_CREDENTIALS_PATH
        self._status = SyncStatus()

    def is_connected(self) -> bool:
        return bool(stored_token(self._credentials_path))

    def disconnect(self) -> None:
        delete_tokens(self._credentials_path)
        self._status = SyncStatus()

    def auth_url(self) -> str:
        """Refused: a consent URL is only useful to the flow that keeps its
        PKCE verifier, which ``oauth/start`` and ``alp connect`` do."""
        raise NotImplementedError(
            pkce_sign_in_hint(OAUTH_PROVIDERS["microsoft"], self.connector_id)
        )

    def handle_callback(self, code: str) -> None:
        """Refused: a pasted authorization code arrives without the PKCE
        verifier of the sign-in that produced it, so Microsoft would not
        redeem it."""
        raise ValueError(
            pkce_sign_in_hint(OAUTH_PROVIDERS["microsoft"], self.connector_id)
        )

    def _get(self, url: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        """Call Graph with the stored token; refresh once after a 401."""
        return call_with_token_refresh(
            lambda token: _graph_get(token, url, params),
            credentials_path=self._credentials_path,
            display_name=self.display_name,
            refresh_fn=_graph_refresh_token,
        )

    @staticmethod
    def _first_round(since: datetime | None) -> tuple[str, dict[str, str]]:
        """The request that starts a delta round over the inbox, newest first.

        With *since*, the round covers only mail received from then on; Graph
        returns at most 5,000 messages for a filtered delta query. Later
        rounds follow the returned links, which keep the same query.
        """
        params = {"$select": _MESSAGE_FIELDS, "$orderby": "receivedDateTime desc"}
        if since is not None:
            start = to_utc(since).strftime("%Y-%m-%dT%H:%M:%SZ")
            params["$filter"] = f"receivedDateTime ge {start}"
        return _INBOX_DELTA_URL, params

    def _document(self, message: dict[str, Any]) -> Document | None:
        """Turn a delta entry into a Document; ``None`` for entries to skip."""
        if "@removed" in message:
            # Deleted or moved out of the inbox. Indexed copies stay; no
            # connector removes items deleted at the source.
            return None
        graph_id = message.get("id")
        if not isinstance(graph_id, str) or not graph_id:
            return None
        text = _message_text(message)
        if text is None:
            # No body in this entry: indexing it would replace the stored text.
            return None

        # The RFC Message-ID survives moves between folders; the Graph id does
        # not. It also matches the ids of mail indexed before over IMAP.
        internet_id = message.get("internetMessageId")
        native_id = (
            internet_id.strip()
            if isinstance(internet_id, str) and internet_id.strip()
            else graph_id
        )

        sender_name, sender_address = _recipient(message.get("from"))
        people = [(sender_name, sender_address)]
        for key in ("toRecipients", "ccRecipients"):
            recipients = message.get(key)
            if isinstance(recipients, list):
                people.extend(_recipient(r) for r in recipients)
        participants: list[str] = []
        participants_raw: list[str] = []
        for name, address in people:
            if address and address.lower() not in participants:
                participants.append(address.lower())
            formatted = _format_recipient(name, address)
            if formatted and formatted not in participants_raw:
                participants_raw.append(formatted)

        subject = message.get("subject")
        conversation = message.get("conversationId")
        web_link = message.get("webLink")
        return Document(
            doc_id=f"outlook:{native_id}",
            source="outlook",
            source_id=native_id,
            doc_type="email",
            content=text,
            title=subject if isinstance(subject, str) else "",
            author=_format_recipient(sender_name, sender_address),
            participants=participants,
            participants_raw=participants_raw,
            timestamp=_received_at(message),
            thread_id=conversation if isinstance(conversation, str) else None,
            url=web_link if isinstance(web_link, str) and web_link else None,
            channel="inbox",
            metadata={"graph_id": graph_id},
        )

    def sync(
        self, *, since: datetime | None = None, cursor: str | None = None
    ) -> Iterator[Document]:
        """Yield inbox messages created or changed since the last delta round.

        *cursor* is a delta link or next link from an earlier sync and
        replaces *since*. Without one, *since* limits the first round to mail
        received from then on.
        """
        self._status = SyncStatus(state="syncing")
        url, params = self._first_round(since)
        resuming = False
        if cursor:
            if _is_graph_link(cursor):
                url, params, resuming = cursor, None, True
            else:
                logger.warning(
                    "Ignoring a stored Outlook cursor that is not a Graph link"
                )

        seen_links: set[str] = set()
        synced = 0
        try:
            while True:
                try:
                    page = self._get(url, params)
                except httpx.HTTPStatusError as exc:
                    if not (resuming and _sync_state_expired(exc)):
                        raise
                    # Graph no longer knows this delta state: start a new round.
                    logger.info("Outlook delta link expired; starting a new round")
                    url, params = self._first_round(since)
                    resuming = False
                    continue
                resuming = False

                messages = page.get("value")
                for message in messages if isinstance(messages, list) else []:
                    if not isinstance(message, dict):
                        continue
                    doc = self._document(message)
                    if doc is None:
                        continue
                    synced += 1
                    self._status.items_synced = synced
                    yield doc

                # A page carries a nextLink (more pages in this round) or a
                # deltaLink (the round is complete), never both.
                next_link = page.get("@odata.nextLink")
                round_complete = not (isinstance(next_link, str) and next_link)
                link = page.get("@odata.deltaLink") if round_complete else next_link
                if not isinstance(link, str) or not link:
                    logger.warning("Microsoft Graph ended a delta round without a link")
                    self._status.cursor = None
                    break
                if not _is_graph_link(link):
                    raise RuntimeError(
                        "Microsoft Graph returned a paging link outside "
                        "graph.microsoft.com; stopping the sync."
                    )
                # Every document before this link has been yielded.
                self._status.cursor = link
                if round_complete:
                    break
                if link in seen_links:
                    raise RuntimeError(
                        "Microsoft Graph returned the same page twice; "
                        "stopping the sync."
                    )
                seen_links.add(link)
                url, params = link, None
        except Exception as exc:
            self._status.state = "error"
            self._status.error = str(exc)
            raise

        self._status.state = "idle"
        self._status.last_sync = datetime.now(UTC)

    def sync_status(self) -> SyncStatus:
        return self._status

    def mcp_tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="outlook_search_emails",
                description="Search Outlook messages by keyword.",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Search query"},
                    },
                    "required": ["query"],
                },
                category="communication",
            ),
            ToolSpec(
                name="outlook_list_unread",
                description="List recent unread Outlook emails.",
                parameters={
                    "type": "object",
                    "properties": {
                        "max_results": {
                            "type": "integer",
                            "description": "Max results",
                            "default": 10,
                        },
                    },
                },
                category="communication",
            ),
        ]
