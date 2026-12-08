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

import json
import re
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from alp.connectors._stubs import BaseConnector, Document, SyncStatus
from alp.connectors.agent_tools import (
    ConnectorTool,
    ConnectorToolError,
    bounded_int,
    optional_bool,
    optional_str,
    require_str,
)
from alp.connectors.oauth import (
    ReconnectRequiredError,
    delete_tokens,
    save_tokens,
    stored_token,
)
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DROPBOX_API_BASE = "https://api.dropboxapi.com/2"
_DROPBOX_CONTENT_BASE = "https://content.dropboxapi.com/2"
# Where the user creates the app and generates the access token.
_DROPBOX_APPS_URL = "https://www.dropbox.com/developers/apps"
# The permissions the Dropbox app needs (the Connectors page steps list them).
# Sync reads with the first two; only the write tools need the third.
_DROPBOX_SCOPES = ["files.metadata.read", "files.content.read", "files.content.write"]
_WRITE_SCOPE = "files.content.write"
_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "dropbox.json")
_EXPIRED_TOKEN_PROBLEM = (
    "Dropbox rejected the stored access token: it has expired or was revoked, "
    "and a pasted access token cannot be refreshed. Generate a new access token "
    "in the Dropbox App Console."
)
# Text files larger than this are indexed by name only, and a download stops
# reading here. The agent tool reads at most the smaller cap.
_MAX_SYNC_TEXT_BYTES = 2 * 1024 * 1024
_MAX_TOOL_READ_BYTES = 1024 * 1024
# The most text dropbox_upload_text uploads, UTF-8 encoded.
_MAX_TOOL_UPLOAD_BYTES = 1024 * 1024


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


def _error_body(resp: httpx.Response) -> dict[str, Any]:
    """The JSON error object of a Dropbox error response, or ``{}``."""
    try:
        body = resp.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _auth_error_tag(resp: httpx.Response) -> str:
    """Return the ``.tag`` of a 401 body's ``error``, or ``""``."""
    error = _error_body(resp).get("error")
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


def _dropbox_rpc(token: str, endpoint: str, body: Mapping[str, Any]) -> dict[str, Any]:
    """POST a JSON argument to an RPC endpoint and return its JSON result."""
    resp = httpx.post(
        f"{_DROPBOX_API_BASE}/{endpoint}",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        json=dict(body),
        timeout=30.0,
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict):
        raise RuntimeError("Dropbox returned a response that is not an object")
    return data


def _dropbox_api_list_folder(
    token: str,
    *,
    path: str = "",
    cursor: str | None = None,
    recursive: bool = True,
    limit: int | None = None,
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
    recursive:
        List every folder below *path* (the sync) or *path* only (a tool).
    limit:
        Maximum entries per page (Dropbox's ``limit``), when given.

    Returns
    -------
    dict
        Raw API response containing ``entries``, ``cursor``, and
        ``has_more``.
    """
    if cursor is not None:
        return _dropbox_rpc(token, "files/list_folder/continue", {"cursor": cursor})
    body: dict[str, Any] = {"path": path, "recursive": recursive}
    if limit is not None:
        body["limit"] = limit
    return _dropbox_rpc(token, "files/list_folder", body)


def _dropbox_api_search(
    token: str, query: str, *, path: str = "", max_results: int = 20
) -> dict[str, Any]:
    """Call ``files/search_v2``: files and folders whose name or text matches.

    Needs the ``files.metadata.read`` scope. Matches arrive in ``matches``,
    each with the file's metadata under ``metadata.metadata``.
    """
    options: dict[str, Any] = {"max_results": max_results}
    if path:
        options["path"] = path
    return _dropbox_rpc(token, "files/search_v2", {"query": query, "options": options})


def _dropbox_api_download(
    token: str, path: str, *, max_bytes: int = _MAX_SYNC_TEXT_BYTES
) -> str:
    """Download a file from Dropbox and return its content as text.

    Reads at most *max_bytes* bytes of the body and decodes them as UTF-8
    (undecodable bytes are replaced). An error response is read in full
    before :class:`httpx.HTTPStatusError` is raised, so its JSON error is
    available to the caller.
    """
    with httpx.stream(
        "POST",
        f"{_DROPBOX_CONTENT_BASE}/files/download",
        headers={
            "Authorization": f"Bearer {token}",
            # ASCII-only JSON: Dropbox requires it in this header.
            "Dropbox-API-Arg": json.dumps({"path": path}),
        },
        timeout=60.0,
    ) as resp:
        if resp.status_code >= 400:
            resp.read()
            resp.raise_for_status()
        data = bytearray()
        for chunk in resp.iter_bytes():
            data.extend(chunk)
            if len(data) >= max_bytes:
                break
    return bytes(data[:max_bytes]).decode("utf-8", errors="replace")


def _dropbox_api_upload(
    token: str, path: str, data: bytes, *, overwrite: bool = False
) -> dict[str, Any]:
    """Upload *data* to *path* with ``files/upload``; return the file's metadata.

    Mode ``add`` with ``autorename`` never replaces a file: when the name is
    taken, Dropbox adds a number to it. *overwrite* uses mode ``overwrite``.
    Needs the ``files.content.write`` scope.
    """
    arg = {
        "path": path,
        "mode": "overwrite" if overwrite else "add",
        "autorename": not overwrite,
    }
    resp = httpx.post(
        f"{_DROPBOX_CONTENT_BASE}/files/upload",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/octet-stream",
            # ASCII-only JSON: Dropbox requires it in this header.
            "Dropbox-API-Arg": json.dumps(arg),
        },
        content=data,
        timeout=60.0,
    )
    resp.raise_for_status()
    result = resp.json()
    if not isinstance(result, dict):
        raise RuntimeError("Dropbox returned a response that is not an object")
    return result


def _dropbox_api_create_folder(token: str, path: str) -> dict[str, Any]:
    """Create the folder *path* with ``files/create_folder_v2``.

    Returns ``{"metadata": {...}}``. A taken name is a 409 ``path/conflict``.
    Needs the ``files.content.write`` scope.
    """
    return _dropbox_rpc(
        token, "files/create_folder_v2", {"path": path, "autorename": False}
    )


# ---------------------------------------------------------------------------
# Agent tool helpers
# ---------------------------------------------------------------------------

_PATH_RE = re.compile(r"^(/.*|id:.+)$", re.DOTALL)


def _path_arg(params: Mapping[str, Any], key: str, *, root_ok: bool) -> str:
    """A Dropbox path (``/folder/file.txt`` or ``id:...``); ``""`` is the root."""
    raw = optional_str(params, key, max_len=4096) or ""
    if raw in ("", "/"):
        if root_ok:
            return ""
        raise ConnectorToolError(f"'{key}' must name a file, e.g. '/Notes/todo.md'.")
    if any(not ch.isprintable() for ch in raw) or not _PATH_RE.match(raw):
        raise ConnectorToolError(
            f"'{key}' must start with '/' (e.g. '/Notes/todo.md') or be an 'id:'."
        )
    return raw.rstrip("/") if root_ok else raw


def _write_path_arg(params: Mapping[str, Any], key: str, *, folder: bool) -> str:
    """A full Dropbox path to create: starts with '/', no '.' or '..' parts."""
    raw = require_str(params, key, max_len=4096)
    example = "/Notes/Ideas" if folder else "/Notes/todo.md"
    if any(not ch.isprintable() for ch in raw) or not raw.startswith("/"):
        raise ConnectorToolError(f"'{key}' must start with '/', e.g. '{example}'.")
    if folder:
        raw = raw.rstrip("/")
    parts = raw.split("/")[1:]
    if not raw or any(part in ("", ".", "..") for part in parts):
        raise ConnectorToolError(
            f"'{key}' must be a path such as '{example}', without '..', '.' "
            "or empty parts."
        )
    return raw


def _entry_summary(meta: Mapping[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "name": meta.get("name", ""),
        "path": meta.get("path_display") or meta.get("path_lower") or "",
        "type": meta.get(".tag", ""),
    }
    if meta.get(".tag") == "file":
        entry["size"] = meta.get("size")
        entry["modified"] = meta.get("server_modified")
    return entry


def _dropbox_error_text(exc: httpx.HTTPStatusError) -> str:
    """A model-facing message for a Dropbox error, never quoting a 400 body.

    Dropbox can echo a malformed ``Authorization`` header in a 400 body, so
    only the JSON ``error_summary`` of other errors is shown.
    """
    status = exc.response.status_code
    if status == 400:
        return "Dropbox refused the request (HTTP 400)."
    summary = _error_body(exc.response).get("error_summary")
    detail = f": {summary}" if isinstance(summary, str) and summary else ""
    if status == 409:
        return f"Dropbox could not do that{detail or ' (HTTP 409)'}."
    if status == 429:
        return "Dropbox is rate limiting requests (HTTP 429). Try again in a minute."
    return f"Dropbox answered HTTP {status}{detail}."


# ---------------------------------------------------------------------------
# DropboxConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("dropbox")
class DropboxConnector(BaseConnector):
    """Connector that syncs files from Dropbox via the REST API v2.

    Authentication is a pasted access token generated in the Dropbox App
    Console, stored locally in a JSON credentials file.

    Parameters
    ----------
    credentials_path:
        Path to the JSON file where the token is stored.  Defaults to
        ``<config dir>/connectors/dropbox.json``.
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
        """Return the App Console page where the user generates a token.

        Dropbox has no OAuth provider in ALP: the user creates an app with
        the ``_DROPBOX_SCOPES`` permissions and pastes its generated access
        token, which :meth:`handle_callback` checks.
        """
        return _DROPBOX_APPS_URL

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
        """Run *api_fn*; turn a 401 into :class:`ReconnectRequiredError`.

        A 401 ``missing_scope`` names the permission the app lacks: enabling
        it takes effect only in a newly generated token.
        """
        try:
            return api_fn()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 401:
                raise
            if _auth_error_tag(exc.response) == "missing_scope":
                error = _error_body(exc.response).get("error")
                scope = error.get("required_scope") if isinstance(error, dict) else ""
                needed = (
                    f"the {scope} permission"
                    if isinstance(scope, str) and scope
                    else "a permission ALP needs (" + ", ".join(_DROPBOX_SCOPES) + ")"
                )
                raise ReconnectRequiredError(
                    self.display_name,
                    f"The Dropbox app lacks {needed}. Enable it on the app's "
                    "Permissions tab in the Dropbox App Console, then generate a "
                    "new access token.",
                ) from None
        raise ReconnectRequiredError(self.display_name, _EXPIRED_TOKEN_PROBLEM)

    def _token(self) -> str:
        token = stored_token(self._credentials_path, "token")
        if not token:
            raise ReconnectRequiredError(
                self.display_name, "No Dropbox access token is stored."
            )
        return token

    def sync(
        self,
        *,
        since: datetime | None = None,  # noqa: ARG002 — the list cursor replaces it
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Yield :class:`Document` objects for Dropbox files.

        Lists all files recursively.  Text-extractable files (.txt, .md,
        .csv, .py, etc.) up to ``_MAX_SYNC_TEXT_BYTES`` are downloaded and
        stored with their content. Other files are stored as metadata-only
        documents.

        Parameters
        ----------
        since:
            Not used: the list cursor of the last sync already returns only
            changes.
        cursor:
            Dropbox list_folder cursor from a previous sync to resume
            pagination.
        """
        token = self._token()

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
                too_large = isinstance(size, int) and size > _MAX_SYNC_TEXT_BYTES
                if suffix in _TEXT_EXTENSIONS and not too_large:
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
    # Agent tools (writes need files.content.write; nothing deletes, moves
    # or shares)
    # ------------------------------------------------------------------

    def _tool_call[T](self, api_fn: Callable[[str], T]) -> T:
        """Run *api_fn(token)* for a tool; Dropbox refusals become tool errors."""
        token = self._token()
        try:
            return self._call(lambda: api_fn(token))
        except httpx.HTTPStatusError as exc:
            raise ConnectorToolError(_dropbox_error_text(exc)) from None

    def _tool_write_call[T](self, api_fn: Callable[[str], T]) -> T:
        """:meth:`_tool_call` for a write tool.

        A token generated before the app had ``files.content.write`` gets a
        401 ``missing_scope``. Sync still works with it, so that is a tool
        error rather than a reconnect.
        """

        def run(token: str) -> T:
            try:
                return api_fn(token)
            except httpx.HTTPStatusError as exc:
                resp = exc.response
                if resp.status_code != 401 or _auth_error_tag(resp) != "missing_scope":
                    raise
                error = _error_body(resp).get("error")
                scope = error.get("required_scope") if isinstance(error, dict) else ""
                if not isinstance(scope, str) or not scope:
                    scope = _WRITE_SCOPE
                raise ConnectorToolError(
                    f"Dropbox answered missing_scope: the access token lacks the "
                    f"{scope} permission. Ask the user to enable {scope} on the "
                    "app's Permissions tab in the Dropbox App Console, generate a "
                    "new access token, then disconnect Dropbox and connect it "
                    "again with it."
                ) from None

        return self._tool_call(run)

    def _tool_search(self, **params: Any) -> dict[str, Any]:
        query = require_str(params, "query", max_len=1000)
        path = _path_arg(params, "path", root_ok=True)
        limit = bounded_int(params, "limit", default=20, low=1, high=100)
        resp = self._tool_call(
            lambda token: _dropbox_api_search(
                token, query, path=path, max_results=limit
            )
        )
        results: list[dict[str, Any]] = []
        for match in resp.get("matches") or []:
            meta = match.get("metadata") if isinstance(match, Mapping) else None
            if isinstance(meta, Mapping) and isinstance(meta.get("metadata"), Mapping):
                meta = meta["metadata"]
            if isinstance(meta, Mapping):
                results.append(_entry_summary(meta))
        return {"results": results, "has_more": bool(resp.get("has_more"))}

    def _tool_list_folder(self, **params: Any) -> dict[str, Any]:
        cursor = optional_str(params, "cursor", max_len=4000)
        path = _path_arg(params, "path", root_ok=True)
        limit = bounded_int(params, "limit", default=100, low=1, high=500)
        resp = self._tool_call(
            lambda token: _dropbox_api_list_folder(
                token, path=path, cursor=cursor, recursive=False, limit=limit
            )
        )
        entries = [
            _entry_summary(entry)
            for entry in resp.get("entries") or []
            if isinstance(entry, Mapping) and entry.get(".tag") in ("file", "folder")
        ]
        return {
            "entries": entries,
            "cursor": resp.get("cursor") if resp.get("has_more") else None,
        }

    def _tool_read_file(self, **params: Any) -> str:
        path = _path_arg(params, "path", root_ok=False)
        max_chars = bounded_int(
            params, "max_chars", default=15_000, low=500, high=19_000
        )
        text = self._tool_call(
            lambda token: _dropbox_api_download(
                token, path, max_bytes=_MAX_TOOL_READ_BYTES
            )
        )
        if "\x00" in text:
            raise ConnectorToolError(f"{path} is not a text file.")
        if len(text) > max_chars:
            text = text[:max_chars] + "\n\n[Truncated: the file is longer.]"
        return f"Path: {path}\n\n{text}"

    def _tool_upload_text(self, **params: Any) -> dict[str, Any]:
        path = _write_path_arg(params, "path", folder=False)
        content = params.get("content")
        if not isinstance(content, str):
            raise ConnectorToolError("'content' must be a string.")
        data = content.encode("utf-8")
        if len(data) > _MAX_TOOL_UPLOAD_BYTES:
            raise ConnectorToolError(
                "'content' is larger than 1 MiB; upload less text at a time."
            )
        overwrite = optional_bool(params, "overwrite", default=False)
        meta = self._tool_write_call(
            lambda token: _dropbox_api_upload(token, path, data, overwrite=overwrite)
        )
        saved = meta.get("path_display") or path
        result = _entry_summary({".tag": "file", **meta, "path_display": saved})
        if isinstance(saved, str) and saved.lower() != path.lower():
            result["note"] = f"{path} was taken, so Dropbox saved it as {saved}."
        return result

    def _tool_create_folder(self, **params: Any) -> dict[str, Any]:
        path = _write_path_arg(params, "path", folder=True)
        resp = self._tool_write_call(
            lambda token: _dropbox_api_create_folder(token, path)
        )
        meta = resp.get("metadata")
        if not isinstance(meta, Mapping):
            meta = {}
        return _entry_summary(
            {
                ".tag": "folder",
                "name": meta.get("name") or path.rsplit("/", 1)[-1],
                "path_display": meta.get("path_display") or path,
            }
        )

    def agent_tools(self) -> list[BaseTool]:
        """Live tools: search, list a folder and read a text file (reads);
        upload a text file and create a folder (writes).

        The writes need ``files.content.write``. No tool deletes, moves or
        shares a file, and an upload replaces a file only when asked to.
        """

        def tool(
            name: str,
            description: str,
            handler: Any,
            parameters: Any,
            *,
            writes: bool = False,
        ) -> Any:
            return ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name=name,
                description=description,
                handler=handler,
                parameters=parameters,
                writes=writes,
            )

        path_description = "Dropbox path such as '/Notes/todo.md', or an 'id:'."
        return [
            tool(
                "dropbox_search",
                "Search Dropbox for files and folders by name or text.",
                self._tool_search,
                {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "What to find."},
                        "path": {
                            "type": "string",
                            "description": "Only below this folder (default all).",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum results (default 20, max 100).",
                        },
                    },
                    "required": ["query"],
                },
            ),
            tool(
                "dropbox_list_folder",
                "List the files and folders in a Dropbox folder.",
                self._tool_list_folder,
                {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Folder path; empty for the top level.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum entries (default 100, max 500).",
                        },
                        "cursor": {
                            "type": "string",
                            "description": "cursor from an earlier call, for more.",
                        },
                    },
                },
            ),
            tool(
                "dropbox_read_file",
                "Read a text file from Dropbox (the first 1 MB at most).",
                self._tool_read_file,
                {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": path_description},
                        "max_chars": {
                            "type": "integer",
                            "description": "Maximum characters (default 15000).",
                        },
                    },
                    "required": ["path"],
                },
            ),
            tool(
                "dropbox_upload_text",
                "Save text as a file in Dropbox (1 MiB at most). When the name "
                "is taken Dropbox adds a number, unless overwrite is true.",
                self._tool_upload_text,
                {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Full path such as '/Notes/todo.md'.",
                        },
                        "content": {"type": "string", "description": "The text."},
                        "overwrite": {
                            "type": "boolean",
                            "description": "Replace an existing file (default false).",
                        },
                    },
                    "required": ["path", "content"],
                },
                writes=True,
            ),
            tool(
                "dropbox_create_folder",
                "Create a folder in Dropbox.",
                self._tool_create_folder,
                {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Full path such as '/Notes/Ideas'.",
                        },
                    },
                    "required": ["path"],
                },
                writes=True,
            ),
        ]
