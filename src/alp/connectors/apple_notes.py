"""Apple Notes connector — reads directly from the macOS Notes SQLite database.

No API calls, no OAuth.  The connector opens
``~/Library/Group Containers/group.com.apple.notes/NoteStore.sqlite``
in read-only mode and yields one :class:`Document` per note.

Requires **Full Disk Access** granted to the terminal / app in
System Settings → Privacy & Security → Full Disk Access. The
``apple_notes_create`` tool adds notes through Notes.app scripting (JXA) and
needs the Automation permission for Notes.

Timestamp notes
---------------
Modern Notes schemas store note modification timestamps in
``ZMODIFICATIONDATE1``; older schemas use ``ZMODIFICATIONDATE``. Both are
seconds since the Apple epoch of 2001-01-01 00:00:00 UTC. Conversion formula::

    dt = datetime(2001, 1, 1, tzinfo=utc) + timedelta(seconds=ZMODIFICATIONDATE)

Content extraction
------------------
The ``ZDATA`` column in ``ZICNOTEDATA`` contains gzip-compressed protobuf
(``com.apple.notes.ICNote``).  Plain text is obtained by decompressing the
bytes, decoding to UTF-8, and stripping protobuf control bytes.
"""

from __future__ import annotations

import gzip
import html
import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from alp.connectors import _apple, _local_access
from alp.connectors._read_items import items_cursor, read_items
from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.core.registry import ConnectorRegistry

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_DB_PATH = (
    Path.home()
    / "Library"
    / "Group Containers"
    / "group.com.apple.notes"
    / "NoteStore.sqlite"
)

# Apple epoch: 2001-01-01 00:00:00 UTC
_APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=UTC)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _apple_ts_to_datetime(apple_seconds: float) -> datetime:
    """Convert an Apple seconds timestamp to a UTC :class:`datetime`.

    Parameters
    ----------
    apple_seconds:
        Seconds since 2001-01-01 00:00:00 UTC.

    Returns
    -------
    datetime
        UTC-aware datetime.
    """
    return _APPLE_EPOCH + timedelta(seconds=apple_seconds)


def _extract_text_from_zdata(zdata: bytes) -> str:
    """Decompress gzip bytes and extract plain text from the protobuf payload.

    Parameters
    ----------
    zdata:
        Raw bytes from the ``ZDATA`` column — gzip-compressed protobuf
        (``com.apple.notes.ICNote``).

    Returns
    -------
    str
        Plain text with protobuf control bytes stripped.  Returns an empty
        string if decompression fails.
    """
    try:
        raw = gzip.decompress(zdata)
    except Exception:  # noqa: BLE001
        return ""

    text = raw.decode("utf-8", errors="replace")
    # Strip HTML tags (replace with space to preserve word boundaries)
    text = re.sub(r"<[^>]+>", " ", text)
    # Strip non-printable control bytes and U+FFFD replacement chars that
    # come from the protobuf wire format.
    cleaned = re.sub(r"[\x00-\x09\x0b\x0c\x0e-\x1f\x7f-\x9f\ufffd]+", " ", text)
    # Collapse whitespace runs
    cleaned = re.sub(r" {2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _note_rows(
    conn: sqlite3.Connection, identifier: str | None = None
) -> list[tuple[str, str, float, bytes]]:
    """Return ``(identifier, title, modification date, ZDATA)`` per note.

    Picks the title and modification-date columns the store's schema has.
    With *identifier*, only that note.
    """
    object_columns = {
        row[1]
        for row in conn.execute("PRAGMA table_info(ZICCLOUDSYNCINGOBJECT)").fetchall()
    }

    title_columns = [
        f"n.{column}" for column in ("ZTITLE1", "ZTITLE") if column in object_columns
    ]
    title_expr = f"COALESCE({', '.join(title_columns)}, '')" if title_columns else "''"

    # Modern Apple Notes stores a note's modification timestamp in
    # ZMODIFICATIONDATE1. ZMODIFICATIONDATE is still present in some
    # schemas, but applies to other cloud-sync object types and can be
    # NULL for notes. Treating that NULL as zero makes incremental
    # syncs incorrectly discard newly-created notes as 2001-era data.
    modification_columns = [
        f"n.{column}"
        for column in ("ZMODIFICATIONDATE1", "ZMODIFICATIONDATE")
        if column in object_columns
    ]
    modification_expr = (
        f"COALESCE({', '.join(modification_columns)}, 0)"
        if modification_columns
        else "0"
    )
    where = "WHERE n.ZIDENTIFIER = ? " if identifier is not None else ""
    return conn.execute(
        "SELECT n.ZIDENTIFIER, "
        f"  {title_expr} AS title, "
        f"  {modification_expr} AS modification_date, d.ZDATA "
        "FROM ZICCLOUDSYNCINGOBJECT n "
        "JOIN ZICNOTEDATA d ON d.ZNOTE = n.Z_PK "
        f"{where}"
        "ORDER BY modification_date ASC",
        (identifier,) if identifier is not None else (),
    ).fetchall()


def _note_html(title: str, body: str) -> str:
    """Return the HTML body Notes stores for a note: a heading, then lines."""
    lines = [f"<div><h1>{html.escape(title)}</h1></div>"]
    for line in body.splitlines():
        lines.append(
            f"<div>{html.escape(line)}</div>" if line.strip() else "<div><br></div>"
        )
    return "".join(lines)


# Notes' scripting dictionary (sdef /System/Applications/Notes.app): the
# application has ``folder`` elements and a ``default account`` whose
# ``default folder`` takes new notes; ``note`` has a writable HTML ``body``,
# whose first line becomes the title. Values arrive as JSON in argv[0].
_JS_CREATE_NOTE = r"""
function run(argv) {
  var p = JSON.parse(argv[0]);
  var N = Application("Notes");
  var folder;
  if (p.folder) {
    var hits = N.folders.whose({name: p.folder})();
    if (!hits.length) {
      throw new Error("ALP:No Notes folder is named " + JSON.stringify(p.folder) + ".");
    }
    folder = hits[0];
  } else {
    folder = N.defaultAccount().defaultFolder();
  }
  var note = N.Note({body: p.html});
  folder.notes.push(note);
  return JSON.stringify({title: note.name(), folder: folder.name()});
}
"""

ALL_SCRIPTS = {"create_note": _JS_CREATE_NOTE}


def _notes_api(
    action: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = _apple.TOOL_TIMEOUT,
) -> Any:
    """Run the Notes script for *action* (patched in tests)."""
    return _apple.run_jxa(ALL_SCRIPTS[action], payload, app="Notes", timeout=timeout)


# ---------------------------------------------------------------------------
# AppleNotesConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("apple_notes")
class AppleNotesConnector(BaseConnector):
    """Connector that reads notes from the macOS Notes SQLite database.

    Parameters
    ----------
    db_path:
        Path to ``NoteStore.sqlite``.  Defaults to
        ``~/Library/Group Containers/group.com.apple.notes/NoteStore.sqlite``.
    """

    connector_id = "apple_notes"
    display_name = "Apple Notes"
    auth_type = "local"
    cursor_expires = False

    def __init__(self, db_path: str = "") -> None:
        self._db_path: Path = Path(db_path) if db_path else _DEFAULT_DB_PATH
        self._items_synced: int = 0
        self._items_total: int = 0
        self._last_sync: datetime | None = None

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """True once the user connected Notes and NoteStore.sqlite exists."""
        return _local_access.granted(self.connector_id) and _apple.present(
            self._db_path
        )

    def disconnect(self) -> None:
        """Forget the opt-in; macOS keeps Full Disk Access and Automation."""
        _local_access.revoke(self.connector_id)

    def local_setup_problem(self) -> str | None:
        return _apple.store_problem(self.display_name, self._db_path, app="Notes")

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Read notes from NoteStore.sqlite and yield one :class:`Document` each.

        Parameters
        ----------
        since:
            If provided without a *cursor*, skip notes whose modification time
            is before this datetime.
        cursor:
            The notes earlier syncs read, with their modification times. Every
            note that is new or changed since then is read: iCloud can deliver
            a note long after it was edited on another device.

        Yields
        ------
        Document
            One document per note, with gzip-decompressed plain-text content.
        """
        conn = _apple.open_readonly(self._db_path, app="Notes")
        read = read_items(cursor)
        since_utc = to_utc(since) if since is not None else None

        try:
            rows = _note_rows(conn)

            self._items_total = len(rows)
            synced = 0

            for row in rows:
                identifier: str = row[0] or ""
                title: str = row[1] or ""
                mod_date: float = row[2] or 0.0
                zdata: bytes = row[3] or b""

                timestamp = _apple_ts_to_datetime(mod_date)

                if cursor is not None:
                    if read.get(identifier) == mod_date:
                        continue
                elif since_utc is not None and timestamp < since_utc:
                    continue

                content = _extract_text_from_zdata(zdata)

                doc = Document(
                    doc_id=f"apple_notes:{identifier}",
                    source="apple_notes",
                    doc_type="note",
                    content=content,
                    title=title,
                    timestamp=timestamp,
                )
                synced += 1
                yield doc
                if content:  # Else the text may still be on its way.
                    read[identifier] = mod_date

            self._last_cursor = items_cursor(read)
            self._items_synced = synced
            self._last_sync = datetime.now(tz=UTC)

        finally:
            conn.close()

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
    # Agent tools
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[Any]:
        tool = _apple.connector_tool
        schema = _apple.schema
        return [
            tool(
                self,
                "apple_notes_search",
                "Search Apple Notes by words in the title or text, newest first.",
                self._tool_search,
                schema(
                    {
                        "query": {"type": "string", "description": "What to look for."},
                        "max_results": {
                            "type": "integer",
                            "description": "Maximum results (default 20, at most 100).",
                        },
                    },
                    ("query",),
                ),
            ),
            tool(
                self,
                "apple_notes_read",
                "Read the full text of a note by the id apple_notes_search returned.",
                self._tool_read,
                schema(
                    {"note_id": {"type": "string", "description": "Note id."}},
                    ("note_id",),
                ),
            ),
            tool(
                self,
                "apple_notes_create",
                "Create a note in Apple Notes.",
                self._tool_create,
                schema(
                    {
                        "title": {"type": "string", "description": "Title."},
                        "body": {"type": "string", "description": "Plain text."},
                        "folder": {
                            "type": "string",
                            "description": "Folder name (default: the default folder).",
                        },
                    },
                    ("title",),
                ),
                writes=True,
            ),
        ]

    def _tool_search(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        query = at.require_str(params, "query", max_len=500)
        limit = at.bounded_int(params, "max_results", default=20, low=1, high=100)
        words = query.casefold().split()
        conn = _apple.open_readonly(self._db_path, app="Notes")
        try:
            rows = _note_rows(conn)
        finally:
            conn.close()
        matches: list[dict[str, Any]] = []
        for identifier, title, modified, zdata in reversed(rows):
            text = _extract_text_from_zdata(zdata or b"")
            haystack = f"{title or ''}\n{text}".casefold()
            if not all(word in haystack for word in words):
                continue
            position = text.casefold().find(words[0]) if words else -1
            start = max(0, position - 80)
            matches.append(
                {
                    "note_id": identifier,
                    "title": title or "",
                    "modified": _apple.local_iso(_apple_ts_to_datetime(modified or 0)),
                    "snippet": text[start : start + 240],
                }
            )
            if len(matches) >= limit:
                break
        return {"notes": matches}

    def _tool_read(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        note_id = at.require_str(params, "note_id", max_len=200)
        conn = _apple.open_readonly(self._db_path, app="Notes")
        try:
            rows = _note_rows(conn, note_id)
        finally:
            conn.close()
        if not rows:
            raise _apple.tool_error("No note has that id. Use apple_notes_search.")
        identifier, title, modified, zdata = rows[0]
        return {
            "note_id": identifier,
            "title": title or "",
            "modified": _apple.local_iso(_apple_ts_to_datetime(modified or 0)),
            "text": _extract_text_from_zdata(zdata or b""),
        }

    def _tool_create(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        title = at.require_str(params, "title", max_len=500)
        body = params.get("body") or ""
        if not isinstance(body, str) or len(body) > 100_000:
            raise _apple.tool_error("'body' must be text of at most 100000 characters.")
        payload: dict[str, Any] = {"html": _note_html(title, body)}
        folder = at.optional_str(params, "folder", max_len=500)
        if folder:
            payload["folder"] = folder
        return _notes_api("create_note", payload) or {}
