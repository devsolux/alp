"""Dropbox connector — bulk file sync via the Dropbox API v2.

Uses an access token the user generates in the Dropbox App Console and pastes
into ALP; ``users/get_current_account`` checks it before it is saved. Such a
token comes without a refresh token, so it cannot be renewed:
when Dropbox rejects it (HTTP 401), sync raises
:class:`~alp.connectors.oauth.ReconnectRequiredError`.
All network calls are isolated in module-level functions (``_dropbox_api_*``)
to make them trivially mockable in tests.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import httpx

from alp.connectors._stubs import BaseConnector, Document, SyncStatus
from alp.connectors.oauth import (
    ReconnectRequiredError,
    delete_tokens,
    save_tokens,
    stored_token,
)
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry
from alp.tools._stubs import ToolSpec

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DROPBOX_API_BASE = "https://api.dropboxapi.com/2"
_DROPBOX_CONTENT_BASE = "https://content.dropboxapi.com/2"
_DROPBOX_AUTH_URL = "https://www.dropbox.com/oauth2/authorize"
_DROPBOX_SCOPES = ["files.metadata.read", "files.content.read"]
_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "dropbox.json")
_EXPIRED_TOKEN_PROBLEM = (
    "Dropbox rejected the stored access token: it has expired or was revoked, "
    "and a pasted access token cannot be refreshed. Generate a new access token "
    "in the Dropbox App Console."
)


# File extensions whose content can be downloaded and stored as text
_TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".csv",
    ".py",
    ".js",
    ".ts",
    ".html",
    ".htm",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".rst",
    ".sh",
    ".log",
}


class DropboxTokenError(ValueError):
    """A pasted Dropbox access token was refused or could not be checked.

    The message is written for the user and never contains the token or the
    response body (Dropbox may echo a malformed ``Authorization`` header).
    """


# ``auth_apiv2.AuthError`` tags Dropbox returns with HTTP 401.
_AUTH_ERROR_MESSAGES: dict[str, str] = {
    "expired_access_token": (
        "The Dropbox access token has expired. Generate a new one in the App "
        "Console (Settings tab)."
    ),
    "missing_scope": (
        "The Dropbox app lacks the account_info.read permission ALP checks the "
        "token with. Enable it on the app's Permissions tab, then generate a "
        "new access token."
    ),
}
_REJECTED_TOKEN_MESSAGE = (
    "Dropbox rejected the access token. Generate a new one in the App Console "
    "(Settings tab) and paste all of it."
)

# ---------------------------------------------------------------------------
# Module-level API functions (easy to patch in tests)
# ---------------------------------------------------------------------------


def _auth_error_tag(resp: httpx.Response) -> str:
    """Return the ``.tag`` of a 401 body's ``error``, or ``""``."""
    try:
        error = resp.json().get("error")
    except ValueError:
        return ""
    if isinstance(error, dict):
        tag = error.get(".tag")
        if isinstance(tag, str):
            return tag
    return ""


def _dropbox_api_check_token(token: str) -> None:
    """Check an access token with ``POST /2/users/get_current_account``.

    The RPC takes no arguments, so the request has no body. Dropbox answers
    401 with an ``auth_apiv2.AuthError`` for a bad, expired or under-scoped
    token. Raises :class:`DropboxTokenError` for that and any other failure,
    so a token that does not work never reaches disk.
    """
    try:
        resp = httpx.post(
            f"{_DROPBOX_API_BASE}/users/get_current_account",
            headers={"Authorization": f"Bearer {token}"},
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        raise DropboxTokenError(
            f"Could not reach Dropbox to check the access token ({type(exc).__name__})."
        ) from exc
    status = resp.status_code
    if status == 401:
        raise DropboxTokenError(
            _AUTH_ERROR_MESSAGES.get(_auth_error_tag(resp), _REJECTED_TOKEN_MESSAGE)
        )
    if status == 403:
        raise DropboxTokenError("Dropbox refused access for this account (HTTP 403).")
    if status == 429:
        raise DropboxTokenError(
            "Dropbox is rate limiting requests (HTTP 429). Wait a minute and try again."
        )
    if status >= 400:
        raise DropboxTokenError(
            f"Could not check the Dropbox access token: Dropbox answered HTTP {status}."
        )


def _dropbox_api_list_folder(
    token: str,
    *,
    path: str = "",
    cursor: str | None = None,
) -> dict[str, Any]:
    """Call the Dropbox ``files/list_folder`` (or ``/continue``) endpoint.

    Parameters
    ----------
    token:
        OAuth Bearer access token.
    path:
        Dropbox path to list.  Use ``""`` (empty string) for the root.
    cursor:
        Pagination cursor from a previous response; if provided, calls
        ``files/list_folder/continue`` instead.

    Returns
    -------
    dict
        Raw API response containing ``entries``, ``cursor``, and
        ``has_more``.
    """
    if cursor is not None:
        resp = httpx.post(
            f"{_DROPBOX_API_BASE}/files/list_folder/continue",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json={"cursor": cursor},
            timeout=30.0,
        )
    else:
        resp = httpx.post(
            f"{_DROPBOX_API_BASE}/files/list_folder",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json={"path": path, "recursive": True},
            timeout=30.0,
        )
    resp.raise_for_status()
    return resp.json()


def _dropbox_api_download(token: str, path: str) -> str:
    """Download a file from Dropbox and return its content as a string.

    Parameters
    ----------
    token:
        OAuth Bearer access token.
    path:
        Dropbox path of the file to download.

    Returns
    -------
    str
        File content decoded as UTF-8.
    """
    import json as _json

    resp = httpx.post(
        f"{_DROPBOX_CONTENT_BASE}/files/download",
        headers={
            "Authorization": f"Bearer {token}",
            "Dropbox-API-Arg": _json.dumps({"path": path}),
        },
        timeout=60.0,
    )
    resp.raise_for_status()
    return resp.text


# ---------------------------------------------------------------------------
# DropboxConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("dropbox")
class DropboxConnector(BaseConnector):
    """Connector that syncs files from Dropbox via the REST API v2.

    Authentication is handled through Dropbox OAuth 2.0.  Tokens are stored
    locally in a JSON credentials file.

    Parameters
    ----------
    credentials_path:
        Path to the JSON file where OAuth tokens are stored.  Defaults to
        ``~/.alp/connectors/dropbox.json``.
    """

    connector_id = "dropbox"
    display_name = "Dropbox"
    auth_type = "oauth"

    def __init__(self, credentials_path: str = "") -> None:
        self._credentials_path = credentials_path or _DEFAULT_CREDENTIALS_PATH
        self._items_synced: int = 0
        self._items_total: int = 0
        self._last_sync: datetime | None = None
        self._last_cursor: str | None = None

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """Return ``True`` if the credentials file holds a non-empty token."""
        return bool(stored_token(self._credentials_path, "token"))

    def disconnect(self) -> None:
        """Delete the stored credentials file."""
        delete_tokens(self._credentials_path)

    def auth_url(self) -> str:
        """Return a Dropbox OAuth consent URL requesting file access scopes."""
        from urllib.parse import urlencode

        params = {
            "client_id": "",  # placeholder — real client_id from config
            "response_type": "code",
            "token_access_type": "offline",
            "scope": " ".join(_DROPBOX_SCOPES),
        }
        return f"{_DROPBOX_AUTH_URL}?{urlencode(params)}"

    def handle_callback(self, code: str) -> None:
        """Check a pasted access token, then save it (*code* holds it).

        Dropbox has no OAuth provider in ALP: the user generates an access
        token in the App Console, and it cannot be refreshed. One
        ``users/get_current_account`` call checks it before anything is
        written, so a refused token raises :class:`DropboxTokenError` and
        leaves a saved one in place.
        """
        token = code.strip()
        if not token:
            raise DropboxTokenError("A Dropbox access token is required.")
        _dropbox_api_check_token(token)
        save_tokens(self._credentials_path, {"token": token})

    def _call[T](self, api_fn: Callable[[], T]) -> T:
        """Run *api_fn*; turn a 401 into :class:`ReconnectRequiredError`."""
        try:
            return api_fn()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 401:
                raise
        raise ReconnectRequiredError(self.display_name, _EXPIRED_TOKEN_PROBLEM)

    def sync(
        self,
        *,
        since: datetime | None = None,  # noqa: ARG002 — reserved for future use
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Yield :class:`Document` objects for Dropbox files.

        Lists all files recursively.  Text-extractable files (.txt, .md,
        .csv, .py, etc.) are downloaded and stored with their content.
        Other files are stored as metadata-only documents.

        Parameters
        ----------
        since:
            Not yet used (reserved for future incremental sync).
        cursor:
            Dropbox list_folder cursor from a previous sync to resume
            pagination.
        """
        token = stored_token(self._credentials_path, "token")
        if not token:
            raise ReconnectRequiredError(
                self.display_name, "No Dropbox access token is stored."
            )

        list_cursor: str | None = cursor
        synced = 0
        entries_seen: int = 0

        while True:
            list_resp = self._call(
                lambda: _dropbox_api_list_folder(token, path="", cursor=list_cursor)
            )
            entries: list[dict[str, Any]] = list_resp.get("entries", [])
            entries_seen += len(entries)

            for entry in entries:
                tag: str = entry.get(".tag", "")
                if tag != "file":
                    # Skip folders / deleted entries
                    continue

                name: str = entry.get("name", "")
                path_lower: str = entry.get("path_lower", "")
                server_modified: str = entry.get("server_modified", "")
                size: int = entry.get("size", 0)

                # Parse timestamp
                try:
                    timestamp = datetime.strptime(
                        server_modified, "%Y-%m-%dT%H:%M:%SZ"
                    ).replace(tzinfo=UTC)
                except (TypeError, ValueError):
                    timestamp = datetime.now(UTC)

                # Determine whether the file is text-extractable
                suffix = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
                if suffix in _TEXT_EXTENSIONS:
                    try:
                        content = self._call(
                            lambda: _dropbox_api_download(token, path_lower)
                        )
                    except httpx.HTTPStatusError as exc:
                        # 409 means this one file cannot be downloaded (gone,
                        # restricted or unsupported), so its name is indexed
                        # instead. A rate limit, a server error, a network
                        # error or an expired token fails the sync: a
                        # placeholder must never replace indexed text.
                        if exc.response.status_code != 409:
                            raise
                        content = f"[File: {name}]"
                else:
                    content = f"[File: {name}]"

                doc = Document(
                    doc_id=f"dropbox:{path_lower}",
                    source="dropbox",
                    doc_type="document",
                    content=content,
                    title=name,
                    timestamp=timestamp,
                    metadata={
                        "path": path_lower,
                        "size": size,
                    },
                )
                synced += 1
                yield doc

            has_more: bool = list_resp.get("has_more", False)
            next_cursor: str | None = list_resp.get("cursor")
            if not has_more:
                self._last_cursor = next_cursor
                break
            list_cursor = next_cursor

        self._items_synced = synced
        self._items_total = entries_seen
        self._last_sync = datetime.now(UTC)

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            items_total=self._items_total,
            last_sync=self._last_sync,
            cursor=self._last_cursor,
        )

    # ------------------------------------------------------------------
    # MCP tools
    # ------------------------------------------------------------------

    def mcp_tools(self) -> list[ToolSpec]:
        """Expose three MCP tool specs for real-time Dropbox queries."""
        return [
            ToolSpec(
                name="dropbox_search_files",
                description=(
                    "Search Dropbox files by filename or content keyword. "
                    "Returns matching files with path and metadata."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Search query string",
                        },
                        "max_results": {
                            "type": "integer",
                            "description": "Maximum number of files to return",
                            "default": 20,
                        },
                    },
                    "required": ["query"],
                },
                category="productivity",
            ),
            ToolSpec(
                name="dropbox_get_file",
                description=(
                    "Retrieve the full text content of a Dropbox file by its path."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Dropbox file path (e.g. '/notes.md')",
                        },
                    },
                    "required": ["path"],
                },
                category="productivity",
            ),
            ToolSpec(
                name="dropbox_list_recent",
                description=(
                    "List recently modified Dropbox files, "
                    "optionally filtered by file extension."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "extension": {
                            "type": "string",
                            "description": (
                                "Filter by file extension (e.g. '.md', '.txt'). "
                                "Leave empty to list all types."
                            ),
                            "default": "",
                        },
                        "max_results": {
                            "type": "integer",
                            "description": "Maximum number of files to return",
                            "default": 20,
                        },
                    },
                    "required": [],
                },
                category="productivity",
            ),
        ]
