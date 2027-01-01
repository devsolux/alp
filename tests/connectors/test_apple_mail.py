"""Tests for AppleMailConnector (Mail.app through JXA).

``_mail_api`` is replaced by a fake. Rows carry the fields the scripts read
from Mail's ``message`` class.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest

from alp.connectors import _apple, _local_access
from alp.connectors import apple_mail as module
from alp.connectors.apple_mail import AppleMailConnector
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
    yield from fresh_opt_in("apple_mail")


def _message(**overrides):
    row = {
        "id": 4711,
        "message_id": "<abc123@example.com>",
        "subject": "Quarterly plan",
        "sender": "Ada Lovelace <ada@example.com>",
        "date_received": "2026-12-07T09:00:00.000Z",
        "date_sent": "2026-12-07T08:59:00.000Z",
        "read": False,
        "flagged": True,
        "mailbox": "INBOX",
        "account": "Work",
        "to": ["me@example.org"],
        "cc": ["Grace@Example.com"],
        "content": "Hi,\n\nhere is the plan.\n\nAda",
        "truncated": False,
    }
    row.update(overrides)
    return row


@pytest.fixture
def connector(tmp_path):
    (tmp_path / "Mail").mkdir()
    return AppleMailConnector(mail_dir=str(tmp_path / "Mail"), days_back=10)


def test_is_connected_is_cheap(connector, tmp_path, no_osascript, monkeypatch):
    monkeypatch.setattr(_apple, "is_macos", lambda: True)
    monkeypatch.setattr(_apple, "app_installed", lambda name: name == "Mail")
    assert connector.is_connected() is False  # the user never connected it
    _local_access.grant("apple_mail")
    assert connector.is_connected() is True
    missing = AppleMailConnector(mail_dir=str(tmp_path / "never-set-up"))
    assert missing.is_connected() is False
    monkeypatch.setattr(_apple, "is_macos", lambda: False)
    assert connector.is_connected() is False


def test_sync_walks_inbox_and_sent_in_windows(connector, monkeypatch):
    inbox = _message()
    sent = _message(
        id=12,
        message_id="<sent1@example.org>",
        subject="Re: Quarterly plan",
        sender="Me <me@example.org>",
        mailbox="Sent Messages",
        to=["ada@example.com"],
        cc=[],
    )

    def window(payload):
        start = datetime.fromtimestamp(payload["start_ms"] / 1000, tz=UTC)
        end = datetime.fromtimestamp(payload["end_ms"] / 1000, tz=UTC)
        row = inbox if payload["box"] == "inbox" else sent
        received = _apple.parse_js_date(row["date_received"])
        hit = start < received <= end
        return {"truncated": False, "messages": [row] if hit else [], "skipped": 0}

    fake = FakeScripts({"window": window})
    monkeypatch.setattr(module, "_mail_api", fake)
    monkeypatch.setattr(
        module, "datetime", _FrozenDatetime(datetime(2026, 12, 8, 12, tzinfo=UTC))
    )

    docs = list(connector.sync())

    assert [d.doc_id for d in docs] == [
        "apple_mail:abc123@example.com",
        "apple_mail:sent1@example.org",
    ]
    mail = docs[0]
    assert mail.source == "apple_mail" and mail.doc_type == "email"
    assert mail.source_id == "abc123@example.com"
    assert mail.title == "Quarterly plan"
    assert mail.author == "Ada Lovelace <ada@example.com>"
    assert mail.participants == [
        "ada@example.com",
        "me@example.org",
        "grace@example.com",
    ]
    assert mail.timestamp == datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
    assert mail.url == "message://%3Cabc123%40example.com%3E"
    assert mail.channel == "INBOX"
    assert mail.content.startswith("From: Ada Lovelace <ada@example.com>\n")
    assert "Subject: Quarterly plan\n\nHi," in mail.content
    assert mail.metadata["account"] == "Work"
    # 10 days in 7-day windows: two windows per mailbox.
    boxes = [payload["box"] for payload in fake.payloads("window")]
    assert boxes == ["inbox", "inbox", "sent", "sent"]
    first = fake.payloads("window")[0]
    assert first["max_chars"] == module._BODY_MAX_CHARS
    assert connector.sync_status().items_synced == 2


def test_sync_splits_a_crowded_window(connector, monkeypatch):
    calls = []

    def window(payload):
        calls.append(payload["end_ms"] - payload["start_ms"])
        if payload["end_ms"] - payload["start_ms"] > 2 * 86_400_000:
            return {"truncated": True, "count": 999, "messages": []}
        return {"truncated": False, "messages": [], "skipped": 0}

    monkeypatch.setattr(module, "_mail_api", FakeScripts({"window": window}))
    assert list(connector.sync(since=datetime.now(UTC) - timedelta(days=4))) == []
    assert len(calls) > 2  # split into smaller windows


def test_sync_since_naive_and_aware(connector, monkeypatch, new_york_time):
    starts = []

    def window(payload):
        starts.append(payload["start_ms"])
        return {"truncated": False, "messages": [], "skipped": 0}

    monkeypatch.setattr(module, "_mail_api", FakeScripts({"window": window}))
    recent = datetime.now(UTC) - timedelta(hours=3)
    list(connector.sync(since=recent))
    aware_start = starts[0]
    starts.clear()
    # The same instant as naive New York local time.
    list(connector.sync(since=recent.astimezone().replace(tzinfo=None)))
    assert starts[0] == aware_start


class _Mailbox:
    """Mail.app's answer to the ``window`` script for a changing mailbox."""

    def __init__(self) -> None:
        self.inbox: list[dict] = []
        self.read: list[int] = []  # Ids whose body a sync asked for.

    def add(self, mail_id: int, received: datetime, **fields) -> None:
        self.inbox.append(
            _message(
                id=mail_id,
                message_id=f"<{mail_id}@example.com>",
                subject=f"Mail {mail_id}",
                date_received=received.isoformat(),
                **fields,
            )
        )

    def __call__(self, payload):
        start, end = payload["start_ms"] / 1000, payload["end_ms"] / 1000
        rows = [
            row
            for row in (self.inbox if payload["box"] == "inbox" else [])
            if start < datetime.fromisoformat(row["date_received"]).timestamp() <= end
            and str(row["id"]) not in payload.get("known", ())
        ]
        if len(rows) > payload["limit"]:
            return {"truncated": True, "count": len(rows), "messages": []}
        self.read += [row["id"] for row in rows]
        return {"truncated": False, "messages": rows, "skipped": 0}


@pytest.fixture
def mailbox(monkeypatch):
    box = _Mailbox()
    box.scripts = FakeScripts({"window": box})
    monkeypatch.setattr(module, "_mail_api", box.scripts)
    return box


def test_mail_downloaded_after_the_last_sync_is_indexed(connector, mailbox, index):
    """Regression: "date received" is when the mail server got the message. One
    that Mail downloaded only after a sync was older than that sync, so it was
    never indexed."""
    now = datetime.now(UTC)
    mailbox.add(1, now - timedelta(days=3))
    mailbox.add(2, now - timedelta(hours=1))
    index.sync(connector)
    assert set(index.titles()) == {"Mail 1", "Mail 2"}

    mailbox.add(3, now - timedelta(hours=2))
    mailbox.add(4, now - timedelta(days=5))  # Moved out of Junk by the user.
    mailbox.add(5, now - timedelta(days=11))  # Before the days a sync covers.
    mailbox.read.clear()
    mailbox.scripts.calls.clear()
    index.sync(connector)

    assert set(index.titles()) == {"Mail 1", "Mail 2", "Mail 3", "Mail 4"}
    assert mailbox.read == [3, 4]  # No body is read twice.
    assert len(mailbox.scripts.calls) == 2  # One query each for Inbox and Sent.
    assert index.sync(connector) == 0


def test_a_gap_longer_than_the_days_a_sync_covers_is_read(
    connector, mailbox, index, monkeypatch
):
    index.set_clock(monkeypatch, module)
    index.now = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
    mailbox.add(1, index.now - timedelta(days=1))
    index.sync(connector)
    mailbox.add(2, index.now + timedelta(days=1))
    index.now += timedelta(days=40)
    index.sync(connector)

    assert set(index.titles()) == {"Mail 1", "Mail 2"}
    # The cursor forgets mail that is no longer listed.
    index.now += timedelta(days=40)
    index.sync(connector)
    assert index.checkpoint("apple_mail")["cursor"] == "{}"


def test_an_interrupted_first_sync_goes_on_where_it_stopped(
    connector, mailbox, index, monkeypatch
):
    now = datetime.now(UTC)
    for mail_id in range(60):  # Two windows of 60 messages each.
        mailbox.add(mail_id, now - timedelta(days=9, seconds=mail_id))
        mailbox.add(100 + mail_id, now - timedelta(days=1, seconds=mail_id))
    window = mailbox.scripts.answers["window"]

    def fail_in_sent(payload):
        if payload["box"] == "sent":
            raise _apple.AppleError("Mail did not answer in time.")
        return window(payload)

    mailbox.scripts.answers["window"] = fail_in_sent
    with pytest.raises(_apple.AppleError):
        index.sync(connector)
    mailbox.scripts.answers["window"] = window
    index.sync(connector)

    assert len(set(index.titles())) == 120
    # The checkpoint after 100 documents held the window that was finished.
    assert mailbox.read.count(0) == 1
    assert mailbox.read.count(100) == 2


def test_known_ids_are_split_over_scripts_that_can_hold_them(
    connector, mailbox, monkeypatch
):
    monkeypatch.setattr(module, "_KNOWN_LIMIT", 2)
    now = datetime.now(UTC)
    for mail_id in range(6):
        mailbox.add(mail_id, now - timedelta(days=mail_id, hours=1))
    list(connector.sync())
    mailbox.scripts.calls.clear()

    assert list(connector.sync(cursor=connector.sync_status().cursor)) == []
    sizes = [len(call["known"]) for call in mailbox.scripts.payloads("window")]
    assert sizes and max(sizes) <= 2


def test_sync_raises_when_mail_refuses(connector, monkeypatch):
    fake = FakeScripts(
        {"window": raises_apple_error("ALP is not allowed to control Mail.")}
    )
    monkeypatch.setattr(module, "_mail_api", fake)
    with pytest.raises(_apple.AppleError):
        list(connector.sync())
    assert connector.sync_status().state == "error"


def test_message_without_message_id_uses_mail_id(connector):
    document = connector._document(_message(message_id=""))
    assert document.doc_id == "apple_mail:mail-4711"
    assert document.url is None


def test_tool_names_and_write_flags(connector):
    assert tool_flags(connector) == {
        "apple_mail_search": False,
        "apple_mail_read_message": False,
        "apple_mail_create_draft": True,
        "apple_mail_set_status": True,
    }


def test_no_script_can_send_mail():
    for name, script in module.ALL_SCRIPTS.items():
        assert not re.search(r"\.send\s*\(|\bsend\s*\(", script), name


def test_search(connector, monkeypatch, new_york_time):
    fake = FakeScripts({"search": {"count": 1, "messages": [_message()]}})
    monkeypatch.setattr(module, "_mail_api", fake)
    ok, content = run_tool(
        connector,
        "apple_mail_search",
        query="plan",
        unread_only=True,
        after="2026-12-01",
        limit=500,
    )
    assert ok
    assert content["messages"][0] == {
        "message_id": 4711,
        "mailbox": "INBOX",
        "account": "Work",
        "subject": "Quarterly plan",
        "from": "Ada Lovelace <ada@example.com>",
        "to": ["me@example.org"],
        "date": "2026-12-07T04:00-05:00",
        "read": False,
        "flagged": True,
    }
    payload = fake.payloads("search")[0]
    assert payload["limit"] == 100
    assert payload["unread_only"] is True
    # Local midnight in New York is 05:00 UTC.
    assert payload["after_ms"] == int(
        datetime(2026, 12, 1, 5, tzinfo=UTC).timestamp() * 1000
    )


def test_read_message(connector, monkeypatch):
    fake = FakeScripts({"read": _message()})
    monkeypatch.setattr(module, "_mail_api", fake)
    ok, content = run_tool(
        connector, "apple_mail_read_message", message_id=4711, mailbox="INBOX"
    )
    assert ok and content["body"].startswith("Hi,")
    assert fake.payloads("read")[0] == {
        "id": 4711,
        "mailbox": "INBOX",
        "max_chars": module._READ_MAX_CHARS,
    }
    ok, content = run_tool(connector, "apple_mail_read_message", message_id="x")
    assert not ok and "message_id" in content


def test_create_draft_never_sends(connector, monkeypatch):
    fake = FakeScripts(
        {"draft": {"subject": "Hello", "saved_to": "Drafts", "sent": False}}
    )
    monkeypatch.setattr(module, "_mail_api", fake)
    ok, content = run_tool(
        connector,
        "apple_mail_create_draft",
        to=["Ada <ada@example.com>", "grace@example.com"],
        cc="Bob <bob@example.com>, carol@example.com",
        subject="Hello",
        body="Draft text",
    )
    assert ok and content["sent"] is False and "not sent" in content["note"]
    assert fake.payloads("draft")[0] == {
        "subject": "Hello",
        "to": ["ada@example.com", "grace@example.com"],
        "cc": ["bob@example.com", "carol@example.com"],
        "bcc": [],
        "body": "Draft text",
    }


@pytest.mark.parametrize(
    "params, message",
    [
        ({"subject": "x", "body": "y", "to": ["not an address"]}, "invalid address"),
        (
            {"subject": "x", "body": "y", "to": [f"u{i}@x.io" for i in range(51)]},
            "more than",
        ),
        ({"subject": "x", "body": 5}, "'body'"),
        ({"body": "y"}, "'subject'"),
        ({"subject": "x", "body": "y", "sender": "nobody"}, "sender"),
    ],
)
def test_create_draft_rejects_bad_arguments(connector, monkeypatch, params, message):
    fake = FakeScripts({"draft": {}})
    monkeypatch.setattr(module, "_mail_api", fake)
    ok, content = run_tool(connector, "apple_mail_create_draft", **params)
    assert not ok and message in content
    assert fake.payloads("draft") == []


def test_set_status(connector, monkeypatch):
    fake = FakeScripts({"set_status": _message(read=True)})
    monkeypatch.setattr(module, "_mail_api", fake)
    ok, content = run_tool(
        connector, "apple_mail_set_status", message_id=4711, read=True, account="Work"
    )
    assert ok and content["read"] is True
    assert fake.payloads("set_status")[0] == {
        "id": 4711,
        "account": "Work",
        "read": True,
    }
    ok, content = run_tool(connector, "apple_mail_set_status", message_id=4711)
    assert not ok and "read" in content


class _FrozenDatetime:
    """``datetime`` stand-in whose ``now`` is fixed (other calls pass through)."""

    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self, tz=None):
        return self._now if tz is not None else self._now.replace(tzinfo=None)

    def __getattr__(self, name):
        return getattr(datetime, name)
