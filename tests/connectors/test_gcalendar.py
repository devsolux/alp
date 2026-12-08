"""Tests for GCalendarConnector: Google Calendar through Google's Calendar MCP server.

The MCP session is replaced with FakeGoogleMcp; no network access is needed.
Payload shapes follow the ``outputSchema`` of ``list_calendars``,
``list_events`` and ``respond_to_event`` on ``calendarmcp.googleapis.com``.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

import alp.connectors.gcalendar as gcal_mod
from alp.connectors.gcalendar import GCalendarConnector, _event_start
from alp.connectors.google_mcp import GoogleMcpToolError, clear_agent_tool_cache
from alp.connectors.oauth import ReconnectRequiredError
from alp.core.registry import ConnectorRegistry
from tests.connectors.google_mcp_fake import FakeGoogleMcp, mcp_tool

_EVENT = {
    "id": "evt1",
    "summary": "Sprint Planning",
    "description": "Review sprint goals and capacity.",
    "start": {"dateTime": "2026-11-16T10:00:00Z"},
    "end": {"dateTime": "2026-11-16T11:00:00Z"},
    "attendees": [
        {"email": "Alice@co.com", "displayName": "Alice"},
        {
            "email": "bob@co.com",
            "displayName": "Bob",
            "self": True,
            "responseStatus": "needsAction",
        },
    ],
    "location": "Room 3",
    "organizer": {"email": "alice@co.com", "displayName": "Alice"},
    "htmlLink": "https://calendar.google.com/event?eid=evt1",
    "conferenceData": {"videoEntryPoint": {"uri": "https://meet.google.com/abc"}},
}


@pytest.fixture(autouse=True)
def _no_shared_google_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "alp.connectors.oauth._SHARED_GOOGLE_CREDENTIALS_PATH",
        str(tmp_path / "google_shared.json"),
    )


@pytest.fixture()
def creds(tmp_path: Path) -> str:
    path = tmp_path / "gcalendar.json"
    path.write_text(json.dumps({"access_token": "ya29.token"}), encoding="utf-8")
    return str(path)


@pytest.fixture()
def use_fake(monkeypatch: pytest.MonkeyPatch):
    def install(fake: FakeGoogleMcp) -> FakeGoogleMcp:
        monkeypatch.setattr(gcal_mod, "_calendar_mcp", lambda _path: fake)
        return fake

    return install


def test_registry_and_identity() -> None:
    ConnectorRegistry.register_value("gcalendar", GCalendarConnector)
    assert ConnectorRegistry.get("gcalendar") is GCalendarConnector
    connector = GCalendarConnector()
    assert connector.connector_id == "gcalendar"
    assert connector.display_name == "Google Calendar"
    assert connector.auth_type == "oauth"


def test_agent_tools_are_the_calendar_servers_tools(creds: str, use_fake) -> None:
    clear_agent_tool_cache()
    use_fake(
        FakeGoogleMcp(
            tools=[
                mcp_tool("list_events", read_only=True),
                mcp_tool("create_event", read_only=False),
                mcp_tool("respond_to_event", read_only=False),
            ]
        )
    )

    tools = GCalendarConnector(credentials_path=creds).agent_tools()

    assert {t.spec.name: t.writes for t in tools} == {
        "gcalendar_list_events": False,
        "gcalendar_create_event": True,
        "gcalendar_respond_to_event": True,
    }
    clear_agent_tool_cache()


def test_agent_tools_need_a_stored_token(tmp_path: Path, use_fake) -> None:
    fake = use_fake(FakeGoogleMcp(tools=[mcp_tool("list_events")]))
    connector = GCalendarConnector(credentials_path=str(tmp_path / "gcalendar.json"))
    assert connector.agent_tools() == []
    assert fake.list_calls == 0


def test_connection_state_and_disconnect(tmp_path: Path) -> None:
    path = tmp_path / "gcalendar.json"
    connector = GCalendarConnector(credentials_path=str(path))
    assert connector.is_connected() is False
    assert connector.auth_url() == "https://console.cloud.google.com/apis/credentials"
    path.write_text(json.dumps({"access_token": "ya29.token"}))
    assert connector.is_connected() is True
    connector.disconnect()
    assert not path.exists()
    assert connector.is_connected() is False


def test_sync_yields_one_document_per_event(creds: str, use_fake) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "list_calendars": {"calendars": [{"id": "primary"}]},
                "list_events": {"events": [_EVENT]},
            }
        )
    )

    docs = list(GCalendarConnector(credentials_path=creds).sync())

    assert len(docs) == 1
    doc = docs[0]
    assert doc.doc_id == "gcalendar:evt1"
    assert doc.source == "gcalendar"
    assert doc.source_id == "evt1"
    assert doc.doc_type == "event"
    assert doc.title == "Sprint Planning"
    assert doc.author == "alice@co.com"
    assert doc.participants == ["alice@co.com", "bob@co.com"]
    assert doc.timestamp == datetime(2026, 11, 16, 10, 0, tzinfo=UTC)
    assert doc.url == "https://calendar.google.com/event?eid=evt1"
    assert doc.metadata == {
        "calendar_id": "primary",
        "event_id": "evt1",
        "response_status": "needsAction",
    }
    assert doc.content.splitlines() == [
        "Title: Sprint Planning",
        "When: 2026-11-16T10:00:00Z – 2026-11-16T11:00:00Z",
        "Location: Room 3",
        "Organizer: Alice",
        "Attendees: Alice, Bob",
        "Video call: https://meet.google.com/abc",
        "Description: Review sprint goals and capacity.",
    ]
    assert fake.closed is True
    assert all(read_only for _, _, read_only in fake.calls)


def test_sync_window_starts_at_since_in_utc(creds: str, use_fake) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "list_calendars": {"calendars": [{"id": "primary"}]},
                "list_events": {"events": []},
            }
        )
    )
    since = datetime(2026, 11, 20, 9, 30, tzinfo=timezone(timedelta(hours=2)))

    list(GCalendarConnector(credentials_path=creds).sync(since=since))

    (args,) = fake.args_of("list_events")
    assert args["calendarId"] == "primary"
    assert args["startTime"] == "2026-11-20T07:30:00"
    assert args["timeZone"] == "UTC"
    assert args["pageSize"] == 250
    end = datetime.fromisoformat(args["endTime"]).replace(tzinfo=UTC)
    assert end - datetime.now(UTC) > timedelta(days=364)


def test_sync_accepts_a_naive_local_since(creds: str, use_fake) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "list_calendars": {"calendars": [{"id": "primary"}]},
                "list_events": {"events": []},
            }
        )
    )
    since = datetime(2026, 11, 20, 9, 30)

    list(GCalendarConnector(credentials_path=creds).sync(since=since))

    expected = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S")
    assert fake.args_of("list_events")[0]["startTime"] == expected


def test_sync_without_since_looks_back_one_day(creds: str, use_fake) -> None:
    fake = use_fake(
        FakeGoogleMcp(
            {
                "list_calendars": {"calendars": [{"id": "primary"}]},
                "list_events": {"events": []},
            }
        )
    )

    list(GCalendarConnector(credentials_path=creds).sync())

    start = datetime.fromisoformat(fake.args_of("list_events")[0]["startTime"])
    lookback = datetime.now(UTC) - start.replace(tzinfo=UTC)
    assert timedelta(hours=23) < lookback < timedelta(hours=25)


def test_sync_pages_calendars_and_events_and_skips_cancelled(
    creds: str, use_fake
) -> None:
    def events(args: dict) -> dict:
        if args["calendarId"] == "work":
            return {"events": [{**_EVENT, "id": "w1"}]}
        if args.get("pageToken") == "e2":
            return {"events": [{**_EVENT, "id": "p2"}]}
        return {
            "events": [
                {**_EVENT, "id": "p1"},
                {**_EVENT, "id": "gone", "status": "cancelled"},
            ],
            "nextPageToken": "e2",
        }

    fake = use_fake(
        FakeGoogleMcp(
            {
                "list_calendars": [
                    {"calendars": [{"id": "primary"}], "nextPageToken": "c2"},
                    {"calendars": [{"id": "work"}, {"id": "primary"}]},
                ],
                "list_events": events,
            }
        )
    )
    connector = GCalendarConnector(credentials_path=creds)

    docs = list(connector.sync(cursor="ignored"))

    assert [d.source_id for d in docs] == ["p1", "p2", "w1"]
    assert [d.metadata["calendar_id"] for d in docs] == ["primary", "primary", "work"]
    assert [a.get("pageToken") for a in fake.args_of("list_calendars")] == [None, "c2"]
    # Page tokens belong to one calendar, so none is reported as a cursor.
    assert connector.sync_status().cursor is None
    assert connector.sync_status().items_synced == 3


def test_a_calendar_that_refuses_listing_is_skipped(creds: str, use_fake) -> None:
    def events(args: dict) -> dict | Exception:
        if args["calendarId"] == "holidays":
            return GoogleMcpToolError("Google Calendar", "list_events", "forbidden")
        return {"events": [_EVENT]}

    use_fake(
        FakeGoogleMcp(
            {
                "list_calendars": {
                    "calendars": [{"id": "holidays"}, {"id": "primary"}]
                },
                "list_events": events,
            }
        )
    )

    docs = list(GCalendarConnector(credentials_path=creds).sync())

    assert [d.doc_id for d in docs] == ["gcalendar:evt1"]


def test_sync_fails_when_every_calendar_fails(creds: str, use_fake) -> None:
    use_fake(
        FakeGoogleMcp(
            {
                "list_calendars": {"calendars": [{"id": "primary"}]},
                "list_events": GoogleMcpToolError(
                    "Google Calendar", "list_events", "backend error"
                ),
            }
        )
    )

    with pytest.raises(GoogleMcpToolError, match="backend error"):
        list(GCalendarConnector(credentials_path=creds).sync())


def test_auth_errors_stop_the_sync(creds: str, use_fake) -> None:
    use_fake(
        FakeGoogleMcp(
            {"list_calendars": ReconnectRequiredError("Google Calendar", "expired")}
        )
    )

    with pytest.raises(ReconnectRequiredError):
        list(GCalendarConnector(credentials_path=creds).sync())


@pytest.mark.parametrize(
    ("start", "expected"),
    [
        ({"dateTime": "2026-11-16T10:00:00+02:00"}, datetime(2026, 11, 16, 8, 0)),
        (
            {"dateTime": "2026-07-01T09:00:00", "timeZone": "Europe/Berlin"},
            datetime(2026, 7, 1, 7, 0),
        ),
        (
            {"dateTime": "2026-07-01T09:00:00", "timeZone": "Nowhere/City"},
            datetime(2026, 7, 1, 9, 0),
        ),
        ({"date": "2026-05-26"}, datetime(2026, 5, 26)),
    ],
)
def test_event_start_is_aware_utc(start: dict, expected: datetime) -> None:
    assert _event_start({"start": start}) == expected.replace(tzinfo=UTC)


@pytest.mark.parametrize(
    ("method", "status"),
    [("accept_event", "accepted"), ("decline_event", "declined")],
)
def test_rsvp_calls_respond_to_event(
    creds: str, use_fake, method: str, status: str
) -> None:
    fake = use_fake(FakeGoogleMcp({"respond_to_event": {}}))
    connector = GCalendarConnector(credentials_path=creds)

    getattr(connector, method)("gcalendar:evt1", "work")

    assert fake.calls == [
        (
            "respond_to_event",
            {"eventId": "evt1", "calendarId": "work", "responseStatus": status},
            False,
        )
    ]
    assert fake.closed is True


def test_rsvp_defaults_to_the_primary_calendar(creds: str, use_fake) -> None:
    fake = use_fake(FakeGoogleMcp({"respond_to_event": {}}))

    GCalendarConnector(credentials_path=creds).accept_event("evt1")

    assert fake.args_of("respond_to_event")[0]["calendarId"] == "primary"


def test_rsvp_needs_an_event_id(creds: str, use_fake) -> None:
    fake = use_fake(FakeGoogleMcp({"respond_to_event": {}}))

    with pytest.raises(ValueError, match="event id is required"):
        GCalendarConnector(credentials_path=creds).decline_event("gcalendar:")
    assert fake.calls == []


def test_rest_api_helpers_are_gone() -> None:
    for name in (
        "_GCAL_API_BASE",
        "_gcal_api_calendars_list",
        "_gcal_api_events_list",
        "_parse_event_timestamp",
    ):
        assert not hasattr(gcal_mod, name), name
