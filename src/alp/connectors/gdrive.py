"""Google Drive connector: file sync through Google's Drive MCP server.

The connector talks to ``drivemcp.googleapis.com`` (see
:mod:`alp.connectors.google_mcp`) with the shared Google OAuth token:

- ``search_files`` lists the files that are not trashed and not folders,
  newest change first, 100 a page. After the first sync only files modified
  since the last one are listed (``modifiedTime > '<since>'``).
- ``read_file_content`` returns the text of each file Google can read: Google
  Docs, Sheets and Slides, PDF, Word, Excel, PowerPoint, OpenDocument,
  PNG and JPEG images, text files and videos with a transcript.

Every file becomes one ``document``, ``gdrive:<file id>``. A file whose
format Google cannot turn into text is indexed by its title, type and owner.
Agents get the server's own tools (``gdrive_<tool>``, see
:func:`~alp.connectors.google_mcp.google_agent_tools`).
All MCP calls go through :func:`_drive_mcp`, which tests replace.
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

_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "gdrive.json")
_FILES_PER_PAGE = 100
_BASE_QUERY = "trashed = false and mimeType != 'application/vnd.google-apps.folder'"

# The MIME types read_file_content turns into text, as its tool description
# lists them (text/* and video/* are matched by prefix).
_READABLE_TYPES = frozenset(
    {
        "application/vnd.google-apps.document",
        "application/vnd.google-apps.presentation",
        "application/vnd.google-apps.spreadsheet",
        "application/pdf",
        "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.oasis.opendocument.spreadsheet",
        "application/vnd.oasis.opendocument.presentation",
        "application/vnd.oasis.opendocument.text",
        "application/x-vnd.oasis.opendocument.text",
        "image/png",
        "image/jpeg",
        "image/jpg",
    }
)
_READABLE_PREFIXES = ("text/", "video/")


def _drive_mcp(credentials_path: str) -> GoogleMcpSession:
    """Open a session with Google's Drive MCP server."""
    return GoogleMcpSession(
        "drive", credentials_path=credentials_path, display_name="Google Drive"
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _search_query(since: datetime | None) -> str:
    """The ``search_files`` query: live files, no folders, changed since *since*."""
    if since is None:
        return _BASE_QUERY
    stamp = to_utc(since).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"{_BASE_QUERY} and modifiedTime > '{stamp}'"


def _readable(mime_type: str) -> bool:
    return mime_type in _READABLE_TYPES or mime_type.startswith(_READABLE_PREFIXES)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _modified(file_meta: Mapping[str, Any]) -> datetime | None:
    raw = _text(file_meta.get("modifiedTime"))
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _metadata_text(title: str, mime_type: str, owner: str) -> str:
    """What is indexed for a file whose content Google cannot read as text."""
    lines = [f"Title: {title or '(untitled)'}", f"Type: {mime_type or 'unknown'}"]
    if owner:
        lines.append(f"Owner: {owner}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# GDriveConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("gdrive")
class GDriveConnector(BaseConnector):
    """Sync Google Drive files through Google's Drive MCP server.

    Parameters
    ----------
    credentials_path:
        The Google OAuth token file. Defaults to
        ``<config dir>/connectors/gdrive.json``.
    """

    connector_id = "gdrive"
    display_name = "Google Drive"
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
        """Return the Google consent URL for every Google connector's scopes.

        One consent covers every Google connector, so the URL asks for the
        shared scope list (``GOOGLE_ALL_SCOPES``).
        """
        return google_auth_url(self._credentials_path)

    def handle_callback(self, code: str) -> None:
        """Exchange a Google authorization code for tokens and save them.

        The code must come from a consent page that redirected to the CLI
        callback (``http://127.0.0.1:8789/callback``); see
        :func:`~alp.connectors.google_auth.exchange_google_code`. The connector
        never opens a browser or runs its own callback server: that cannot
        complete inside the bundled desktop app (issue #512).
        """
        exchange_google_code(self.connector_id, code, self._credentials_path)

    def agent_tools(self) -> list[BaseTool]:
        """The Drive MCP server's tools (``gdrive_<tool>``) while connected."""
        if not self.is_connected():
            return []
        return google_agent_tools(
            "drive",
            credentials_path=self._credentials_path,
            connector_id=self.connector_id,
            connector_name=self.display_name,
            session_factory=lambda path: _drive_mcp(path),
        )

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Yield one ``document`` per Drive file.

        Parameters
        ----------
        since:
            Only files modified after this time. Naive values are local time.
        cursor:
            A ``search_files`` page token from an interrupted sync with the
            same *since*.
        """
        query = _search_query(since)
        page_token = cursor
        synced = 0
        skipped = 0

        with _drive_mcp(self._credentials_path) as drive:
            while True:
                arguments: dict[str, Any] = {
                    "query": query,
                    "pageSize": _FILES_PER_PAGE,
                    "orderBy": "modifiedTime desc",
                    "excludeContentSnippets": True,
                    "includeRichMetadata": True,
                }
                if page_token:
                    arguments["pageToken"] = page_token
                page = drive.call("search_files", arguments)

                files = page.get("files")
                for file_meta in files if isinstance(files, list) else []:
                    if not isinstance(file_meta, dict):
                        continue
                    try:
                        doc = self._document(drive, file_meta)
                    except GoogleMcpToolError as exc:
                        # One file Google cannot read must not stop the sync.
                        # Nothing is indexed in its place, so text indexed
                        # earlier stays; a later change to the file retries it.
                        skipped += 1
                        logger.warning("Google Drive: skipped a file: %s", exc)
                        continue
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

        if skipped:
            logger.warning("Google Drive: %d file(s) could not be read", skipped)
        self._items_synced = synced
        self._last_sync = datetime.now(UTC)

    @staticmethod
    def _document(
        drive: GoogleMcpSession, file_meta: Mapping[str, Any]
    ) -> Document | None:
        file_id = _text(file_meta.get("id"))
        if not file_id:
            return None
        title = _text(file_meta.get("title"))
        mime_type = _text(file_meta.get("mimeType"))
        owner = _text(file_meta.get("owner"))
        author = _text(file_meta.get("ownerName")) or owner
        view_url = _text(file_meta.get("viewUrl"))

        content = ""
        if _readable(mime_type):
            read = drive.call("read_file_content", {"fileId": file_id})
            if read.get("textFormattingNotSupported") is not True:
                content = _text(read.get("fileContent"))
        if not content:
            content = _metadata_text(title, mime_type, author)

        modified = _modified(file_meta)
        return Document(
            doc_id=f"gdrive:{file_id}",
            source="gdrive",
            source_id=file_id,
            doc_type="document",
            content=content,
            title=title,
            author=author,
            timestamp=modified or datetime.now(UTC),
            url=view_url if view_url.startswith("https://") else None,
            metadata={
                "file_id": file_id,
                "mime_type": mime_type,
                "owner": owner,
                "modified_time": modified.isoformat() if modified else "",
            },
        )

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            last_sync=self._last_sync,
            cursor=self._last_cursor,
        )
