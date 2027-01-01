"""Tests for AppleRemindersConnector (Reminders.app through JXA).

``_reminders_api`` is replaced by a fake; rows have the keys the real script
returns (checked against Reminders on macOS 27).
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from alp.connectors import _apple, _local_access
from alp.connectors import apple_reminders as module
from alp.connectors.apple_reminders import AppleRemindersConnector
from alp.core.registry import ConnectorRegistry
from tests.connectors.apple_fakes import (
    FakeScripts,
    fresh_opt_in,
    new_york_zone,
    raises_apple_error,
    refuse_subprocess,
    run_tool,
    tool_flags,
)


@pytest.fixture
def new_york_time(monkeypatch):
    yield from new_york_zone(monkeypatch)


@pytest.fixture
def no_osascript(monkeypatch):
    refuse_subprocess(monkeypatch)


@pytest.fixture(autouse=True)
def _not_connected():
    yield from fresh_opt_in("apple_reminders")


_UUID_A = "11111111-2222-3333-4444-555555555555"
_UUID_B = "66666666-7777-8888-9999-000000000000"


def _row(**overrides):
    row = {
        "id": f"x-apple-reminder://{_UUID_A}",
        "list": "Groceries",
        "name": "Buy milk",
        "body": "Oat milk",
        "completed": False,
        "completion_date": None,
        "due_date": "2026-12-10T17:00:00.000Z",
        "allday_due_date": None,
        "priority": 1,
        "flagged": True,
        "creation_date": "2026-12-01T08:00:00.000Z",
        "modification_date": "2026-12-05T08:00:00.000Z",
    }
    row.update(overrides)
    return row


_NO_DATES = {"creation_date": None, "modification_date": None}

_ROWS = [
    _row(),
    _row(
        id=f"x-apple-reminder://{_UUID_B}",
        list="Work",
        name="File taxes",
        body="",
        completed=True,
        completion_date="2026-11-20T10:00:00.000Z",
        due_date="2026-11-15T23:00:00.000Z",
        allday_due_date="2026-11-15T23:00:00.000Z",
        priority=9,
        flagged=False,
        modification_date="2026-11-20T10:00:00.000Z",
    ),
]


@pytest.fixture
def scripts(monkeypatch):
    def reminders(payload):
        completed = payload.get("completed")
        return [
            row for row in _ROWS if completed is None or row["completed"] == completed
        ]

    fake = FakeScripts(
        {
            "reminders": reminders,
            "lists": [
                {"id": "L1", "name": "Groceries", "open": 1, "is_default": True},
                {"id": "L2", "name": "Work", "open": 0, "is_default": False},
            ],
            "create": {
                "id": f"x-apple-reminder://{_UUID_A}",
                "title": "Call Ada",
                "list": "Work",
                "completed": False,
            },
            "update": lambda payload: {
                "id": payload["id"],
                "title": "Buy milk",
                "list": "Groceries",
                "completed": payload.get("completed", False),
            },
        }
    )
    monkeypatch.setattr(module, "_reminders_api", fake)
    return fake


def test_registered_and_identity():
    ConnectorRegistry.register_value("apple_reminders", AppleRemindersConnector)
    cls = ConnectorRegistry.get("apple_reminders")
    assert cls.connector_id == "apple_reminders"
    assert cls.display_name == "Apple Reminders"
    assert cls.auth_type == "local"


def test_is_connected_is_cheap(no_osascript, monkeypatch):
    monkeypatch.setattr(_apple, "is_macos", lambda: True)
    monkeypatch.setattr(_apple, "app_installed", lambda name: name == "Reminders")
    assert AppleRemindersConnector().is_connected() is False  # never connected
    _local_access.grant("apple_reminders")
    assert AppleRemindersConnector().is_connected() is True
    monkeypatch.setattr(_apple, "is_macos", lambda: False)
    assert AppleRemindersConnector().is_connected() is False


def test_sync_yields_every_reminder_as_a_task(scripts):
    docs = list(AppleRemindersConnector().sync())

    assert [d.doc_id for d in docs] == [
        f"apple_reminders:{_UUID_A}",
        f"apple_reminders:{_UUID_B}",
    ]
    milk, taxes = docs
    assert scripts.payloads("reminders") == [{}]  # open and completed
    assert milk.source == "apple_reminders" and milk.doc_type == "task"
    assert milk.source_id == _UUID_A
    assert milk.title == "Buy milk"
    assert milk.channel == "Groceries"
    assert milk.timestamp == datetime(2026, 12, 5, 8, 0, tzinfo=UTC)
    assert "Priority: high" in milk.content
    assert "Flagged: yes" in milk.content
    assert "Status: open" in milk.content
    assert "Notes: Oat milk" in milk.content
    assert milk.metadata["priority"] == "high"
    assert milk.metadata["completed"] is False
    assert taxes.metadata["all_day"] is True
    assert taxes.metadata["priority"] == "low"
    assert "Status: completed" in taxes.content
    assert "(all day)" in taxes.content
    status = AppleRemindersConnector()
    list(status.sync())
    assert status.sync_status().items_synced == 2
    assert status.sync_status().last_sync.tzinfo is not None


def test_sync_since_aware_and_naive(scripts, new_york_time):
    aware = datetime(2026, 12, 1, tzinfo=UTC)
    assert [d.title for d in AppleRemindersConnector().sync(since=aware)] == [
        "Buy milk"
    ]
    # Naive is New York local time: 2026-12-05 02:59 local is 07:59 UTC, so
    # the milk reminder (modified 08:00 UTC) is still new.
    naive = datetime(2026, 12, 5, 2, 59)
    assert [d.title for d in AppleRemindersConnector().sync(since=naive)] == [
        "Buy milk"
    ]
    # 03:01 local is 08:01 UTC: nothing is newer.
    assert list(AppleRemindersConnector().sync(since=datetime(2026, 12, 5, 3, 1))) == []


def test_a_change_icloud_delivers_late_is_indexed(scripts, index):
    """Regression: a reminder changed on the phone before a sync that reached
    this Mac after it was older than that sync, so it was never indexed."""
    connector = AppleRemindersConnector()
    index.sync(connector)
    assert index.sync(connector) == 0

    scripts.answers["reminders"] = [
        _row(name="Buy oat milk", modification_date="2026-12-06T08:00:00.000Z"),
        _ROWS[1],
        _row(
            id="x-apple-reminder://99999999-7777-8888-9999-000000000000",
            name="Call the dentist",
            modification_date="2026-12-04T08:00:00.000Z",
        ),
    ]
    index.sync(connector)

    assert index.titles() == ["Buy oat milk", "Call the dentist", "File taxes"]


def test_cursor_lists_only_reminders_that_still_exist(scripts):
    connector = AppleRemindersConnector()
    list(connector.sync())
    everything = connector.sync_status().cursor
    assert list(connector.sync(cursor=everything)) == []

    scripts.answers["reminders"] = [_ROWS[0], _row(id=_ROWS[1]["id"], **_NO_DATES)]
    assert len(list(connector.sync(cursor=everything))) == 1
    # Without a date nothing tells whether it changed: it is read every time.
    assert len(list(connector.sync(cursor=connector.sync_status().cursor))) == 1

    scripts.answers["reminders"] = [_ROWS[0]]
    list(connector.sync(cursor=everything))
    assert _UUID_B not in connector.sync_status().cursor


def test_sync_raises_when_reminders_refuses(monkeypatch):
    fake = FakeScripts(
        {"reminders": raises_apple_error("ALP is not allowed to control Reminders.")}
    )
    monkeypatch.setattr(module, "_reminders_api", fake)
    connector = AppleRemindersConnector()
    with pytest.raises(_apple.AppleError, match="not allowed"):
        list(connector.sync())
    assert connector.sync_status().state == "error"


def test_tool_names_and_write_flags():
    assert tool_flags(AppleRemindersConnector()) == {
        "apple_reminders_list_lists": False,
        "apple_reminders_search": False,
        "apple_reminders_create": True,
        "apple_reminders_update": True,
        "apple_reminders_complete": True,
    }


def test_list_lists(scripts):
    ok, content = run_tool(AppleRemindersConnector(), "apple_reminders_list_lists")
    assert ok
    assert content == [
        {"name": "Groceries", "open_reminders": 1, "default": True},
        {"name": "Work", "open_reminders": 0, "default": False},
    ]


def test_search_defaults_to_open_and_filters(scripts):
    connector = AppleRemindersConnector()
    ok, content = run_tool(connector, "apple_reminders_search", query="MILK")
    assert ok and content["count"] == 1
    assert content["reminders"][0]["id"] == _UUID_A
    assert scripts.payloads("reminders")[-1] == {"completed": False}

    ok, content = run_tool(
        connector, "apple_reminders_search", completed=True, list="work"
    )
    assert [r["title"] for r in content["reminders"]] == ["File taxes"]
    assert content["reminders"][0]["completed_at"]

    ok, content = run_tool(connector, "apple_reminders_search", list="Nope")
    assert content["count"] == 0


def test_search_due_window(scripts, new_york_time):
    connector = AppleRemindersConnector()
    # Due 2026-12-10 17:00 UTC = 12:00 in New York.
    ok, content = run_tool(
        connector,
        "apple_reminders_search",
        due_after="2026-12-10",
        due_before="2026-12-10",
    )
    assert ok and content["count"] == 1
    ok, content = run_tool(connector, "apple_reminders_search", due_before="2026-12-09")
    assert content["count"] == 0
    ok, content = run_tool(
        connector, "apple_reminders_search", due_after="2026-12-10T12:30"
    )
    assert content["count"] == 0
    ok, content = run_tool(connector, "apple_reminders_search", due_after="soon")
    assert not ok and "due_after" in content


def test_create_sends_typed_values(scripts, new_york_time):
    connector = AppleRemindersConnector()
    ok, content = run_tool(
        connector,
        "apple_reminders_create",
        title="Call Ada",
        list="Work",
        due="2026-12-24",
        priority="medium",
        flagged=True,
        notes="About the launch",
    )
    assert ok and content["id"] == _UUID_A
    assert scripts.payloads("create")[-1] == {
        "title": "Call Ada",
        "list": "Work",
        "due": {"date": [2026, 12, 24]},
        "priority": 5,
        "flagged": True,
        "notes": "About the launch",
    }
    run_tool(connector, "apple_reminders_create", title="Ping", due="2026-12-24T09:30")
    # 09:30 New York is 14:30 UTC.
    assert scripts.payloads("create")[-1]["due"] == {
        "ms": int(datetime(2026, 12, 24, 14, 30, tzinfo=UTC).timestamp() * 1000)
    }


@pytest.mark.parametrize(
    "params, message",
    [
        ({}, "'title'"),
        ({"title": "x", "priority": "urgent"}, "priority"),
        ({"title": "x", "flagged": "yes"}, "flagged"),
        ({"title": "x", "notes": "n" * 20_001}, "notes"),
    ],
)
def test_create_rejects_bad_arguments(scripts, params, message):
    ok, content = run_tool(
        AppleRemindersConnector(), "apple_reminders_create", **params
    )
    assert not ok and message in content
    assert scripts.payloads("create") == []


def test_update_and_complete(scripts):
    connector = AppleRemindersConnector()
    ok, content = run_tool(
        connector, "apple_reminders_update", id=_UUID_A, title="Buy oat milk"
    )
    assert ok
    assert scripts.payloads("update")[-1] == {
        "id": f"x-apple-reminder://{_UUID_A}",
        "title": "Buy oat milk",
    }
    run_tool(connector, "apple_reminders_update", id=_UUID_A, clear_due=True)
    assert scripts.payloads("update")[-1]["clear_due"] is True

    ok, content = run_tool(connector, "apple_reminders_complete", id=_UUID_A)
    assert ok and content["completed"] is True and content["id"] == _UUID_A
    run_tool(
        connector,
        "apple_reminders_complete",
        id=f"x-apple-reminder://{_UUID_A}",
        completed=False,
    )
    assert scripts.payloads("update")[-1] == {
        "id": f"x-apple-reminder://{_UUID_A}",
        "completed": False,
    }


@pytest.mark.parametrize(
    "params, message",
    [
        ({"id": _UUID_A}, "Nothing to change"),
        ({"id": "../../etc"}, "'id'"),
        ({"id": _UUID_A, "due": "2026-12-01", "clear_due": True}, "not both"),
    ],
)
def test_update_rejects_bad_arguments(scripts, params, message):
    ok, content = run_tool(
        AppleRemindersConnector(), "apple_reminders_update", **params
    )
    assert not ok and message in content
    assert scripts.payloads("update") == []


def test_tool_shows_script_errors(monkeypatch):
    fake = FakeScripts({"update": raises_apple_error('No reminder has the id "x".')})
    monkeypatch.setattr(module, "_reminders_api", fake)
    ok, content = run_tool(
        AppleRemindersConnector(), "apple_reminders_complete", id=_UUID_B
    )
    assert not ok and content == 'No reminder has the id "x".'
