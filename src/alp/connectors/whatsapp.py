"""WhatsApp chat export connector.

Reads WhatsApp chat history from exported .txt files.  WhatsApp allows
exporting individual chats via *Chat → More → Export Chat* on iOS/Android,
producing plain-text files whose line layout depends on the phone and its
region settings.  Every message starts with a date and time; these are read::

    1/15/24, 10:30 AM - Alice: Hi            Android, 12-hour clock
    15/01/2024, 10:30 - Alice: Hi            Android, 24-hour clock
    15.01.24, 10:30 - Alice: Hi              dotted dates (German, Russian)
    2024-01-15, 10:30 - Alice: Hi            year first
    [15/01/2024, 10:30:00] Alice: Hi         iPhone
    [1/15/24, 10:30:00 AM] Alice: Hi         iPhone, 12-hour clock

iPhone exports add invisible U+200E marks and recent exports put a narrow
no-break space before AM/PM; both are accepted, as are ``a. m.``/``p. m.``.
A line without a date continues the message above it.  Dated lines without a
``Sender:`` are WhatsApp's own notices (encryption notice, "Alice added Bob")
and are skipped.

Dates carry no zone and their day/month order depends on the phone's region,
so the order is chosen once per file (see :func:`_date_order`).

Each .txt file in the configured directory is parsed and yielded as a
single :class:`~alp.connectors._stubs.Document` with ``doc_type``
``"message"`` and one ``[time] Sender: text`` line per message as content.
That time is the one the export shows; the document's ``timestamp`` is UTC,
reading the export's times as this computer's local time.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from alp.connectors._folder_settings import (
    folder_settings_path,
    forget_folder,
    load_folder,
    save_folder,
    validate_folder,
)
from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.agent_tools import (
    ConnectorTool,
    ConnectorToolError,
    bounded_int,
    optional_str,
    require_str,
)
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Export line parsing
# ---------------------------------------------------------------------------

# Invisible direction marks (U+200E on iPhone), embedding and isolate controls
# and a byte-order mark.  They are dropped before a line is matched.
_INVISIBLE_MARKS = dict.fromkeys(
    [0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A), 0xFEFF]
)

# The date and time that start a message, in any of the layouts listed in the
# module docstring.  ``\s`` also matches the no-break spaces newer exports put
# before AM/PM.  ``body`` is the rest of the line: ``Sender: text`` or a notice.
_HEADER_RE = re.compile(
    r"^(?P<bracket>\[)?"
    r"(?P<stamp>"
    r"(?P<d1>\d{1,4})(?P<sep>[./-])(?P<d2>\d{1,2})(?P=sep)(?P<d3>\d{1,4})"
    r",?\s+"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2}))?"
    r"(?:\s*(?P<meridiem>[AaPp])\.?\s*[Mm]\.?)?"
    r")"
    r"(?(bracket)\]|\s+[-\u2013])"
    r"\s*(?P<body>.*)$"
)

# ``Sender: text``.  The colon must be followed by whitespace (or end the
# line), so a notice such as "Alice changed the time to 10:30" has no sender.
_SENDER_RE = re.compile(r"^(?P<sender>[^:]+):(?:\s+|$)(?P<text>.*)$")

_DateOrder = Literal["ymd", "dmy", "mdy"]


@dataclass(slots=True)
class _Message:
    """One message of an export, with its continuation lines joined.

    ``wall_time`` is the date and time as the export writes them (the phone's
    clock, no zone); ``stamp`` is the written text, kept for a message whose
    date or time is impossible.
    """

    wall_time: datetime | None
    stamp: str
    sender: str
    text: str

    @property
    def timestamp(self) -> datetime | None:
        """``wall_time`` in UTC, read as this computer's local time.

        Exports carry no zone; the computer's is the best guess for the
        phone's.
        """
        return to_utc(self.wall_time) if self.wall_time is not None else None


def _header_date(header: re.Match[str], order: _DateOrder) -> date | None:
    """Read the date of *header* in *order*, or ``None`` if it is not a date."""
    first, second, third = (int(header[group]) for group in ("d1", "d2", "d3"))
    if order == "ymd":
        year, month, day = first, second, third
    elif order == "dmy":
        day, month, year = first, second, third
    else:
        month, day, year = first, second, third
    if year < 100:  # WhatsApp dates from 2009 on: "24" is 2024.
        year += 2000
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _header_wall_time(header: re.Match[str], order: _DateOrder) -> datetime | None:
    """Return the naive date and time *header* writes, or ``None`` if invalid."""
    day = _header_date(header, order)
    if day is None:
        return None
    hour = int(header["hour"])
    meridiem = header["meridiem"]
    if meridiem:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if meridiem in "Pp" else 0)
    try:
        wall_clock = time(hour, int(header["minute"]), int(header["second"] or 0))
    except ValueError:
        return None
    return datetime.combine(day, wall_clock)


def _date_inversions(headers: list[re.Match[str]], order: _DateOrder) -> int:
    """Count the messages dated before the one above them when read in *order*."""
    inversions = 0
    previous: date | None = None
    for header in headers:
        day = _header_date(header, order)
        if day is None:
            continue
        if previous is not None and day < previous:
            inversions += 1
        previous = day
    return inversions


def _date_order(headers: list[re.Match[str]]) -> _DateOrder:
    """Choose how every date in one export file is read.

    Phones write the date in their region's order, so the whole file is read
    one way:

    1. A four-digit first number is a year: year, month, day.
    2. A first number above 12 means day first; a second number above 12
       means month first.
    3. When neither settles it (no day above 12), the order that keeps the
       messages in date order wins.  Exports are written oldest first.
    4. If both orders do that, a file with slashes and a 12-hour clock
       (``1/5/24, 10:30 AM``, the US layout) is read month first, and every
       other file day first.
    """
    if any(len(header["d1"]) == 4 for header in headers):
        return "ymd"
    day_first = any(int(header["d1"]) > 12 for header in headers)
    month_first = any(int(header["d2"]) > 12 for header in headers)
    if day_first != month_first:
        return "dmy" if day_first else "mdy"
    dmy = _date_inversions(headers, "dmy")
    mdy = _date_inversions(headers, "mdy")
    if dmy != mdy:
        return "dmy" if dmy < mdy else "mdy"
    us_layout = bool(headers) and headers[0]["sep"] == "/"
    if us_layout and any(header["meridiem"] for header in headers):
        return "mdy"
    return "dmy"


def _parse_messages(raw: str) -> list[_Message]:
    """Split the text of one export file into messages.

    A line that does not start with a date continues the message above it
    and is joined to it with a space, so every part of a message stays on
    its sender's line.  Dated notices without a sender are skipped and end
    the message above them.
    """
    entries: list[tuple[re.Match[str], list[str]]] = []
    for raw_line in raw.splitlines():
        line = raw_line.translate(_INVISIBLE_MARKS).strip()
        header = _HEADER_RE.match(line)
        if header is not None:
            entries.append((header, [header["body"]]))
        elif entries and line:
            entries[-1][1].append(line)

    order = _date_order([header for header, _ in entries])
    messages: list[_Message] = []
    for header, parts in entries:
        sender_match = _SENDER_RE.match(parts[0])
        if sender_match is None:
            continue  # A notice such as "Messages … are end-to-end encrypted".
        text = " ".join([sender_match["text"], *parts[1:]]).strip()
        wall_time = _header_wall_time(header, order)
        if wall_time is None:
            logger.debug("Could not parse WhatsApp timestamp: %r", header["stamp"])
        messages.append(
            _Message(
                wall_time=wall_time,
                stamp=" ".join(header["stamp"].split()),
                # "~ Bob" is how exports name someone not in your contacts.
                sender=" ".join(sender_match["sender"].removeprefix("~").split()),
                text=text,
            )
        )
    return messages


def _read_exports(cursor: str | None) -> dict[str, Any]:
    """The exports *cursor* lists as read: file name to ``[size, mtime_ns]``."""
    try:
        data = json.loads(cursor) if cursor else {}
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _message_json(message: _Message) -> dict[str, str]:
    """A message for a tool result, with the time the export shows."""
    return {
        "time": (
            message.wall_time.strftime("%Y-%m-%d %H:%M")
            if message.wall_time
            else message.stamp
        ),
        "sender": message.sender,
        "text": message.text,
    }


def _date_param(params: Mapping[str, Any], key: str) -> date | None:
    value = optional_str(params, key, max_len=40)
    if value is None:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        raise ConnectorToolError(f"'{key}' must be a date like 2026-01-31.") from None


# ---------------------------------------------------------------------------
# WhatsAppConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("whatsapp")
class WhatsAppConnector(BaseConnector):
    """Read WhatsApp message history from exported .txt files.

    WhatsApp allows exporting individual chats as plain-text files via
    *Chat → More → Export Chat*.  Point this connector at the directory
    containing those files (one file per chat) and it will parse each file
    into a :class:`~alp.connectors._stubs.Document`.

    Parameters
    ----------
    export_path:
        Path to the directory containing WhatsApp export .txt files.
        If empty, the folder saved by :meth:`set_path` is used; with none
        saved, no documents are yielded.
    settings_path:
        Where :meth:`set_path` saves the folder.  Defaults to
        ``<config dir>/connectors/whatsapp.json``.
    """

    connector_id = "whatsapp"
    display_name = "WhatsApp"
    auth_type = "filesystem"

    def __init__(self, export_path: str = "", *, settings_path: str = "") -> None:
        self._settings_path = (
            Path(settings_path)
            if settings_path
            else folder_settings_path(self.connector_id)
        )
        folder = export_path or load_folder(self._settings_path)
        # ``None`` when unset: ``Path("")`` would be the working directory.
        self._export_path: Path | None = Path(folder) if folder else None
        self._items_synced: int = 0
        self._items_total: int = 0
        self._last_sync: datetime | None = None

    def set_path(self, path: str) -> None:
        """Read the chat exports in *path* from now on, and save it for later runs.

        Raises :class:`ValueError` when *path* is not an existing absolute
        folder, contains ``..`` or holds no ``.txt`` export; nothing is saved
        then.
        """
        folder = validate_folder(path)
        if not any(folder.glob("*.txt")):
            raise ValueError(
                "No WhatsApp chat exports (.txt files) were found in this folder"
            )
        save_folder(self._settings_path, folder)
        self._export_path = folder

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """Return ``True`` if the export directory exists and contains .txt files."""
        if self._export_path is None or not self._export_path.is_dir():
            return False
        return any(self._export_path.glob("*.txt"))

    def disconnect(self) -> None:
        """Forget the export folder, including the saved one."""
        self._export_path = None
        forget_folder(self._settings_path)

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Parse WhatsApp export files and yield one Document per chat file.

        Parameters
        ----------
        since:
            If provided without a *cursor*, skip files (chats) whose most
            recent message is before this datetime.  A file is included if
            *any* of its messages are on or after *since*.
        cursor:
            The exports an earlier sync read, as :meth:`sync_status` reports
            them.  Every export that is new or changed since then is read,
            however old its messages are: a chat can be exported, or copied
            here with its old file date, long after its last message.
            Unchanged exports are not opened.

        Yields
        ------
        Document
            One document per .txt export file.  The document content is the
            full parsed text of the chat with timestamp and sender prefixes.
            Participants are extracted from the set of senders found.
        """
        read = _read_exports(cursor)
        self._last_cursor = json.dumps(read)
        if self._export_path is None or not self._export_path.is_dir():
            return

        txt_files = sorted(self._export_path.glob("*.txt"))
        self._items_total = len(txt_files)
        synced = 0

        # A naive ``since`` (the digest's) is local time, like the exports.
        since_utc = to_utc(since) if since is not None and cursor is None else None

        for txt_file in txt_files:
            try:
                stat = txt_file.stat()
            except OSError:
                logger.warning("Could not read WhatsApp export file: %s", txt_file)
                continue
            version = [stat.st_size, stat.st_mtime_ns]
            if read.get(txt_file.name) == version:
                continue
            doc = self._parse_export_file(txt_file, since=since_utc)
            if doc is not None:
                synced += 1
                yield doc
                read[txt_file.name] = version
                self._last_cursor = json.dumps(read)

        self._items_synced = synced
        self._last_sync = datetime.now(tz=UTC)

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
    # Agent tools (read only: the exports are files on this computer)
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[BaseTool]:
        """Search and read the chat exports. No file is read here."""

        def tool(
            name: str,
            description: str,
            handler: Any,
            properties: dict[str, Any] | None = None,
            required: tuple[str, ...] = (),
        ) -> ConnectorTool:
            parameters: dict[str, Any] = {
                "type": "object",
                "properties": properties or {},
                "additionalProperties": False,
            }
            if required:
                parameters["required"] = list(required)
            return ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name=name,
                description=description,
                handler=handler,
                parameters=parameters,
            )

        chat = {
            "type": "string",
            "description": (
                "Chat name as whatsapp_list_chats returns it (the export file "
                "name without .txt); a unique part of it is enough."
            ),
        }
        return [
            tool(
                "whatsapp_list_chats",
                "List the exported WhatsApp chats with their message counts, "
                "participants and first and last message times.",
                self._tool_list_chats,
            ),
            tool(
                "whatsapp_search_messages",
                "Search the exported WhatsApp messages for text (case-insensitive), "
                "newest first, optionally in one chat, from one sender or "
                "between dates. Times are as the export shows them.",
                self._tool_search_messages,
                {
                    "query": {"type": "string", "description": "Text to find."},
                    "chat": chat,
                    "sender": {
                        "type": "string",
                        "description": "Only messages whose sender name contains this.",
                    },
                    "since": {
                        "type": "string",
                        "description": "On or after this date (YYYY-MM-DD).",
                    },
                    "until": {
                        "type": "string",
                        "description": "On or before this date (YYYY-MM-DD).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum messages (default 20, at most 100).",
                    },
                },
                ("query",),
            ),
            tool(
                "whatsapp_read_chat",
                "Read the most recent messages of one exported WhatsApp chat, "
                "oldest first.",
                self._tool_read_chat,
                {
                    "chat": chat,
                    "before": {
                        "type": "string",
                        "description": (
                            "Only messages before this date (YYYY-MM-DD), to "
                            "page back through a long chat."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum messages (default 50, at most 300).",
                    },
                },
                ("chat",),
            ),
        ]

    def _export_files(self) -> list[Path]:
        if self._export_path is None or not self._export_path.is_dir():
            raise ConnectorToolError(
                "The WhatsApp export folder is not set or no longer exists."
            )
        return sorted(self._export_path.glob("*.txt"))

    def _find_chat(self, name: str) -> Path:
        """Return the export whose name is *name*, or the one that contains it."""
        files = self._export_files()
        wanted = name.casefold().removesuffix(".txt")
        exact = [path for path in files if path.stem.casefold() == wanted]
        if exact:
            return exact[0]
        partial = [path for path in files if wanted in path.stem.casefold()]
        if len(partial) == 1:
            return partial[0]
        if partial:
            names = ", ".join(path.stem for path in partial[:20])
            raise ConnectorToolError(
                f"{len(partial)} chats match {name!r}: {names}. Use the full name."
            )
        names = ", ".join(path.stem for path in files[:50]) or "none"
        raise ConnectorToolError(f"No chat matches {name!r}. Chats: {names}.")

    @staticmethod
    def _read_export(path: Path) -> list[_Message]:
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            raise ConnectorToolError(
                f"Could not read the chat {path.stem!r}."
            ) from None
        return _parse_messages(raw)

    def _tool_list_chats(self, **_params: Any) -> dict[str, Any]:
        chats = []
        for path in self._export_files():
            messages = self._read_export(path)
            stamped = [m.wall_time for m in messages if m.wall_time is not None]
            chats.append(
                {
                    "chat": path.stem,
                    "messages": len(messages),
                    "participants": sorted({m.sender for m in messages}),
                    "first": min(stamped).strftime("%Y-%m-%d %H:%M")
                    if stamped
                    else None,
                    "last": max(stamped).strftime("%Y-%m-%d %H:%M")
                    if stamped
                    else None,
                }
            )
        return {"chats": chats}

    def _tool_search_messages(self, **params: Any) -> dict[str, Any]:
        query = require_str(params, "query", max_len=500).casefold()
        chat = optional_str(params, "chat", max_len=500)
        sender = (optional_str(params, "sender", max_len=200) or "").casefold()
        since = _date_param(params, "since")
        until = _date_param(params, "until")
        limit = bounded_int(params, "limit", default=20, low=1, high=100)

        files = [self._find_chat(chat)] if chat else self._export_files()
        found: list[tuple[str, _Message]] = []
        for path in files:
            for message in self._read_export(path):
                if query not in message.text.casefold() and query not in (
                    message.sender.casefold()
                ):
                    continue
                if sender and sender not in message.sender.casefold():
                    continue
                day = message.wall_time.date() if message.wall_time else None
                if (since or until) and day is None:
                    continue
                if since and day < since or until and day > until:
                    continue
                found.append((path.stem, message))
        # Newest first; a message with an unreadable time sorts last.
        found.sort(key=lambda item: item[1].wall_time or datetime.min, reverse=True)
        return {
            "total_matches": len(found),
            "messages": [
                {"chat": name, **_message_json(message)}
                for name, message in found[:limit]
            ],
        }

    def _tool_read_chat(self, **params: Any) -> dict[str, Any]:
        path = self._find_chat(require_str(params, "chat", max_len=500))
        before = _date_param(params, "before")
        limit = bounded_int(params, "limit", default=50, low=1, high=300)
        messages = self._read_export(path)
        if before is not None:
            messages = [
                m
                for m in messages
                if m.wall_time is not None and m.wall_time.date() < before
            ]
        recent = messages[-limit:]
        return {
            "chat": path.stem,
            "total_messages": len(messages),
            "messages": [_message_json(message) for message in recent],
        }

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _parse_export_file(
        self, path: Path, *, since: datetime | None = None
    ) -> Document | None:
        """Parse a single WhatsApp export .txt file.

        Returns a :class:`Document` if the file contains parseable messages
        that are on or after *since*, or ``None`` if it should be skipped.
        """
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            logger.warning("Could not read WhatsApp export file: %s", path)
            return None

        chat_name = path.stem
        lines: list[str] = []
        participants: set[str] = set()
        latest_ts: datetime | None = None
        earliest_ts: datetime | None = None

        for message in _parse_messages(raw):
            participants.add(message.sender)
            dt = message.timestamp
            if dt is not None:
                if earliest_ts is None or dt < earliest_ts:
                    earliest_ts = dt
                if latest_ts is None or dt > latest_ts:
                    latest_ts = dt

            # "[time] Sender: message", with the time as the export writes
            # it, not converted to UTC; ``dt`` (UTC) dates the document.
            wall_time = message.wall_time
            ts_label = (
                wall_time.strftime("%Y-%m-%d %H:%M") if wall_time else message.stamp
            )
            lines.append(f"[{ts_label}] {message.sender}: {message.text}")

        if not lines:
            return None

        # Apply since filter: skip the whole chat if the latest message
        # predates the since threshold.
        if (
            since is not None
            and latest_ts is not None
            and to_utc(latest_ts) < to_utc(since)
        ):
            return None

        content = "\n".join(lines)
        # Stable document id, not a security use; changing it re-keys stored docs.
        # nosemgrep: insecure-hash-algorithm-sha1
        path_hash = hashlib.sha1(path.name.encode(), usedforsecurity=False)
        doc_id = f"whatsapp:{path_hash.hexdigest()[:16]}"

        return Document(
            doc_id=doc_id,
            source="whatsapp",
            doc_type="message",
            content=content,
            title=chat_name,
            participants=sorted(participants),
            timestamp=earliest_ts or datetime.now(tz=UTC),
            metadata={
                "chat_name": chat_name,
                "export_file": str(path),
                "message_count": len(lines),
            },
        )


__all__ = ["WhatsAppConnector"]
