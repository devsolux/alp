"""iMessage connector — reads directly from the macOS Messages SQLite database.

No API calls, no OAuth.  The connector opens ``~/Library/Messages/chat.db``
in read-only mode and yields one :class:`Document` per message with text.
Recent macOS versions often leave ``message.text`` NULL and keep the text in
``attributedBody`` (an ``NSAttributedString`` in Apple's typedstream
format); the connector reads it from there when the column exists.

The agent tools search messages and read a conversation. Nothing here sends
a message.

Requires **Full Disk Access** granted to the terminal / app in
System Settings → Privacy & Security → Full Disk Access.

Timestamp notes
---------------
The iMessage database stores timestamps as nanoseconds since the Apple
epoch of 2001-01-01 00:00:00 UTC.  Conversion formula::

    dt = datetime(2001, 1, 1, tzinfo=utc) + timedelta(seconds=apple_ns / 1_000_000_000)
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from alp.connectors import _apple, _local_access
from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.core.registry import ConnectorRegistry

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_DB_PATH = Path.home() / "Library" / "Messages" / "chat.db"

# Apple epoch: 2001-01-01 00:00:00 UTC
_APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Timestamp helper
# ---------------------------------------------------------------------------


def _apple_ts_to_datetime(apple_ns: int) -> datetime:
    """Convert an Apple nanosecond timestamp to a UTC :class:`datetime`.

    Parameters
    ----------
    apple_ns:
        Nanoseconds since 2001-01-01 00:00:00 UTC.

    Returns
    -------
    datetime
        UTC-aware datetime.
    """
    seconds = apple_ns / 1_000_000_000
    return _APPLE_EPOCH + timedelta(seconds=seconds)


def _to_apple_ns(value: datetime) -> int:
    """Nanoseconds since the Apple epoch; a naive *value* is local time."""
    return int((to_utc(value) - _APPLE_EPOCH).total_seconds() * 1_000_000_000)


def _attributed_body_text(blob: bytes | None) -> str:
    """Return the text of a typedstream ``NSAttributedString`` blob.

    The string's bytes follow the first ``NSString`` class name: a ``+``
    type tag, then the UTF-8 length (one byte up to 0x7F; 0x81 and a
    little-endian uint16; 0x82 and a uint32), then the bytes. Anything else
    gives ``""``.
    """
    if not blob:
        return ""
    data = bytes(blob)
    marker = data.find(b"NSString")
    if marker < 0:
        return ""
    tag = data.find(b"+", marker + 8, marker + 24)
    if tag < 0 or tag + 1 >= len(data):
        return ""
    position = tag + 1
    first = data[position]
    if first == 0x81:
        length = int.from_bytes(data[position + 1 : position + 3], "little")
        position += 3
    elif first == 0x82:
        length = int.from_bytes(data[position + 1 : position + 5], "little")
        position += 5
    elif first < 0x80:
        length = first
        position += 1
    else:
        return ""
    raw = data[position : position + length]
    if len(raw) != length:
        return ""
    return raw.decode("utf-8", errors="replace")


def _message_columns(conn: sqlite3.Connection) -> set[str]:
    return {row[1] for row in conn.execute("PRAGMA table_info(message)").fetchall()}


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _contact_patterns(contact: str) -> list[str]:
    """LIKE patterns for a phone number, address or chat name as typed."""
    patterns = [_like(contact)]
    digits = re.sub(r"\D", "", contact)
    if len(digits) >= 7:
        patterns.append(f"%{digits[-9:]}%")
    return patterns


# ---------------------------------------------------------------------------
# IMessageConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("imessage")
class IMessageConnector(BaseConnector):
    """Connector that reads messages from the macOS Messages SQLite database.

    Parameters
    ----------
    db_path:
        Path to ``chat.db``.  Defaults to
        ``~/Library/Messages/chat.db``.
    """

    connector_id = "imessage"
    display_name = "iMessage"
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
        """True once the user connected iMessage and chat.db exists."""
        return _local_access.granted(self.connector_id) and _apple.present(
            self._db_path
        )

    def disconnect(self) -> None:
        """Forget the opt-in; macOS keeps Full Disk Access."""
        _local_access.revoke(self.connector_id)

    def local_setup_problem(self) -> str | None:
        return _apple.store_problem(self.display_name, self._db_path, app="Messages")

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Read messages from chat.db and yield one :class:`Document` each.

        Parameters
        ----------
        since:
            If provided, skip messages whose timestamp is before this
            datetime.
        cursor:
            The highest ROWID an earlier sync read. Messages added after it
            are read whatever *since* is: a message carries the time it was
            sent, and a Mac that was asleep or offline receives it later.

        Yields
        ------
        Document
            One document per message with non-NULL text.
        """
        conn = _apple.open_readonly(self._db_path, app="Messages")
        since_utc = to_utc(since) if since is not None else None

        try:
            # ------------------------------------------------------------------
            # 1. Build handle_id → identifier map
            # ------------------------------------------------------------------
            handle_map: dict[int, str] = {}
            for row in conn.execute("SELECT ROWID, id FROM handle"):
                handle_map[row[0]] = row[1]

            # ------------------------------------------------------------------
            # 2. Build message_id → chat_id map
            # ------------------------------------------------------------------
            msg_to_chat: dict[int, int] = {}
            for row in conn.execute(
                "SELECT message_id, chat_id FROM chat_message_join"
            ):
                msg_to_chat[row[0]] = row[1]

            # ------------------------------------------------------------------
            # 3. Build chat_id → {identifier, display_name} map
            # ------------------------------------------------------------------
            chat_map: dict[int, tuple[str, str]] = {}
            for row in conn.execute(
                "SELECT ROWID, chat_identifier, display_name FROM chat"
            ):
                chat_id: int = row[0]
                chat_identifier: str = row[1] or ""
                display_name: str = row[2] or chat_identifier
                chat_map[chat_id] = (chat_identifier, display_name)

            # ------------------------------------------------------------------
            # 4. Query messages with text (or an attributedBody to read it from)
            # ------------------------------------------------------------------
            has_body = "attributedBody" in _message_columns(conn)
            body_column = "attributedBody" if has_body else "NULL"
            text_filter = (
                "(text IS NOT NULL OR attributedBody IS NOT NULL)"
                if has_body
                else "text IS NOT NULL"
            )
            date_filter = ""
            filter_values: list[int] = []
            if since_utc is not None:
                date_filter = " AND date >= ?"
                filter_values.append(_to_apple_ns(since_utc))
                if cursor is not None:
                    # An unknown cursor reads every message.
                    last_read = int(cursor) if cursor.isdecimal() else 0
                    date_filter = " AND (date >= ? OR ROWID > ?)"
                    filter_values.append(last_read)
            # ROWIDs only grow (AUTOINCREMENT). Asked before the messages, so
            # one that arrives in between is read again rather than missed.
            newest = conn.execute("SELECT MAX(ROWID) FROM message").fetchone()[0]
            rows = conn.execute(
                f"SELECT ROWID, text, handle_id, date, is_from_me, {body_column} "
                "FROM message "
                f"WHERE {text_filter}{date_filter} "
                "ORDER BY date ASC",
                filter_values,
            ).fetchall()

            self._items_total = len(rows)
            synced = 0

            for row in rows:
                rowid: int = row[0]
                text: str = row[1] or _attributed_body_text(row[5])
                handle_id: int = row[2] or 0
                apple_ts: int = row[3] or 0
                is_from_me: int = row[4] or 0
                if not text.strip():
                    continue

                # Convert timestamp
                timestamp = _apple_ts_to_datetime(apple_ts)

                # Determine author
                if is_from_me:
                    author = "me"
                else:
                    author = handle_map.get(handle_id, "unknown")

                # Determine chat name / title
                chat_id = msg_to_chat.get(rowid)
                chat_identifier = ""
                if chat_id is not None and chat_id in chat_map:
                    chat_identifier, chat_name = chat_map[chat_id]
                else:
                    # Fall back to the handle identifier
                    chat_name = handle_map.get(handle_id, "")

                doc = Document(
                    doc_id=f"imessage:{rowid}",
                    source="imessage",
                    doc_type="message",
                    content=text,
                    title=chat_name,
                    author=author,
                    timestamp=timestamp,
                    thread_id=chat_identifier or None,
                    channel=chat_name or None,
                    source_id=str(rowid),
                )
                synced += 1
                yield doc

            self._last_cursor = str(newest or 0)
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
    # Agent tools (read only: nothing here sends a message)
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[Any]:
        tool = _apple.connector_tool
        schema = _apple.schema
        return [
            tool(
                self,
                "imessage_search",
                "Search iMessage and SMS messages by text, contact and date, "
                "newest first.",
                self._tool_search,
                schema(
                    {
                        "query": {
                            "type": "string",
                            "description": "Text in the message.",
                        },
                        "contact": {
                            "type": "string",
                            "description": "Phone number, email address or chat name.",
                        },
                        "after": {
                            "type": "string",
                            "description": "Sent after this date or time.",
                        },
                        "before": {
                            "type": "string",
                            "description": "Sent before this date or time.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum results (default 30, at most 200).",
                        },
                    }
                ),
            ),
            tool(
                self,
                "imessage_read_conversation",
                "Read the latest messages of a conversation, oldest first.",
                self._tool_read_conversation,
                schema(
                    {
                        "contact": {
                            "type": "string",
                            "description": "Phone number, email address or chat name.",
                        },
                        "before": {
                            "type": "string",
                            "description": "Only messages before this date or time.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "How many (default 50, at most 500).",
                        },
                    },
                    ("contact",),
                ),
            ),
        ]

    @staticmethod
    def _row_text(text: str | None, body: bytes | None) -> str:
        value = text or _attributed_body_text(body)
        return value if len(value) <= 4000 else value[:3999] + "…"

    def _tool_search(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        query = at.optional_str(params, "query", max_len=500)
        contact = at.optional_str(params, "contact", max_len=200)
        if not query and not contact:
            raise _apple.tool_error("Pass 'query', 'contact' or both.")
        after = _apple.parse_when(params, "after")
        before = _apple.parse_when(params, "before")
        limit = at.bounded_int(params, "limit", default=30, low=1, high=200)
        conn = _apple.open_readonly(self._db_path, app="Messages")
        try:
            body = (
                "m.attributedBody"
                if "attributedBody" in _message_columns(conn)
                else "NULL"
            )
            clauses: list[str] = []
            values: list[Any] = []
            if query:
                if body == "NULL":
                    clauses.append("m.text LIKE ? ESCAPE '\\'")
                else:
                    clauses.append(
                        "(m.text LIKE ? ESCAPE '\\' OR "
                        "(m.text IS NULL AND m.attributedBody IS NOT NULL))"
                    )
                values.append(_like(query))
            if contact:
                matches = []
                for pattern in _contact_patterns(contact):
                    matches.append(
                        "h.id LIKE ? ESCAPE '\\' "
                        "OR c.chat_identifier LIKE ? ESCAPE '\\' "
                        "OR c.display_name LIKE ? ESCAPE '\\'"
                    )
                    values.extend([pattern, pattern, pattern])
                clauses.append("(" + " OR ".join(matches) + ")")
            if after is not None:
                clauses.append("m.date >= ?")
                values.append(_to_apple_ns(_apple.day_start(after)))
            if before is not None:
                clauses.append("m.date < ?")
                values.append(_to_apple_ns(_apple.day_start(before)))
            cursor = conn.execute(
                f"SELECT m.ROWID, m.text, {body}, m.date, m.is_from_me, h.id, "
                "c.chat_identifier, c.display_name "
                "FROM message m "
                "LEFT JOIN handle h ON h.ROWID = m.handle_id "
                "LEFT JOIN chat_message_join j ON j.message_id = m.ROWID "
                "LEFT JOIN chat c ON c.ROWID = j.chat_id "
                f"WHERE {' AND '.join(clauses)} "
                "ORDER BY m.date DESC",
                values,
            )
            needle = query.casefold() if query else None
            seen: set[int] = set()
            results: list[dict[str, Any]] = []
            for (
                rowid,
                text,
                blob,
                apple_ns,
                from_me,
                handle,
                chat_id,
                chat_name,
            ) in cursor:
                if rowid in seen:
                    continue
                seen.add(rowid)
                message = self._row_text(text, blob)
                if not message.strip() or (needle and needle not in message.casefold()):
                    continue
                results.append(
                    {
                        "date": _apple.local_iso(_apple_ts_to_datetime(apple_ns or 0)),
                        "from": "me" if from_me else (handle or "unknown"),
                        "chat": chat_name or chat_id or handle or "",
                        "text": message,
                    }
                )
                if len(results) >= limit:
                    break
        finally:
            conn.close()
        return {"messages": results}

    def _tool_read_conversation(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        contact = at.require_str(params, "contact", max_len=200)
        before = _apple.parse_when(params, "before")
        limit = at.bounded_int(params, "limit", default=50, low=1, high=500)
        conn = _apple.open_readonly(self._db_path, app="Messages")
        try:
            chats: list[tuple[int, str, str]] = []
            for pattern in _contact_patterns(contact):
                chats = conn.execute(
                    "SELECT ROWID, chat_identifier, display_name FROM chat "
                    "WHERE chat_identifier LIKE ? ESCAPE '\\' "
                    "OR display_name LIKE ? ESCAPE '\\' LIMIT 5",
                    (pattern, pattern),
                ).fetchall()
                if chats:
                    break
            if not chats:
                raise _apple.tool_error(
                    "No conversation matches that contact. Try imessage_search."
                )
            body = (
                "m.attributedBody"
                if "attributedBody" in _message_columns(conn)
                else "NULL"
            )
            marks = ", ".join("?" for _ in chats)
            values: list[Any] = [chat[0] for chat in chats]
            date_filter = ""
            if before is not None:
                date_filter = " AND m.date < ?"
                values.append(_to_apple_ns(_apple.day_start(before)))
            values.append(limit)
            rows = conn.execute(
                f"SELECT DISTINCT m.ROWID, m.text, {body}, m.date, m.is_from_me, h.id "
                "FROM message m "
                "JOIN chat_message_join j ON j.message_id = m.ROWID "
                "LEFT JOIN handle h ON h.ROWID = m.handle_id "
                f"WHERE j.chat_id IN ({marks}){date_filter} "
                "ORDER BY m.date DESC LIMIT ?",
                values,
            ).fetchall()
        finally:
            conn.close()
        messages = []
        for _rowid, text, blob, apple_ns, from_me, handle in reversed(rows):
            message = self._row_text(text, blob)
            if message.strip():
                messages.append(
                    {
                        "date": _apple.local_iso(_apple_ts_to_datetime(apple_ns or 0)),
                        "from": "me" if from_me else (handle or "unknown"),
                        "text": message,
                    }
                )
        return {
            "chats": [
                {"identifier": identifier, "name": name or identifier}
                for _rowid, identifier, name in chats
            ],
            "messages": messages,
        }
