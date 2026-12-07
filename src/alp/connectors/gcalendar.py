"""Google Calendar connector — event sync via the Calendar REST API v3.

Uses OAuth 2.0 tokens stored locally (see :mod:`alp.connectors.oauth`).
All network calls are isolated in module-level functions (``_gcal_api_*``)
to make them trivially mockable in tests.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import httpx

from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.google_auth import call_with_refresh, exchange_google_code
from alp.connectors.oauth import (
    GOOGLE_ALL_SCOPES,
    build_google_auth_url,
    delete_tokens,
    load_tokens,
    resolve_google_credentials,
)
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry
from alp.tools._stubs import ToolSpec

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_GCAL_API_BASE = "https://www.googleapis.com/calendar/v3"
_DEFAULT_CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "gcalendar.json")

# ---------------------------------------------------------------------------
# Module-level API functions (easy to patch in tests)
# ---------------------------------------------------------------------------


def _gcal_api_user_email(token: str) -> str:
    """Return the authenticated user's email via the Google userinfo endpoint."""
    try:
        resp = httpx.get(
            "https://www.googleapis.com/oauth2/v2/userinfo",
            headers={"Authorization": f"Bearer {token}"},
            timeout=10.0,
        )
        resp.raise_for_status()
        return resp.json().get("email", "")
    except Exception:
        return ""


def _gcal_api_event_get(token: str, calendar_id: str, event_id: str) -> dict[str, Any]:
    """Fetch a single calendar event resource."""
    resp = httpx.get(
        f"{_GCAL_API_BASE}/calendars/{calendar_id}/events/{event_id}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


def _gcal_api_event_patch(
    token: str,
    calendar_id: str,
    event_id: str,
    body: dict[str, Any],
) -> dict[str, Any]:
    """Patch a calendar event with a partial update body."""
    resp = httpx.patch(
        f"{_GCAL_API_BASE}/calendars/{calendar_id}/events/{event_id}",
        headers={"Authorization": f"Bearer {token}"},
        json=body,
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


def _gcal_api_calendars_list(token: str) -> dict[str, Any]:
    """Call the Calendar ``calendarList.list`` endpoint.

    Parameters
    ----------
    token:
        OAuth access token.

    Returns
    -------
    dict
        Raw API response containing an ``items`` list of calendar resources.
    """
    resp = httpx.get(
        f"{_GCAL_API_BASE}/users/me/calendarList",
        headers={"Authorization": f"Bearer {token}"},
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


def _gcal_api_events_list(
    token: str,
    calendar_id: str,
    *,
    page_token: str | None = None,
    time_min: str | None = None,
) -> dict[str, Any]:
    """Call the Calendar ``events.list`` endpoint for a single calendar.

    Parameters
    ----------
    token:
        OAuth access token.
    calendar_id:
        Calendar identifier (e.g. ``"primary"``).
    page_token:
        Pagination token from a previous response's ``nextPageToken``.
    time_min:
        Lower bound (exclusive) for an event's end time (RFC3339 timestamp).
        When omitted the API returns all events.

    Returns
    -------
    dict
        Raw API response containing an ``items`` list and optional
        ``nextPageToken``.
    """
    params: dict[str, Any] = {
        "singleEvents": "true",
        "orderBy": "startTime",
        "maxResults": 250,
    }
    if page_token:
        params["pageToken"] = page_token
    if time_min:
        params["timeMin"] = time_min

    resp = httpx.get(
        f"{_GCAL_API_BASE}/calendars/{calendar_id}/events",
        headers={"Authorization": f"Bearer {token}"},
        params=params,
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


def _format_event(event: dict[str, Any]) -> str:
    """Return a human-readable text representation of a calendar event.

    Parameters
    ----------
    event:
        Raw event resource dict from the Calendar API.

    Returns
    -------
    str
        Multi-line formatted text suitable for indexing.
    """
    lines: list[str] = []

    summary = event.get("summary", "(No title)")
    lines.append(f"Title: {summary}")

    # When
    start = event.get("start", {})
    end = event.get("end", {})
    start_str = start.get("dateTime") or start.get("date", "")
    end_str = end.get("dateTime") or end.get("date", "")
    if start_str or end_str:
        lines.append(f"When: {start_str} – {end_str}")

    # Location
    location = event.get("location", "")
    if location:
        lines.append(f"Location: {location}")

    # Organizer
    organizer = event.get("organizer", {})
    organizer_name = organizer.get("displayName") or organizer.get("email", "")
    if organizer_name:
        lines.append(f"Organizer: {organizer_name}")

    # Attendees
    attendees: list[dict[str, Any]] = event.get("attendees", [])
    if attendees:
        attendee_names = [a.get("displayName") or a.get("email", "") for a in attendees]
        lines.append(f"Attendees: {', '.join(attendee_names)}")

    # Description
    description = event.get("description", "")
    if description:
        lines.append(f"Description: {description}")

    return "\n".join(lines)


def _parse_event_timestamp(event: dict[str, Any]) -> datetime:
    """Extract the start datetime from an event resource.

    Falls back to :func:`datetime.now` if the field is missing or unparseable.
    """
    start = event.get("start", {})
    date_time_str: str = start.get("dateTime", "")
    date_str: str = start.get("date", "")
    if not date_time_str and not date_str:
        return datetime.now()
    try:
        # RFC3339; fromisoformat accepts the trailing 'Z'.
        return datetime.fromisoformat(date_time_str or date_str)
    except (ValueError, TypeError):
        return datetime.now()


# ---------------------------------------------------------------------------
# GCalendarConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("gcalendar")
class GCalendarConnector(BaseConnector):
    """Connector that syncs events from Google Calendar via the REST API v3.

    Authentication is handled through Google OAuth 2.0.  Tokens are stored
    locally in a JSON credentials file.

    Parameters
    ----------
    credentials_path:
        Path to the JSON file where OAuth tokens are stored.  Defaults to
        ``~/.alp/connectors/gcalendar.json``.
    """

    connector_id = "gcalendar"
    display_name = "Google Calendar"
    auth_type = "oauth"

    def __init__(self, credentials_path: str = "") -> None:
        self._credentials_path = resolve_google_credentials(
            credentials_path or _DEFAULT_CREDENTIALS_PATH
        )
        self._items_synced: int = 0
        self._items_total: int = 0
        self._last_sync: datetime | None = None
        self._last_cursor: str | None = None

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """Return ``True`` if a credentials file with a valid access token exists."""
        tokens = load_tokens(self._credentials_path)
        if tokens is None:
            return False
        # Must have an actual access_token, not just a client_id
        return bool(tokens.get("access_token"))

    def disconnect(self) -> None:
        """Delete the stored credentials file."""
        delete_tokens(self._credentials_path)

    def auth_url(self) -> str:
        """Return a Google OAuth consent URL for all of ``GOOGLE_ALL_SCOPES``.

        One consent covers every Google connector. Calendar needs the full
        ``calendar`` scope (not ``calendar.readonly``) to accept and decline
        events.
        """
        tokens = load_tokens(self._credentials_path)
        client_id = ""
        if tokens:
            client_id = tokens.get("client_id", "")
        if not client_id:
            return "https://console.cloud.google.com/apis/credentials"
        return build_google_auth_url(
            client_id=client_id,
            scopes=GOOGLE_ALL_SCOPES,
        )

    def handle_callback(self, code: str) -> None:
        """Exchange a Google authorization code for tokens and save them.

        The code must come from a consent page that redirected to the CLI
        callback (``http://127.0.0.1:8789/callback``); see
        :func:`~alp.connectors.google_auth.exchange_google_code`. The
        connector never opens a browser or runs its own callback server: that
        cannot complete inside the bundled desktop app (issue #512).
        """
        exchange_google_code(self.connector_id, code, self._credentials_path)

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,  # noqa: ARG002
    ) -> Iterator[Document]:
        """Yield :class:`Document` objects for Google Calendar events.

        Fetches all calendars from the calendarList endpoint, then paginates
        through each calendar's events.

        Parameters
        ----------
        since:
            Only return events starting after this datetime.  Defaults to
            24 hours ago when ``None``.
        cursor:
            Ignored. A page token belongs to a single calendar, so every sync
            starts from *since* and reports no cursor.
        """
        tokens = load_tokens(self._credentials_path)
        if not tokens:
            return
        if not tokens.get("access_token"):
            return

        # Fetch list of calendars. call_with_refresh wraps the token read so
        # an expired access_token triggers a one-shot refresh + retry instead
        # of bubbling up a 401.
        calendars_resp = call_with_refresh(
            _gcal_api_calendars_list, self._credentials_path
        )
        calendars: list[dict[str, Any]] = calendars_resp.get("items", [])

        # Default to 24 hours ago so we don't dump the entire calendar history
        if since is None:
            since = datetime.now() - timedelta(days=1)
        time_min = to_utc(since).strftime("%Y-%m-%dT%H:%M:%SZ")

        synced = 0

        for calendar in calendars:
            calendar_id: str = calendar.get("id", "")
            if not calendar_id:
                continue

            page_token: str | None = None

            while True:
                try:
                    events_resp = call_with_refresh(
                        _gcal_api_events_list,
                        self._credentials_path,
                        calendar_id,
                        page_token=page_token,
                        time_min=time_min,
                    )
                except httpx.HTTPStatusError:
                    break
                events: list[dict[str, Any]] = events_resp.get("items", [])

                for event in events:
                    evt_id: str = event.get("id", "")
                    if not evt_id:
                        continue

                    summary: str = event.get("summary", "")
                    organizer: dict[str, Any] = event.get("organizer", {})
                    organizer_email: str = organizer.get("email", "")
                    attendees: list[dict[str, Any]] = event.get("attendees", [])
                    participant_emails: list[str] = [
                        a.get("email", "") for a in attendees if a.get("email")
                    ]
                    timestamp = _parse_event_timestamp(event)
                    html_link: str | None = event.get("htmlLink")

                    content = _format_event(event)

                    # Find the self-attendee's response status
                    self_status = ""
                    for att in attendees:
                        if att.get("self"):
                            self_status = att.get("responseStatus", "")
                            break

                    doc = Document(
                        doc_id=f"gcalendar:{evt_id}",
                        source="gcalendar",
                        doc_type="event",
                        content=content,
                        title=summary,
                        author=organizer_email,
                        participants=participant_emails,
                        timestamp=timestamp,
                        url=html_link,
                        metadata={
                            "calendar_id": calendar_id,
                            "event_id": evt_id,
                            "response_status": self_status,
                        },
                    )
                    synced += 1
                    yield doc

                next_page: str | None = events_resp.get("nextPageToken")
                if not next_page:
                    break
                page_token = next_page

        self._items_synced = synced
        self._last_sync = datetime.now()

    def _get_token(self) -> str:
        tokens = load_tokens(self._credentials_path)
        if not tokens:
            raise RuntimeError("Google Calendar not authenticated")
        token = tokens.get("access_token", "")
        if not token:
            raise RuntimeError("Google Calendar token missing")
        return token

    def accept_event(self, event_id: str, calendar_id: str = "primary") -> None:
        """Accept a calendar invite by setting responseStatus to 'accepted'."""
        token = self._get_token()
        user_email = _gcal_api_user_email(token)
        event = _gcal_api_event_get(token, calendar_id, event_id)
        attendees = event.get("attendees", [])
        updated = []
        found = False
        for att in attendees:
            if att.get("self") or (user_email and att.get("email") == user_email):
                att = {**att, "responseStatus": "accepted"}
                found = True
            updated.append(att)
        if not found and user_email:
            updated.append({"email": user_email, "responseStatus": "accepted"})
        _gcal_api_event_patch(token, calendar_id, event_id, {"attendees": updated})

    def decline_event(self, event_id: str, calendar_id: str = "primary") -> None:
        """Decline a calendar invite by setting responseStatus to 'declined'."""
        token = self._get_token()
        user_email = _gcal_api_user_email(token)
        event = _gcal_api_event_get(token, calendar_id, event_id)
        attendees = event.get("attendees", [])
        updated = []
        found = False
        for att in attendees:
            if att.get("self") or (user_email and att.get("email") == user_email):
                att = {**att, "responseStatus": "declined"}
                found = True
            updated.append(att)
        if not found and user_email:
            updated.append({"email": user_email, "responseStatus": "declined"})
        _gcal_api_event_patch(token, calendar_id, event_id, {"attendees": updated})

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return SyncStatus(
            state="idle",
            items_synced=self._items_synced,
            last_sync=self._last_sync,
            cursor=self._last_cursor,
        )

    # ------------------------------------------------------------------
    # MCP tools
    # ------------------------------------------------------------------

    def mcp_tools(self) -> list[ToolSpec]:
        """Expose three MCP tool specs for real-time Google Calendar queries."""
        return [
            ToolSpec(
                name="calendar_get_events_today",
                description=(
                    "Retrieve all Google Calendar events scheduled for today. "
                    "Returns a list of events with title, time, location, "
                    "and attendees."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "calendar_id": {
                            "type": "string",
                            "description": (
                                "Calendar ID to query. Defaults to 'primary'."
                            ),
                            "default": "primary",
                        },
                    },
                    "required": [],
                },
                category="productivity",
            ),
            ToolSpec(
                name="calendar_search_events",
                description=(
                    "Search Google Calendar events by keyword. "
                    "Matches against event titles, descriptions, and locations."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Search term to match against event fields",
                        },
                        "max_results": {
                            "type": "integer",
                            "description": "Maximum number of events to return",
                            "default": 20,
                        },
                        "calendar_id": {
                            "type": "string",
                            "description": (
                                "Calendar ID to search. Defaults to 'primary'."
                            ),
                            "default": "primary",
                        },
                    },
                    "required": ["query"],
                },
                category="productivity",
            ),
            ToolSpec(
                name="calendar_next_meeting",
                description=(
                    "Find the next upcoming meeting on the user's Google Calendar. "
                    "Returns title, start time, location, and attendees."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "calendar_id": {
                            "type": "string",
                            "description": (
                                "Calendar ID to query. Defaults to 'primary'."
                            ),
                            "default": "primary",
                        },
                    },
                    "required": [],
                },
                category="productivity",
            ),
        ]
