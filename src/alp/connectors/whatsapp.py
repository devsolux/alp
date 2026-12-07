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
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Literal

from alp.connectors._folder_settings import (
    folder_settings_path,
    forget_folder,
    load_folder,
    save_folder,
    validate_folder,
)
from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.core.registry import ConnectorRegistry
from alp.tools._stubs import ToolSpec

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
        cursor: str | None = None,  # noqa: ARG002
    ) -> Iterator[Document]:
        """Parse WhatsApp export files and yield one Document per chat file.

        Parameters
        ----------
        since:
            If provided, skip files (chats) whose most recent message is
            before this datetime.  A file is included if *any* of its
            messages are on or after *since*.
        cursor:
            Not used (included for API compatibility).

        Yields
        ------
        Document
            One document per .txt export file.  The document content is the
            full parsed text of the chat with timestamp and sender prefixes.
            Participants are extracted from the set of senders found.
        """
        if self._export_path is None or not self._export_path.is_dir():
            return

        txt_files = sorted(self._export_path.glob("*.txt"))
        self._items_total = len(txt_files)
        synced = 0

        # A naive ``since`` (the digest's) is local time, like the exports.
        since_utc = to_utc(since) if since is not None else None

        for txt_file in txt_files:
            doc = self._parse_export_file(txt_file, since=since_utc)
            if doc is not None:
                synced += 1
                yield doc

        self._items_synced = synced
        self._last_sync = datetime.now(tz=UTC)

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            items_total=self._items_total,
            last_sync=self._last_sync,
        )

    # ------------------------------------------------------------------
    # MCP tools
    # ------------------------------------------------------------------

    def mcp_tools(self) -> list[ToolSpec]:
        """Expose two MCP tool specs for real-time WhatsApp queries."""
        return [
            ToolSpec(
                name="whatsapp_search_messages",
                description=(
                    "Search WhatsApp messages by keyword or sender name. "
                    "Returns matching messages with sender and timestamp."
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
                            "description": "Maximum number of messages to return",
                            "default": 20,
                        },
                    },
                    "required": ["query"],
                },
                category="knowledge",
            ),
            ToolSpec(
                name="whatsapp_get_chat",
                description=(
                    "Retrieve the full message history for a specific WhatsApp chat "
                    "by chat name (the export filename without the .txt extension)."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "chat_name": {
                            "type": "string",
                            "description": (
                                "Name of the chat (matches the .txt filename, "
                                "e.g. 'WhatsApp Chat with Alice')"
                            ),
                        },
                        "max_results": {
                            "type": "integer",
                            "description": "Maximum number of messages to return",
                            "default": 50,
                        },
                    },
                    "required": ["chat_name"],
                },
                category="knowledge",
            ),
        ]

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
