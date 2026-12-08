"""Outlook / Microsoft 365 connector: the inbox through Microsoft Graph.

Signs in with the Microsoft identity platform's authorization code flow with
PKCE (``OAUTH_PROVIDERS["microsoft"]``: the delegated Microsoft Graph permission
``Mail.ReadWrite`` plus ``offline_access``) and reads the inbox with a delta
query, ``GET /me/mailFolders/inbox/messages/delta``. The sign-in runs in
``/v1/connectors/outlook/oauth/start`` and its callback, or in
``alp connect outlook``: each keeps the PKCE verifier until it redeems the code.

A sync follows ``@odata.nextLink`` pages until Graph returns an
``@odata.deltaLink``. That link is the change cursor: SyncEngine stores it, and
the next sync asks Graph only for messages created or changed since. A 401
refreshes the access token once with the stored refresh token and retries.

The agent tools read mail and change it (drafts, read state, folder, flag).
None sends or forwards mail: a draft waits in Drafts for the user.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from email.utils import getaddresses
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

import httpx

from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.agent_tools import (
    ConnectorTool,
    ConnectorToolError,
    bounded_int,
    optional_bool,
    optional_str,
    require_str,
)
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

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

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
# What the agent tools list for each message (no body).
_SUMMARY_FIELDS = (
    "id,subject,from,toRecipients,receivedDateTime,isRead,bodyPreview,"
    "conversationId,webLink"
)
# Well-known mail folder names Graph accepts in place of a folder id.
_WELL_KNOWN_FOLDERS = (
    "inbox",
    "sentitems",
    "drafts",
    "archive",
    "deleteditems",
    "junkemail",
)
# Where outlook_move_message moves a message by name; any other destination
# must be a folder id.
_MOVE_FOLDERS = ("archive", "deleteditems", "inbox", "junkemail")
_FLAG_STATUSES = ("flagged", "notFlagged")
_MAX_RECIPIENTS = 50
_MAX_DRAFT_CHARS = 100_000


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


def _graph_request(
    token: str, method: str, url: str, body: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Send a POST or PATCH with a JSON body to Graph; return its JSON object.

    A response without content (204) returns ``{}``.
    """
    resp = httpx.request(
        method,
        url,
        json=dict(body) if body is not None else None,
        headers={"Authorization": f"Bearer {token}"},
        timeout=30.0,
    )
    resp.raise_for_status()
    if not resp.content:
        return {}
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


# ---------------------------------------------------------------------------
# Agent tool helpers
# ---------------------------------------------------------------------------

# Graph message ids are URL-safe base64 text; anything else is refused.
_MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9+/=_-]{1,512}$")


def _graph_error_text(exc: httpx.HTTPStatusError) -> str:
    """Graph's error ``code`` and ``message`` for the model."""
    status = exc.response.status_code
    code = message = ""
    try:
        body = exc.response.json()
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        code = str(error.get("code") or "")
        message = str(error.get("message") or "")
    text = f"Microsoft Graph answered HTTP {status}"
    if code:
        text += f" ({code})"
    if message:
        text += f": {message}"
    if status == 429:
        text += " Try again in a minute."
    return text


def _message_id_arg(params: Mapping[str, Any]) -> str:
    message_id = require_str(params, "message_id", max_len=512)
    if not _MESSAGE_ID_RE.match(message_id):
        raise ConnectorToolError(
            "'message_id' must be an id from outlook_search_messages or "
            "outlook_list_messages."
        )
    return message_id


def _message_url(message_id: str) -> str:
    return f"{_GRAPH_API_BASE}/me/messages/{quote(message_id, safe='')}"


# A plain address: one @, no spaces or address-list punctuation, a dot in the
# domain. Graph checks the rest.
_ADDRESS_PART = r"[^@\s<>(),;:\"\[\]]+"
_ADDRESS_RE = re.compile(rf"^{_ADDRESS_PART}@{_ADDRESS_PART}\.{_ADDRESS_PART}$")


def _recipients_arg(params: Mapping[str, Any], key: str) -> list[dict[str, Any]]:
    """Addresses (``a@x.com`` or ``Name <a@x.com>``) as Graph recipients.

    Takes a list of strings or one string separated by commas or semicolons.
    """
    raw = params.get(key)
    if raw is None or raw == "" or raw == []:
        return []
    if isinstance(raw, str):
        items = [raw.replace(";", ",")]
    elif isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        items = list(raw)
    else:
        raise ConnectorToolError(f"'{key}' must be a list of email addresses.")
    if sum(len(item) for item in items) > 10_000:
        raise ConnectorToolError(f"'{key}' is too long.")
    recipients: list[dict[str, Any]] = []
    for name, address in getaddresses(items):
        address = address.strip()
        if not _ADDRESS_RE.match(address):
            raise ConnectorToolError(
                f"'{key}' has an invalid email address: {address or name!r}."
            )
        email: dict[str, str] = {"address": address}
        if name.strip():
            email["name"] = name.strip()
        recipients.append({"emailAddress": email})
    if len(recipients) > _MAX_RECIPIENTS:
        raise ConnectorToolError(f"'{key}' has more than {_MAX_RECIPIENTS} addresses.")
    return recipients


def _graph_error_code(exc: httpx.HTTPStatusError) -> str:
    try:
        body = exc.response.json()
    except ValueError:
        return ""
    error = body.get("error") if isinstance(body, dict) else None
    return str(error.get("code") or "") if isinstance(error, dict) else ""


def _message_summary(message: Mapping[str, Any]) -> dict[str, Any]:
    """A listed message: sender, subject, time, read state and preview."""
    sender_name, sender_address = _recipient(message.get("from"))
    recipients = message.get("toRecipients")
    return {
        "id": message.get("id", ""),
        "subject": message.get("subject") or "",
        "from": _format_recipient(sender_name, sender_address),
        "to": [
            _format_recipient(*_recipient(r))
            for r in (recipients if isinstance(recipients, list) else [])
        ],
        "received": message.get("receivedDateTime"),
        "is_read": message.get("isRead"),
        "preview": message.get("bodyPreview") or "",
        "conversation_id": message.get("conversationId"),
        "url": message.get("webLink"),
    }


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

    # ------------------------------------------------------------------
    # Agent tools (the grant is Mail.ReadWrite; no tool sends or forwards)
    # ------------------------------------------------------------------

    def _tool_get(self, url: str, params: dict[str, str] | None = None) -> Any:
        """GET Graph for a tool; Graph's refusals become tool errors."""
        try:
            return self._get(url, params)
        except httpx.HTTPStatusError as exc:
            raise ConnectorToolError(_graph_error_text(exc)) from None

    def _tool_search(self, **params: Any) -> dict[str, Any]:
        query = require_str(params, "query", max_len=500)
        # The query goes inside a quoted $search value: drop the characters
        # that would end it early.
        cleaned = " ".join(query.replace('"', " ").replace("\\", " ").split())
        if not cleaned:
            raise ConnectorToolError("'query' has no words to search for.")
        limit = bounded_int(params, "limit", default=10, low=1, high=25)
        page = self._tool_get(
            f"{_GRAPH_API_BASE}/me/messages",
            {
                "$search": f'"{cleaned}"',
                "$top": str(limit),
                "$select": _SUMMARY_FIELDS,
            },
        )
        messages = page.get("value") if isinstance(page, dict) else None
        return {
            "messages": [
                _message_summary(m)
                for m in (messages if isinstance(messages, list) else [])
                if isinstance(m, dict)
            ]
        }

    def _tool_list_messages(self, **params: Any) -> dict[str, Any]:
        folder = (optional_str(params, "folder", max_len=40) or "inbox").lower()
        if folder not in _WELL_KNOWN_FOLDERS:
            raise ConnectorToolError(
                "'folder' must be one of: " + ", ".join(_WELL_KNOWN_FOLDERS) + "."
            )
        unread_only = optional_bool(params, "unread_only", default=False)
        limit = bounded_int(params, "limit", default=10, low=1, high=50)
        query = {
            "$top": str(limit),
            "$select": _SUMMARY_FIELDS,
            "$orderby": "receivedDateTime desc",
        }
        if unread_only:
            # Graph wants an $orderby property in $filter too, and first.
            query["$filter"] = (
                "receivedDateTime ge 1900-01-01T00:00:00Z and isRead eq false"
            )
        page = self._tool_get(
            f"{_GRAPH_API_BASE}/me/mailFolders/{folder}/messages", query
        )
        messages = page.get("value") if isinstance(page, dict) else None
        return {
            "folder": folder,
            "messages": [
                _message_summary(m)
                for m in (messages if isinstance(messages, list) else [])
                if isinstance(m, dict)
            ],
        }

    def _tool_read_message(self, **params: Any) -> str:
        message_id = _message_id_arg(params)
        max_chars = bounded_int(
            params, "max_chars", default=15_000, low=500, high=19_000
        )
        message = self._tool_get(
            _message_url(message_id), {"$select": _MESSAGE_FIELDS + ",isRead"}
        )
        if not isinstance(message, dict):
            raise ConnectorToolError("Microsoft Graph returned no message.")
        summary = _message_summary(message)
        cc = message.get("ccRecipients")
        lines = [
            f"Subject: {summary['subject']}",
            f"From: {summary['from']}",
            f"To: {', '.join(summary['to'])}",
        ]
        if isinstance(cc, list) and cc:
            lines.append(
                f"Cc: {', '.join(_format_recipient(*_recipient(r)) for r in cc)}"
            )
        lines.append(f"Received: {summary['received']}")
        if summary["url"]:
            lines.append(f"Link: {summary['url']}")
        body = _message_text(message) or ""
        if len(body) > max_chars:
            body = body[:max_chars] + "\n\n[Truncated: the message is longer.]"
        return "\n".join(lines) + "\n\n" + body

    def _tool_list_folders(self, **params: Any) -> dict[str, Any]:
        parent_id = optional_str(params, "parent_id", max_len=512)
        if parent_id and not _MESSAGE_ID_RE.match(parent_id):
            raise ConnectorToolError(
                "'parent_id' must be a folder id from outlook_list_folders."
            )
        url = f"{_GRAPH_API_BASE}/me/mailFolders"
        if parent_id:
            url += f"/{quote(parent_id, safe='')}/childFolders"
        page = self._tool_get(
            url,
            {
                "$top": "100",
                "$select": "id,displayName,childFolderCount,unreadItemCount,"
                "totalItemCount",
            },
        )
        folders = page.get("value") if isinstance(page, dict) else None
        return {
            "folders": [
                {
                    "id": f.get("id", ""),
                    "name": f.get("displayName") or "",
                    "unread": f.get("unreadItemCount", 0),
                    "total": f.get("totalItemCount", 0),
                    "subfolders": f.get("childFolderCount", 0),
                }
                for f in (folders if isinstance(folders, list) else [])
                if isinstance(f, dict)
            ]
        }

    def _tool_write(
        self, method: str, url: str, body: Mapping[str, Any]
    ) -> dict[str, Any]:
        """POST or PATCH Graph for a tool; refresh once after a 401.

        A token granted before the connector asked for ``Mail.ReadWrite``
        gets 403 ``ErrorAccessDenied`` on every change: only a new sign-in
        grants the permission.
        """
        try:
            return call_with_token_refresh(
                lambda token: _graph_request(token, method, url, body),
                credentials_path=self._credentials_path,
                display_name=self.display_name,
                refresh_fn=_graph_refresh_token,
            )
        except httpx.HTTPStatusError as exc:
            if (
                exc.response.status_code == 403
                and _graph_error_code(exc) == "ErrorAccessDenied"
            ):
                raise ConnectorToolError(
                    "Microsoft Graph refused the change (ErrorAccessDenied): the "
                    "Outlook sign-in does not grant the Mail.ReadWrite permission. "
                    "Ask the user to disconnect Outlook and connect it again, "
                    "which grants it."
                ) from None
            raise ConnectorToolError(_graph_error_text(exc)) from None

    def _tool_create_draft(self, **params: Any) -> dict[str, Any]:
        body = params.get("body")
        if body is None:
            body = ""
        if not isinstance(body, str):
            raise ConnectorToolError("'body' must be a string.")
        if len(body) > _MAX_DRAFT_CHARS:
            raise ConnectorToolError(
                f"'body' is longer than {_MAX_DRAFT_CHARS} characters."
            )
        reply_all = optional_bool(params, "reply_all", default=False)
        if optional_str(params, "message_id", max_len=512) is not None:
            message_id = _message_id_arg(params)
            for key in ("subject", "to", "cc"):
                if params.get(key) not in (None, "", []):
                    raise ConnectorToolError(
                        f"'{key}' does not apply to a reply draft: Outlook takes "
                        "the subject and recipients from the message replied to."
                    )
            action = "createReplyAll" if reply_all else "createReply"
            draft = self._tool_write(
                "POST", f"{_message_url(message_id)}/{action}", {"comment": body}
            )
            kind = "reply-all draft" if reply_all else "reply draft"
        else:
            if reply_all:
                raise ConnectorToolError("'reply_all' needs 'message_id'.")
            subject = optional_str(params, "subject", max_len=500) or ""
            to = _recipients_arg(params, "to")
            cc = _recipients_arg(params, "cc")
            if not (subject or body.strip() or to or cc):
                raise ConnectorToolError(
                    "A new draft needs a subject, a body or a recipient."
                )
            draft = self._tool_write(
                "POST",
                f"{_GRAPH_API_BASE}/me/messages",
                {
                    "subject": subject,
                    "body": {"contentType": "Text", "content": body},
                    "toRecipients": to,
                    "ccRecipients": cc,
                },
            )
            kind = "draft"
        return {
            "status": f"Saved a {kind} in the Drafts folder. It was not sent: "
            "the user reviews and sends it in Outlook.",
            "draft_id": draft.get("id", ""),
            "subject": draft.get("subject") or "",
            "url": draft.get("webLink") or "",
        }

    def _tool_mark_read(self, **params: Any) -> dict[str, Any]:
        message_id = _message_id_arg(params)
        if not isinstance(params.get("is_read"), bool):
            raise ConnectorToolError("'is_read' must be true or false.")
        is_read: bool = params["is_read"]
        self._tool_write("PATCH", _message_url(message_id), {"isRead": is_read})
        return {"message_id": message_id, "is_read": is_read}

    def _tool_move_message(self, **params: Any) -> dict[str, Any]:
        message_id = _message_id_arg(params)
        destination = require_str(params, "destination", max_len=512)
        if destination.lower() in _MOVE_FOLDERS:
            destination = destination.lower()
        elif destination.lower() in _WELL_KNOWN_FOLDERS or not (
            len(destination) >= 16 and _MESSAGE_ID_RE.match(destination)
        ):
            raise ConnectorToolError(
                "'destination' must be one of "
                + ", ".join(_MOVE_FOLDERS)
                + ", or a folder id from outlook_list_folders."
            )
        moved = self._tool_write(
            "POST", f"{_message_url(message_id)}/move", {"destinationId": destination}
        )
        return {
            "status": f"Moved the message to {destination}. It has a new id there.",
            "message_id": moved.get("id", ""),
        }

    def _tool_flag_message(self, **params: Any) -> dict[str, Any]:
        message_id = _message_id_arg(params)
        status = require_str(params, "status", max_len=20)
        if status not in _FLAG_STATUSES:
            raise ConnectorToolError(
                "'status' must be one of: " + ", ".join(_FLAG_STATUSES) + "."
            )
        self._tool_write(
            "PATCH", _message_url(message_id), {"flag": {"flagStatus": status}}
        )
        return {"message_id": message_id, "flag": status}

    def agent_tools(self) -> list[BaseTool]:
        """Live tools over the mailbox.

        Reads: search, list and read messages, list folders. Writes (the
        ``Mail.ReadWrite`` grant): save a new, reply or reply-all draft, mark
        read or unread, move, flag. No tool sends or forwards mail: a draft
        stays in Drafts until the user sends it.
        """

        def tool(
            name: str,
            description: str,
            handler: Callable[..., Any],
            parameters: Any,
            *,
            writes: bool = False,
        ) -> ConnectorTool:
            return ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name=name,
                description=description,
                handler=handler,
                parameters=parameters,
                writes=writes,
            )

        message_id = {
            "type": "string",
            "description": "id from a search or list result.",
        }

        return [
            tool(
                "outlook_search_messages",
                "Search all Outlook mail folders. Accepts words or KQL such "
                "as from:ana subject:invoice. Returns ids, senders, subjects "
                "and previews.",
                self._tool_search,
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "What to find."},
                        "limit": {
                            "type": "integer",
                            "description": "Maximum messages (default 10, max 25).",
                        },
                    },
                    "required": ["query"],
                },
            ),
            tool(
                "outlook_list_messages",
                "List the newest messages of an Outlook folder, optionally "
                "only unread ones.",
                self._tool_list_messages,
                {
                    "type": "object",
                    "properties": {
                        "folder": {
                            "type": "string",
                            "enum": list(_WELL_KNOWN_FOLDERS),
                            "description": "Mail folder (default inbox).",
                        },
                        "unread_only": {
                            "type": "boolean",
                            "description": "Only unread messages (default false).",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum messages (default 10, max 50).",
                        },
                    },
                },
            ),
            tool(
                "outlook_read_message",
                "Read one Outlook message in full, as plain text.",
                self._tool_read_message,
                {
                    "type": "object",
                    "properties": {
                        "message_id": {
                            "type": "string",
                            "description": "id from a search or list result.",
                        },
                        "max_chars": {
                            "type": "integer",
                            "description": "Maximum characters (default 15000).",
                        },
                    },
                    "required": ["message_id"],
                },
            ),
            tool(
                "outlook_list_folders",
                "List Outlook mail folders with their ids and unread counts. "
                "Pass parent_id to list a folder's subfolders.",
                self._tool_list_folders,
                {
                    "type": "object",
                    "properties": {
                        "parent_id": {
                            "type": "string",
                            "description": "Folder id whose subfolders to list.",
                        },
                    },
                },
            ),
            tool(
                "outlook_create_draft",
                "Save an Outlook draft; it is never sent. Without message_id: a "
                "new draft from subject, body, to and cc. With message_id: a "
                "reply (or reply-all) draft with body as the comment. The user "
                "sends it from Outlook.",
                self._tool_create_draft,
                {
                    "type": "object",
                    "properties": {
                        "subject": {
                            "type": "string",
                            "description": "Subject of a new draft.",
                        },
                        "body": {"type": "string", "description": "Plain text."},
                        "to": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Addresses of a new draft.",
                        },
                        "cc": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Cc addresses of a new draft.",
                        },
                        "message_id": {
                            "type": "string",
                            "description": "Message to draft a reply to.",
                        },
                        "reply_all": {
                            "type": "boolean",
                            "description": "Reply to all (default false).",
                        },
                    },
                },
                writes=True,
            ),
            tool(
                "outlook_mark_read",
                "Mark an Outlook message read or unread.",
                self._tool_mark_read,
                {
                    "type": "object",
                    "properties": {
                        "message_id": message_id,
                        "is_read": {
                            "type": "boolean",
                            "description": "true for read, false for unread.",
                        },
                    },
                    "required": ["message_id", "is_read"],
                },
                writes=True,
            ),
            tool(
                "outlook_move_message",
                "Move an Outlook message to archive, deleteditems, inbox, "
                "junkemail or a folder id. Returns its new id.",
                self._tool_move_message,
                {
                    "type": "object",
                    "properties": {
                        "message_id": message_id,
                        "destination": {
                            "type": "string",
                            "description": "archive, deleteditems, inbox, "
                            "junkemail or an id from outlook_list_folders.",
                        },
                    },
                    "required": ["message_id", "destination"],
                },
                writes=True,
            ),
            tool(
                "outlook_flag_message",
                "Flag an Outlook message for follow-up, or clear the flag.",
                self._tool_flag_message,
                {
                    "type": "object",
                    "properties": {
                        "message_id": message_id,
                        "status": {
                            "type": "string",
                            "enum": list(_FLAG_STATUSES),
                            "description": "flagged or notFlagged.",
                        },
                    },
                    "required": ["message_id", "status"],
                },
                writes=True,
            ),
        ]
