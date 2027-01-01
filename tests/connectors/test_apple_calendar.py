"""Integration tests for the Apple Calendar connector and its agent tools."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from alp.connectors import _apple
from alp.connectors import apple_calendar as calendar_module
from alp.connectors.apple_calendar import (
    AppleCalendarConnector,
    _to_apple_ts,
)
from tests.connectors.apple_fakes import (
    FakeScripts,
    new_york_zone,
    run_tool,
    tool_flags,
)


@pytest.fixture
def new_york_time(monkeypatch):
    yield from new_york_zone(monkeypatch)


def _make_calendar_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE Calendar (ROWID INTEGER PRIMARY KEY, title TEXT, color TEXT);
        CREATE TABLE CalendarItem (
            ROWID INTEGER PRIMARY KEY, summary TEXT, description TEXT,
            start_date REAL, end_date REAL, all_day INTEGER, start_tz TEXT,
            location_id INTEGER, has_attendees INTEGER, last_modified REAL,
            UUID TEXT, calendar_id INTEGER, hidden INTEGER
        );
        CREATE TABLE Location (ROWID INTEGER PRIMARY KEY, title TEXT, address TEXT);
        CREATE TABLE OccurrenceCache (
            event_id INTEGER, calendar_id INTEGER,
            occurrence_start_date REAL, occurrence_end_date REAL
        );
        INSERT INTO Calendar VALUES (1, 'Work', '#123456');
        """
    )
    return conn


def _insert_event(conn, *, rowid, summary, start, end, tz="UTC", uuid=None):
    conn.execute(
        """INSERT INTO CalendarItem VALUES
        (?, ?, '', ?, ?, 0, ?, NULL, 0, ?, ?, 1, 0)""",
        (
            rowid,
            summary,
            _to_apple_ts(start),
            _to_apple_ts(end),
            tz,
            _to_apple_ts(start),
            uuid or f"event-{rowid}",
        ),
    )


def test_missing_database_raises(tmp_path):
    """A store ALP cannot find or read is an error, not an empty sync."""
    connector = AppleCalendarConnector(db_path=str(tmp_path / "missing.sqlite"))
    with pytest.raises(_apple.AppleError, match="not found"):
        list(connector.sync())


def test_unreadable_database_names_full_disk_access(tmp_path, monkeypatch):
    db = tmp_path / "calendar.sqlite"
    _make_calendar_db(db).close()

    def refuse(*args, **kwargs):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(_apple.sqlite3, "connect", refuse)
    with pytest.raises(_apple.AppleError, match="Full Disk Access"):
        list(AppleCalendarConnector(db_path=str(db)).sync())


def test_timezone_is_converted_before_display(tmp_path):
    db = tmp_path / "calendar.sqlite"
    conn = _make_calendar_db(db)
    now = datetime.now(UTC)
    start = (now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    _insert_event(
        conn,
        rowid=1,
        summary="Berlin meeting",
        start=start,
        end=start + timedelta(hours=1),
        tz="Europe/Berlin",
    )
    conn.commit()
    conn.close()

    document = list(AppleCalendarConnector(db_path=str(db)).sync())[0]
    local_start = start.astimezone(ZoneInfo("Europe/Berlin"))
    assert local_start.strftime("%-I:%M %p") in document.content
    assert document.metadata["start"] == local_start.isoformat()


def test_recurring_master_outside_window_yields_distinct_occurrences(tmp_path):
    db = tmp_path / "calendar.sqlite"
    conn = _make_calendar_db(db)
    now = datetime.now(UTC)
    master = now - timedelta(days=90)
    _insert_event(
        conn,
        rowid=1,
        summary="Weekly standup",
        start=master,
        end=master + timedelta(hours=1),
        uuid="weekly",
    )
    for offset in (1, 3):
        start = now + timedelta(days=offset)
        conn.execute(
            "INSERT INTO OccurrenceCache VALUES (1, 1, ?, ?)",
            (_to_apple_ts(start), _to_apple_ts(start + timedelta(hours=1))),
        )
    conn.commit()
    conn.close()

    documents = list(AppleCalendarConnector(db_path=str(db)).sync())
    assert [document.title for document in documents] == [
        "Weekly standup",
        "Weekly standup",
    ]
    assert len({document.doc_id for document in documents}) == 2


def test_recurring_master_is_not_duplicated_by_same_start_occurrence(tmp_path):
    db = tmp_path / "calendar.sqlite"
    conn = _make_calendar_db(db)
    now = datetime.now(UTC)
    start = now + timedelta(hours=1)
    _insert_event(
        conn,
        rowid=1,
        summary="Weekly standup",
        start=start,
        end=start + timedelta(hours=1),
        uuid="weekly",
    )
    conn.execute(
        "INSERT INTO OccurrenceCache VALUES (1, 1, ?, ?)",
        (_to_apple_ts(start), _to_apple_ts(start + timedelta(hours=1))),
    )
    conn.commit()
    conn.close()

    documents = list(AppleCalendarConnector(db_path=str(db)).sync())

    assert [document.title for document in documents] == ["Weekly standup"]
    assert documents[0].doc_id.startswith("apple_calendar:weekly:")


def _calendar_with_planning(tmp_path):
    db = tmp_path / "calendar.sqlite"
    conn = _make_calendar_db(db)
    now = datetime.now(UTC)
    _insert_event(
        conn,
        rowid=1,
        summary="Planning session",
        start=now + timedelta(hours=1),
        end=now + timedelta(hours=2),
    )
    _insert_event(
        conn,
        rowid=2,
        summary="100% review_final",
        start=now + timedelta(days=2),
        end=now + timedelta(days=2, hours=1),
    )
    conn.execute("INSERT INTO Calendar VALUES (2, 'Home', '#654321')")
    conn.commit()
    conn.close()
    return AppleCalendarConnector(db_path=str(db))


def test_since_naive_is_local_time(tmp_path, new_york_time):
    """Regression: a naive since was read as UTC instead of local time."""
    db = tmp_path / "calendar.sqlite"
    conn = _make_calendar_db(db)
    start = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)
    _insert_event(
        conn, rowid=1, summary="Standup", start=start, end=start + timedelta(hours=1)
    )
    conn.commit()
    conn.close()
    connector = AppleCalendarConnector(db_path=str(db))
    # last_modified == start in the fixture. One minute before it, in New York
    # wall-clock time, must still include the event.
    naive_before = (start - timedelta(minutes=1)).astimezone().replace(tzinfo=None)
    assert [d.title for d in connector.sync(since=naive_before)] == ["Standup"]
    naive_after = (start + timedelta(minutes=1)).astimezone().replace(tzinfo=None)
    assert list(connector.sync(since=naive_after)) == []
    assert list(connector.sync(since=start + timedelta(minutes=1))) == []


def test_events_that_enter_the_window_later_are_indexed(tmp_path, index, monkeypatch):
    """Regression: the window moves, but every event last changed before the
    last sync was skipped. An event entered more than a week ahead, and every
    later occurrence of a series, was never indexed."""
    db = tmp_path / "calendar.sqlite"
    conn = _make_calendar_db(db)
    start = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
    hour = timedelta(hours=1)
    _insert_event(conn, rowid=1, summary="Offsite", start=start, end=start + hour)
    _insert_event(
        conn, rowid=2, summary="Weekly", start=start, end=start + hour, uuid="weekly"
    )
    # Both were entered in October; the offsite is ten days ahead.
    conn.execute("UPDATE CalendarItem SET last_modified = ?", (_to_apple_ts(start),))
    conn.execute(
        "UPDATE CalendarItem SET start_date = ? WHERE ROWID = 1",
        (_to_apple_ts(start + timedelta(days=10)),),
    )
    conn.execute(
        "UPDATE CalendarItem SET start_date = ? WHERE ROWID = 2",
        (_to_apple_ts(start - timedelta(days=90)),),
    )
    for week in (1, 2):
        at = start + timedelta(days=7 * week - 2)
        conn.execute(
            "INSERT INTO OccurrenceCache VALUES (2, 1, ?, ?)",
            (_to_apple_ts(at), _to_apple_ts(at + hour)),
        )
    conn.commit()
    conn.close()
    connector = AppleCalendarConnector(db_path=str(db))
    index.set_clock(monkeypatch, calendar_module)

    index.now = start + hour
    index.sync(connector)
    assert index.titles() == ["Weekly"]

    index.now = start + timedelta(days=6)
    index.sync(connector)
    assert index.titles() == ["Offsite", "Weekly", "Weekly"]
    assert index.sync(connector) == 0


def test_an_event_icloud_delivers_late_is_indexed(tmp_path, index):
    """An event entered on the phone before a sync can reach this Mac after it."""
    db = tmp_path / "calendar.sqlite"
    _make_calendar_db(db).close()
    connector = AppleCalendarConnector(db_path=str(db))
    index.sync(connector)

    conn = sqlite3.connect(db)
    now = datetime.now(UTC)
    _insert_event(
        conn,
        rowid=1,
        summary="Dentist",
        start=now - timedelta(hours=2),  # Also when it was last changed.
        end=now - timedelta(hours=1),
    )
    conn.commit()
    conn.close()
    index.sync(connector)

    assert index.titles() == ["Dentist"]


def test_tool_names_and_write_flags(tmp_path):
    assert tool_flags(AppleCalendarConnector(db_path=str(tmp_path / "x"))) == {
        "apple_calendar_upcoming": False,
        "apple_calendar_search": False,
        "apple_calendar_list_calendars": False,
        "apple_calendar_create_event": True,
    }


def test_upcoming_and_search_tools(tmp_path):
    connector = _calendar_with_planning(tmp_path)

    ok, content = run_tool(connector, "apple_calendar_upcoming", days_ahead=1)
    assert ok and [e["title"] for e in content["events"]] == ["Planning session"]
    assert content["events"][0]["calendar"] == "Work"
    ok, content = run_tool(connector, "apple_calendar_upcoming", calendar="home")
    assert ok and content["events"] == []

    ok, content = run_tool(connector, "apple_calendar_search", query="Planning")
    assert ok and content["events"][0]["title"] == "Planning session"
    # LIKE wildcards in the query are literal characters.
    ok, content = run_tool(connector, "apple_calendar_search", query="100%")
    assert [e["title"] for e in content["events"]] == ["100% review_final"]
    ok, content = run_tool(connector, "apple_calendar_search", query="v_e")
    assert content["events"] == []

    ok, content = run_tool(connector, "apple_calendar_list_calendars")
    assert ok and content == ["Home", "Work"]


def test_tools_report_an_unreadable_store(tmp_path):
    connector = AppleCalendarConnector(db_path=str(tmp_path / "missing.sqlite"))
    ok, content = run_tool(connector, "apple_calendar_search", query="x")
    assert not ok and "not found" in content


def test_create_event_timed_and_all_day(tmp_path, monkeypatch, new_york_time):
    fake = FakeScripts(
        {
            "create_event": {
                "uid": "E1",
                "title": "Dentist",
                "calendar": "Home",
                "start": "2026-12-10T14:00:00.000Z",
                "end": "2026-12-10T15:00:00.000Z",
                "all_day": False,
            }
        }
    )
    monkeypatch.setattr(calendar_module, "_calendar_api", fake)
    connector = AppleCalendarConnector(db_path=str(tmp_path / "x"))

    ok, content = run_tool(
        connector,
        "apple_calendar_create_event",
        title="Dentist",
        start="2026-12-10T09:00",
        calendar="Home",
        location="Main St",
    )
    assert ok and content["start"] == "2026-12-10T09:00-05:00"
    start_ms = int(datetime(2026, 12, 10, 14, tzinfo=UTC).timestamp() * 1000)
    assert fake.payloads("create_event")[-1] == {
        "title": "Dentist",
        "all_day": False,
        "start": {"ms": start_ms},
        "end": {"ms": start_ms + 3_600_000},
        "calendar": "Home",
        "location": "Main St",
    }

    run_tool(
        connector,
        "apple_calendar_create_event",
        title="Trip",
        start="2026-12-30",
        end="2027-01-02",
    )
    assert fake.payloads("create_event")[-1] == {
        "title": "Trip",
        "all_day": True,
        "start": {"date": [2026, 12, 30]},
        "end": {"date": [2027, 1, 3]},
    }


@pytest.mark.parametrize(
    "params, message",
    [
        ({"title": "x"}, "'start'"),
        ({"title": "x", "start": "2026-12-10", "end": "2026-12-10T10:00"}, "both"),
        (
            {"title": "x", "start": "2026-12-10T10:00", "end": "2026-12-10T09:00"},
            "after",
        ),
        ({"title": "x", "start": "2026-12-10", "end": "2026-12-09"}, "before"),
    ],
)
def test_create_event_rejects_bad_times(tmp_path, monkeypatch, params, message):
    fake = FakeScripts({"create_event": {}})
    monkeypatch.setattr(calendar_module, "_calendar_api", fake)
    connector = AppleCalendarConnector(db_path=str(tmp_path / "x"))
    ok, content = run_tool(connector, "apple_calendar_create_event", **params)
    assert not ok and message in content
    assert fake.payloads("create_event") == []
