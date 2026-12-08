"""Google Calendar connector: event sync and RSVPs through Google's Calendar MCP server.

The connector talks to ``calendarmcp.googleapis.com`` (see
:mod:`alp.connectors.google_mcp`) with the shared Google OAuth token:

- ``list_calendars`` lists the calendars the user owns or subscribes to.
- ``list_events`` lists each calendar's events, recurring events expanded,
  from *since* (by default one day ago) to a year ahead. Cancelled events
  are skipped. Each event becomes one ``event`` document,
  ``gcalendar:<event id>``.
- ``respond_to_event`` backs :meth:`GCalendarConnector.accept_event` and
  :meth:`GCalendarConnector.decline_event`, which the proactive agent calls
  after the user approves.

Agents get the server's own tools (``gcalendar_<tool>``, see
:func:`~alp.connectors.google_mcp.google_agent_tools`).
All MCP calls go through :func:`_calendar_mcp`, which tests replace.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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

_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "gcalendar.json")
# list_calendars and list_events allow at most 250 items a page.
_PAGE_SIZE = 250
# The sync window: from *since* (or a day back) to a year ahead.
_DEFAULT_LOOKBACK = timedelta(days=1)
_LOOKAHEAD = timedelta(days=365)


def _calendar_mcp(credentials_path: str) -> GoogleMcpSession:
    """Open a session with Google's Calendar MCP server."""
    return GoogleMcpSession(
        "calendar", credentials_path=credentials_path, display_name="Google Calendar"
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _mcp_time(value: datetime) -> str:
    """A UTC instant as list_events expects it: no offset, ``timeZone`` UTC."""
    return to_utc(value).strftime("%Y-%m-%dT%H:%M:%S")


def _format_event(event: Mapping[str, Any]) -> str:
    """Return a human-readable text representation of a calendar event."""
    lines: list[str] = []

    summary = event.get("summary") or "(No title)"
    lines.append(f"Title: {summary}")

    start = event.get("start") if isinstance(event.get("start"), dict) else {}
    end = event.get("end") if isinstance(event.get("end"), dict) else {}
    start_str = start.get("dateTime") or start.get("date", "")
    end_str = end.get("dateTime") or end.get("date", "")
    if start_str or end_str:
        lines.append(f"When: {start_str} – {end_str}")

    location = event.get("location", "")
    if location:
        lines.append(f"Location: {location}")

    organizer = (
        event.get("organizer") if isinstance(event.get("organizer"), dict) else {}
    )
    organizer_name = organizer.get("displayName") or organizer.get("email", "")
    if organizer_name:
        lines.append(f"Organizer: {organizer_name}")

    attendees = _attendees(event)
    if attendees:
        names = [a.get("displayName") or a.get("email", "") for a in attendees]
        lines.append(f"Attendees: {', '.join(name for name in names if name)}")

    conference = event.get("conferenceData")
    if isinstance(conference, dict):
        video = conference.get("videoEntryPoint")
        uri = video.get("uri") if isinstance(video, dict) else None
        if isinstance(uri, str) and uri:
            lines.append(f"Video call: {uri}")

    description = event.get("description", "")
    if description:
        lines.append(f"Description: {description}")

    return "\n".join(lines)


def _attendees(event: Mapping[str, Any]) -> list[dict[str, Any]]:
    attendees = event.get("attendees")
    if not isinstance(attendees, list):
        return []
    return [a for a in attendees if isinstance(a, dict)]


def _event_start(event: Mapping[str, Any]) -> datetime:
    """The event's start as an aware UTC datetime.

    A ``dateTime`` without an offset is read in the event's ``timeZone``; an
    all-day ``date`` is midnight UTC. Unparseable values read as now.
    """
    start = event.get("start") if isinstance(event.get("start"), dict) else {}
    date_time = start.get("dateTime")
    if isinstance(date_time, str) and date_time:
        try:
            parsed = datetime.fromisoformat(date_time)
        except ValueError:
            return datetime.now(UTC)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=_zone(start.get("timeZone")))
        return parsed.astimezone(UTC)
    date = start.get("date")
    if isinstance(date, str) and date:
        try:
            return datetime.fromisoformat(date).replace(tzinfo=UTC)
        except ValueError:
            return datetime.now(UTC)
    return datetime.now(UTC)


def _zone(name: Any) -> tzinfo:
    if isinstance(name, str) and name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return UTC


def _native_id(value: str) -> str:
    """Accept an event id or the document id ``gcalendar:<id>``; return the id."""
    value = value.strip()
    if value.startswith("gcalendar:"):
        value = value[len("gcalendar:") :]
    if not value:
        raise ValueError("A Google Calendar event id is required.")
    return value


# ---------------------------------------------------------------------------
# GCalendarConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("gcalendar")
class GCalendarConnector(BaseConnector):
    """Sync Google Calendar events through Google's Calendar MCP server.

    Parameters
    ----------
    credentials_path:
        The Google OAuth token file. Defaults to
        ``<config dir>/connectors/gcalendar.json``.
    """

    connector_id = "gcalendar"
    display_name = "Google Calendar"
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

        Accepting and declining events needs ``calendar.events``.
        """
        return google_auth_url(self._credentials_path)

    def handle_callback(self, code: str) -> None:
        """Exchange a Google authorization code for tokens and save them.

        The code must come from a consent page that redirected to the CLI
        callback (``http://127.0.0.1:8789/callback``); see
        :func:`~alp.connectors.google_auth.exchange_google_code`. The
        connector never opens a browser or runs its own callback server: that
        cannot complete inside the bundled desktop app (issue #512).
        """
        exchange_google_code(self.connector_id, code, self._credentials_path)

    def agent_tools(self) -> list[BaseTool]:
        """The Calendar MCP server's tools (``gcalendar_<tool>``) while connected."""
        if not self.is_connected():
            return []
        return google_agent_tools(
            "calendar",
            credentials_path=self._credentials_path,
            connector_id=self.connector_id,
            connector_name=self.display_name,
            session_factory=lambda path: _calendar_mcp(path),
        )

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,  # noqa: ARG002
    ) -> Iterator[Document]:
        """Yield one ``event`` document per event in the sync window.

        Parameters
        ----------
        since:
            Start of the window; events that end after it are listed. Defaults
            to one day ago. Naive values are local time.
        cursor:
            Ignored. A page token belongs to a single calendar, so every sync
            starts from *since* and reports no cursor.
        """
        now = datetime.now(UTC)
        window_start = _mcp_time(
            since if since is not None else now - _DEFAULT_LOOKBACK
        )
        window_end = _mcp_time(now + _LOOKAHEAD)
        synced = 0

        with _calendar_mcp(self._credentials_path) as calendar:
            calendar_ids = self._calendar_ids(calendar)
            failures: list[GoogleMcpToolError] = []
            for calendar_id in calendar_ids:
                try:
                    for doc in self._calendar_events(
                        calendar, calendar_id, window_start, window_end
                    ):
                        synced += 1
                        yield doc
                except GoogleMcpToolError as exc:
                    # A subscribed calendar the user may only see as free/busy
                    # refuses list_events; the other calendars still sync.
                    failures.append(exc)
                    logger.warning("Google Calendar: skipped a calendar: %s", exc)
            if calendar_ids and len(failures) == len(calendar_ids):
                raise failures[-1]

        self._items_synced = synced
        self._last_sync = datetime.now(UTC)

    @staticmethod
    def _calendar_ids(calendar: GoogleMcpSession) -> list[str]:
        ids: list[str] = []
        page_token: str | None = None
        while True:
            arguments: dict[str, Any] = {"pageSize": _PAGE_SIZE}
            if page_token:
                arguments["pageToken"] = page_token
            page = calendar.call("list_calendars", arguments)
            calendars = page.get("calendars")
            for item in calendars if isinstance(calendars, list) else []:
                calendar_id = item.get("id") if isinstance(item, dict) else None
                if (
                    isinstance(calendar_id, str)
                    and calendar_id
                    and calendar_id not in ids
                ):
                    ids.append(calendar_id)
            next_page = page.get("nextPageToken")
            if not isinstance(next_page, str) or not next_page:
                return ids
            page_token = next_page

    @staticmethod
    def _calendar_events(
        calendar: GoogleMcpSession,
        calendar_id: str,
        window_start: str,
        window_end: str,
    ) -> Iterator[Document]:
        page_token: str | None = None
        while True:
            arguments: dict[str, Any] = {
                "calendarId": calendar_id,
                "startTime": window_start,
                "endTime": window_end,
                "timeZone": "UTC",
                "pageSize": _PAGE_SIZE,
            }
            if page_token:
                arguments["pageToken"] = page_token
            page = calendar.call("list_events", arguments)
            events = page.get("events")
            for event in events if isinstance(events, list) else []:
                if not isinstance(event, dict) or event.get("status") == "cancelled":
                    continue
                doc = _event_document(event, calendar_id)
                if doc is not None:
                    yield doc
            next_page = page.get("nextPageToken")
            if not isinstance(next_page, str) or not next_page:
                return
            page_token = next_page

    # ------------------------------------------------------------------
    # RSVP (the proactive agent, after the user approves)
    # ------------------------------------------------------------------

    def _respond(self, event_id: str, calendar_id: str, response: str) -> None:
        with _calendar_mcp(self._credentials_path) as calendar:
            calendar.call(
                "respond_to_event",
                {
                    "eventId": _native_id(event_id),
                    "calendarId": calendar_id or "primary",
                    "responseStatus": response,
                },
                read_only=False,
            )

    def accept_event(self, event_id: str, calendar_id: str = "primary") -> None:
        """Accept an invitation. *event_id* may be ``gcalendar:<id>``."""
        self._respond(event_id, calendar_id, "accepted")

    def decline_event(self, event_id: str, calendar_id: str = "primary") -> None:
        """Decline an invitation. *event_id* may be ``gcalendar:<id>``."""
        self._respond(event_id, calendar_id, "declined")

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            last_sync=self._last_sync,
            cursor=self._last_cursor,
        )


def _event_document(event: Mapping[str, Any], calendar_id: str) -> Document | None:
    event_id = event.get("id")
    if not isinstance(event_id, str) or not event_id:
        return None
    organizer = (
        event.get("organizer") if isinstance(event.get("organizer"), dict) else {}
    )
    attendees = _attendees(event)
    self_status = next(
        (a.get("responseStatus", "") for a in attendees if a.get("self") is True), ""
    )
    summary = event.get("summary")
    html_link = event.get("htmlLink")
    return Document(
        doc_id=f"gcalendar:{event_id}",
        source="gcalendar",
        source_id=event_id,
        doc_type="event",
        content=_format_event(event),
        title=summary if isinstance(summary, str) else "",
        author=str(organizer.get("email") or ""),
        participants=[
            str(a["email"]).lower()
            for a in attendees
            if isinstance(a.get("email"), str)
        ],
        timestamp=_event_start(event),
        url=html_link if isinstance(html_link, str) and html_link else None,
        metadata={
            "calendar_id": calendar_id,
            "event_id": event_id,
            "response_status": self_status if isinstance(self_status, str) else "",
        },
    )
