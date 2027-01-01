"""Apple Calendar connector — reads directly from the macOS Calendar SQLite database.

No API calls, no OAuth, no app-specific password.  Opens
``~/Library/Group Containers/group.com.apple.calendar/Calendar.sqlitedb``
in read-only mode and yields one :class:`Document` per upcoming event.

Requires **Full Disk Access** granted to the terminal / app in
System Settings → Privacy & Security → Full Disk Access. The
``apple_calendar_create_event`` tool adds events through Calendar.app
scripting (JXA) and needs the Automation permission for Calendar.

Timestamp notes
---------------
The Calendar database stores timestamps as seconds since the Apple epoch
of 2001-01-01 00:00:00 UTC (same convention as Apple Contacts).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from alp.connectors import _apple, _local_access
from alp.connectors._read_items import items_cursor, read_items
from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.core.registry import ConnectorRegistry

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_CAL_DB = (
    Path.home()
    / "Library"
    / "Group Containers"
    / "group.com.apple.calendar"
    / "Calendar.sqlitedb"
)

# Apple epoch: 2001-01-01 00:00:00 UTC
_APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=UTC)

# Default lookahead window for digest
_DEFAULT_DAYS_AHEAD = 7
_DEFAULT_DAYS_BEHIND = 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _apple_ts(seconds: float) -> datetime:
    return _APPLE_EPOCH + timedelta(seconds=seconds)


def _to_apple_ts(dt: datetime) -> float:
    """Seconds since the Apple epoch; a naive *dt* is local time."""
    return _apple.to_apple_seconds(dt)


def _open_db(path: Path) -> sqlite3.Connection:
    """Open the Calendar store read-only, or raise AppleError."""
    return _apple.open_readonly(path, app="Calendar")


# ---------------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------------

_EVENT_COLUMNS = """\
SELECT
    ci.ROWID,
    ci.summary,
    ci.description,
    ci.start_date,
    ci.end_date,
    ci.all_day,
    ci.start_tz,
    ci.location_id,
    ci.has_attendees,
    ci.last_modified,
    ci.UUID,
    c.title  AS calendar_title,
    c.color  AS calendar_color,
    0 AS is_occurrence
"""

_EVENTS_QUERY = (
    _EVENT_COLUMNS
    + """\
FROM CalendarItem ci
JOIN Calendar c ON ci.calendar_id = c.ROWID
WHERE ci.start_date BETWEEN ? AND ?
  AND ci.summary IS NOT NULL
  AND ci.hidden = 0
ORDER BY ci.start_date ASC
"""
)

_EVENTS_WITH_OCCURRENCES_QUERY = (
    _EVENT_COLUMNS
    + """\
FROM CalendarItem ci
JOIN Calendar c ON ci.calendar_id = c.ROWID
WHERE ci.start_date BETWEEN ? AND ?
  AND ci.summary IS NOT NULL
  AND ci.hidden = 0
  AND NOT EXISTS (
      SELECT 1
      FROM OccurrenceCache master_oc
      WHERE master_oc.event_id = ci.ROWID
        AND master_oc.occurrence_start_date = ci.start_date
  )
UNION
SELECT
    ci.ROWID,
    ci.summary,
    ci.description,
    oc.occurrence_start_date AS start_date,
    oc.occurrence_end_date AS end_date,
    ci.all_day,
    ci.start_tz,
    ci.location_id,
    ci.has_attendees,
    ci.last_modified,
    ci.UUID,
    c.title AS calendar_title,
    c.color AS calendar_color,
    1 AS is_occurrence
FROM OccurrenceCache oc
JOIN CalendarItem ci ON oc.event_id = ci.ROWID
JOIN Calendar c ON oc.calendar_id = c.ROWID
WHERE oc.occurrence_end_date >= ?
  AND oc.occurrence_start_date <= ?
  AND ci.summary IS NOT NULL
  AND ci.hidden = 0
ORDER BY start_date ASC
"""
)

_LOCATION_QUERY = """\
SELECT title, address FROM Location WHERE ROWID = ?
"""

_SEARCH_QUERY = """\
SELECT
    ci.ROWID,
    ci.summary,
    ci.description,
    ci.start_date,
    ci.end_date,
    ci.all_day,
    ci.start_tz,
    ci.UUID,
    c.title AS calendar_title
FROM CalendarItem ci
JOIN Calendar c ON ci.calendar_id = c.ROWID
WHERE ci.summary LIKE ? ESCAPE '\\'
  AND ci.hidden = 0
ORDER BY ci.start_date DESC
LIMIT ?
"""

# Calendar's scripting dictionary (sdef /System/Applications/Calendar.app):
# ``calendar`` has ``name`` and ``writable``; ``event`` has ``summary``,
# ``start date``, ``end date``, ``allday event``, ``location``,
# ``description`` and ``uid``. Values arrive as JSON in argv[0].
_JS_CREATE_EVENT = r"""
function run(argv) {
  var p = JSON.parse(argv[0]);
  var C = Application("Calendar");
  var cal;
  if (p.calendar) {
    var hits = C.calendars.whose({name: p.calendar})();
    if (!hits.length) {
      throw new Error("ALP:No calendar is named " + JSON.stringify(p.calendar) + ".");
    }
    cal = hits[0];
  } else {
    var writable = C.calendars.whose({writable: true})();
    if (!writable.length) throw new Error("ALP:No calendar accepts new events.");
    cal = writable[0];
  }
  if (!cal.writable()) {
    throw new Error("ALP:The calendar " + JSON.stringify(cal.name()) +
                    " is read-only.");
  }
  function when(d) {
    return d.date ? new Date(d.date[0], d.date[1] - 1, d.date[2]) : new Date(d.ms);
  }
  var props = {summary: p.title, startDate: when(p.start), endDate: when(p.end),
               alldayEvent: !!p.all_day};
  if (p.location) props.location = p.location;
  if (p.notes) props.description = p.notes;
  var ev = C.Event(props);
  cal.events.push(ev);
  return JSON.stringify({uid: ev.uid(), title: ev.summary(), calendar: cal.name(),
                         start: ev.startDate(), end: ev.endDate(),
                         all_day: ev.alldayEvent()});
}
"""

ALL_SCRIPTS = {"create_event": _JS_CREATE_EVENT}


def _calendar_api(
    action: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = _apple.TOOL_TIMEOUT,
) -> Any:
    """Run the Calendar script for *action* (patched in tests)."""
    return _apple.run_jxa(ALL_SCRIPTS[action], payload, app="Calendar", timeout=timeout)


# ---------------------------------------------------------------------------
# AppleCalendarConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("apple_calendar")
class AppleCalendarConnector(BaseConnector):
    """Connector that reads events from the macOS Calendar SQLite database.

    Parameters
    ----------
    db_path:
        Path to ``Calendar.sqlitedb``.  Defaults to the system location.
    days_ahead:
        How many days into the future to fetch (default: 7).
    days_behind:
        How many days into the past to fetch (default: 1).
    """

    connector_id = "apple_calendar"
    display_name = "Apple Calendar"
    auth_type = "local"
    cursor_expires = False

    def __init__(
        self,
        db_path: str = "",
        days_ahead: int = _DEFAULT_DAYS_AHEAD,
        days_behind: int = _DEFAULT_DAYS_BEHIND,
    ) -> None:
        self._db_path = Path(db_path) if db_path else _CAL_DB
        self._days_ahead = days_ahead
        self._days_behind = days_behind
        self._items_synced = 0
        self._items_total = 0
        self._last_sync: datetime | None = None

    def is_connected(self) -> bool:
        """True once the user connected Calendar and its database exists."""
        return _local_access.granted(self.connector_id) and _apple.present(
            self._db_path
        )

    def disconnect(self) -> None:
        """Forget the opt-in; macOS keeps Full Disk Access and Automation."""
        _local_access.revoke(self.connector_id)

    def local_setup_problem(self) -> str | None:
        return _apple.store_problem(self.display_name, self._db_path, app="Calendar")

    def _fetch_location(self, conn: sqlite3.Connection, loc_id: int | None) -> str:
        if not loc_id:
            return ""
        row = conn.execute(_LOCATION_QUERY, (loc_id,)).fetchone()
        if not row:
            return ""
        parts = [p for p in (row[0], row[1]) if p]
        return ", ".join(parts)

    def _build_content(self, row: tuple, location: str) -> str:
        (
            _rowid,
            summary,
            description,
            start_ts,
            end_ts,
            all_day,
            start_tz,
            _loc_id,
            has_attendees,
            _last_mod,
            _uuid,
            cal_title,
            _color,
            _is_occurrence,
        ) = row

        start_dt, end_dt = self._display_datetimes(
            start_ts, end_ts, start_tz, bool(all_day)
        )

        if all_day:
            date_str = start_dt.strftime("%A, %B %-d %Y (all day)")
        else:
            date_str = start_dt.strftime("%A, %B %-d %Y at %-I:%M %p")
            if end_dt:
                date_str += end_dt.strftime(" – %-I:%M %p")
            if start_tz and start_tz != "_float":
                date_str += f" ({start_tz})"

        lines = [summary, f"Date: {date_str}", f"Calendar: {cal_title}"]
        if location:
            lines.append(f"Location: {location}")
        if description and description.strip():
            lines.append(f"Notes: {description.strip()}")
        if has_attendees:
            lines.append("Attendees: yes")

        return "\n".join(lines)

    @staticmethod
    def _display_datetimes(
        start_ts: float,
        end_ts: float | None,
        start_tz: str | None,
        all_day: bool,
    ) -> tuple[datetime, datetime | None]:
        """Preserve Apple Calendar wall-clock semantics for event timestamps."""
        start_dt = _apple_ts(start_ts)
        end_dt = _apple_ts(end_ts) if end_ts else None
        if all_day:
            # All-day values encode calendar dates, not instants. Converting
            # them through the machine timezone can move the displayed date.
            return start_dt.replace(tzinfo=None), (
                end_dt.replace(tzinfo=None) if end_dt else None
            )
        if not start_tz or start_tz == "_float":
            # Floating events likewise carry a wall time with no timezone.
            return start_dt.replace(tzinfo=None), (
                end_dt.replace(tzinfo=None) if end_dt else None
            )
        try:
            zone = ZoneInfo(start_tz)
        except ZoneInfoNotFoundError:
            return start_dt, end_dt
        return start_dt.astimezone(zone), end_dt.astimezone(zone) if end_dt else None

    @staticmethod
    def _events_query(conn: sqlite3.Connection) -> tuple[str, tuple[int, ...]]:
        """Select a query shape supported by the current Calendar schema."""
        occurrence_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(OccurrenceCache)")
        }
        required = {
            "event_id",
            "calendar_id",
            "occurrence_start_date",
            "occurrence_end_date",
        }
        if required <= occurrence_columns:
            return _EVENTS_WITH_OCCURRENCES_QUERY, (0, 1, 0, 1)
        return _EVENTS_QUERY, (0, 1)

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,
    ) -> Iterator[Document]:
        """Yield the events in the window from *days_behind* to *days_ahead*.

        *cursor* lists the events of the window the last sync read, with their
        modification times. Every other event is read, however long ago it was
        changed: the window moves on to events and occurrences no sync has
        reached yet, and iCloud can deliver an event late. Without a cursor,
        *since* skips events last changed before it.
        """
        conn = _open_db(self._db_path)
        read = read_items(cursor)
        in_window: dict[str, str] = {}
        since_utc = to_utc(since) if since is not None else None

        now = datetime.now(tz=UTC)
        window_start = now - timedelta(days=self._days_behind)
        window_end = now + timedelta(days=self._days_ahead)

        start_ts = _to_apple_ts(window_start)
        end_ts = _to_apple_ts(window_end)

        try:
            query, parameter_order = self._events_query(conn)
            bounds = (start_ts, end_ts)
            parameters = tuple(bounds[index] for index in parameter_order)
            rows = conn.execute(query, parameters).fetchall()
            self._items_total = len(rows)
            synced = 0

            for row in rows:
                (
                    rowid,
                    summary,
                    description,
                    start_date,
                    end_date,
                    all_day,
                    start_tz,
                    loc_id,
                    has_attendees,
                    last_mod,
                    uuid,
                    cal_title,
                    color,
                    is_occurrence,
                ) = row

                timestamp = _apple_ts(last_mod) if last_mod else _apple_ts(start_date)
                doc_id = f"apple_calendar:{uuid or rowid}"
                if is_occurrence:
                    doc_id += f":{int(start_date)}"
                version = timestamp.isoformat()
                if cursor is not None:
                    if read.get(doc_id) == version:
                        in_window[doc_id] = version
                        continue
                elif since_utc is not None and timestamp < since_utc:
                    continue

                location = self._fetch_location(conn, loc_id)
                content = self._build_content(row, location)
                start_dt, _ = self._display_datetimes(
                    start_date, end_date, start_tz, bool(all_day)
                )

                meta: dict[str, Any] = {
                    "summary": summary,
                    "calendar": cal_title,
                    "start": start_dt.isoformat(),
                    "all_day": bool(all_day),
                    "location": location,
                    "has_attendees": bool(has_attendees),
                }

                yield Document(
                    doc_id=doc_id,
                    source="apple_calendar",
                    doc_type="calendar_event",
                    content=content,
                    title=summary,
                    author=cal_title,
                    timestamp=timestamp,
                    metadata=meta,
                )
                in_window[doc_id] = version
                synced += 1

            self._last_cursor = items_cursor(in_window)
            self._items_synced = synced

        finally:
            conn.close()

        self._last_sync = datetime.now(tz=UTC)

    def sync_status(self) -> SyncStatus:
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
        when_doc = (
            "A date (YYYY-MM-DD) for an all-day event, or an ISO 8601 time "
            "(local time when it has no offset)."
        )
        return [
            tool(
                self,
                "apple_calendar_upcoming",
                "List upcoming Apple Calendar events, soonest first.",
                self._tool_upcoming,
                schema(
                    {
                        "days_ahead": {
                            "type": "integer",
                            "description": "Days ahead (default 7, at most 90).",
                        },
                        "calendar": {
                            "type": "string",
                            "description": "Only this calendar.",
                        },
                    }
                ),
            ),
            tool(
                self,
                "apple_calendar_search",
                "Search Apple Calendar events by a word in the title, newest first.",
                self._tool_search,
                schema(
                    {
                        "query": {
                            "type": "string",
                            "description": "Word in the title.",
                        },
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
                "apple_calendar_list_calendars",
                "List the calendars in Apple Calendar.",
                self._tool_list_calendars,
            ),
            tool(
                self,
                "apple_calendar_create_event",
                "Add an event to Apple Calendar. Invitations are not sent.",
                self._tool_create_event,
                schema(
                    {
                        "title": {"type": "string", "description": "Title."},
                        "start": {"type": "string", "description": when_doc},
                        "end": {
                            "type": "string",
                            "description": "End time, or the last day of an all-day "
                            "event (default: one hour, or one day).",
                        },
                        "calendar": {
                            "type": "string",
                            "description": "Calendar name (default: the first "
                            "writable calendar).",
                        },
                        "location": {"type": "string", "description": "Location."},
                        "notes": {"type": "string", "description": "Notes."},
                    },
                    ("title", "start"),
                ),
                writes=True,
            ),
        ]

    def _event_result(
        self,
        summary: str,
        start_ts: float,
        end_ts: float | None,
        start_tz: str | None,
        all_day: bool,
        calendar: str,
    ) -> dict[str, Any]:
        start, end = self._display_datetimes(start_ts, end_ts, start_tz, all_day)
        result: dict[str, Any] = {
            "title": summary,
            "calendar": calendar,
            "all_day": all_day,
            "start": start.date().isoformat() if all_day else start.isoformat(),
        }
        if end is not None and not all_day:
            result["end"] = end.isoformat()
        return result

    def _tool_upcoming(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        days = at.bounded_int(params, "days_ahead", default=7, low=1, high=90)
        calendar = at.optional_str(params, "calendar", max_len=500)
        window = AppleCalendarConnector(
            db_path=str(self._db_path), days_ahead=days, days_behind=0
        )
        events: list[dict[str, Any]] = []
        for document in window.sync():
            meta = document.metadata
            if (
                calendar
                and str(meta.get("calendar", "")).casefold() != calendar.casefold()
            ):
                continue
            event = {
                "title": document.title,
                "calendar": meta.get("calendar"),
                "start": meta.get("start"),
                "all_day": meta.get("all_day"),
            }
            if meta.get("location"):
                event["location"] = meta["location"]
            events.append(event)
        return {"days_ahead": days, "events": events}

    def _tool_search(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        query = at.require_str(params, "query", max_len=500)
        limit = at.bounded_int(params, "max_results", default=20, low=1, high=100)
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        conn = _open_db(self._db_path)
        try:
            rows = conn.execute(_SEARCH_QUERY, (f"%{escaped}%", limit)).fetchall()
        finally:
            conn.close()
        return {
            "events": [
                self._event_result(row[1], row[3], row[4], row[6], bool(row[5]), row[8])
                for row in rows
            ]
        }

    def _tool_list_calendars(self) -> Any:
        conn = _open_db(self._db_path)
        try:
            rows = conn.execute("SELECT title FROM Calendar").fetchall()
        finally:
            conn.close()
        return sorted({row[0] for row in rows if row[0]}, key=str.casefold)

    def _tool_create_event(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        title = at.require_str(params, "title", max_len=1000)
        start = _apple.parse_when(params, "start")
        if start is None:
            raise _apple.tool_error("'start' is required.")
        end = _apple.parse_when(params, "end")
        all_day = not isinstance(start, datetime)
        if end is not None and isinstance(end, datetime) == all_day:
            raise _apple.tool_error(
                "'start' and 'end' must both be dates or both be times."
            )
        payload: dict[str, Any] = {"title": title, "all_day": all_day}
        if all_day:
            last_day = end or start
            if last_day < start:
                raise _apple.tool_error("'end' is before 'start'.")
            after = last_day + timedelta(days=1)
            payload["start"] = {"date": [start.year, start.month, start.day]}
            payload["end"] = {"date": [after.year, after.month, after.day]}
        else:
            finish = end or start + timedelta(hours=1)
            if finish <= start:
                raise _apple.tool_error("'end' must be after 'start'.")
            payload["start"] = {"ms": int(start.timestamp() * 1000)}
            payload["end"] = {"ms": int(finish.timestamp() * 1000)}
        for key, limit in (("calendar", 500), ("location", 1000), ("notes", 20_000)):
            value = at.optional_str(params, key, max_len=limit)
            if value:
                payload[key] = value
        result = _calendar_api("create_event", payload) or {}
        return {
            "title": result.get("title"),
            "calendar": result.get("calendar"),
            "all_day": result.get("all_day"),
            "start": _apple.local_iso(_apple.parse_js_date(result.get("start"))),
            "end": _apple.local_iso(_apple.parse_js_date(result.get("end"))),
        }
