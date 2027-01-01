"""Tests for IMessageConnector — local macOS Messages database connector.

All tests use a temporary SQLite database that mimics the real chat.db schema.
No actual macOS Messages database is required.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from alp.connectors import _local_access
from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry
from tests.connectors.apple_fakes import (
    fresh_opt_in,
    new_york_zone,
    run_tool,
    tool_flags,
)


@pytest.fixture
def new_york_time(monkeypatch):
    yield from new_york_zone(monkeypatch)


@pytest.fixture(autouse=True)
def _not_connected():
    yield from fresh_opt_in("imessage")


# ---------------------------------------------------------------------------
# Helper: create a fake chat.db
# ---------------------------------------------------------------------------


def _create_fake_chat_db(db_path: Path) -> None:
    """Populate a SQLite file with the iMessage chat.db schema and sample rows."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        "CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT NOT NULL);"
        "CREATE TABLE chat ("
        "  ROWID INTEGER PRIMARY KEY,"
        "  chat_identifier TEXT NOT NULL,"
        "  display_name TEXT"
        ");"
        "CREATE TABLE message ("
        "  ROWID INTEGER PRIMARY KEY,"
        "  text TEXT,"
        "  handle_id INTEGER,"
        "  date INTEGER,"
        "  is_from_me INTEGER DEFAULT 0,"
        "  cache_roomnames TEXT"
        ");"
        "CREATE TABLE chat_message_join ("
        "  chat_id INTEGER,"
        "  message_id INTEGER"
        ");"
        "INSERT INTO handle VALUES (1, '+15550100');"
        "INSERT INTO handle VALUES (2, 'alice@icloud.com');"
        "INSERT INTO chat VALUES (1, '+15550100', 'Alice');"
        "INSERT INTO chat VALUES (2, 'chat123', 'Team Group');"
        "INSERT INTO message VALUES ("
        "  1, 'Hey, are we meeting tomorrow?',"
        "  1, 700000000000000000, 0, NULL"
        ");"
        "INSERT INTO message VALUES ("
        "  2, 'Yes at 3pm!', 1, 700000060000000000, 1, NULL"
        ");"
        "INSERT INTO message VALUES ("
        "  3, 'Group message about project',"
        "  2, 700000120000000000, 0, 'chat123'"
        ");"
        "INSERT INTO chat_message_join VALUES (1, 1);"
        "INSERT INTO chat_message_join VALUES (1, 2);"
        "INSERT INTO chat_message_join VALUES (2, 3);"
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def fake_db(tmp_path: Path) -> Path:
    """Return path to a populated fake chat.db."""
    db_path = tmp_path / "chat.db"
    _create_fake_chat_db(db_path)
    return db_path


@pytest.fixture()
def connector(fake_db: Path):
    """IMessageConnector pointing at the fake DB."""
    from alp.connectors.imessage import IMessageConnector  # noqa: PLC0415

    return IMessageConnector(db_path=str(fake_db))


# ---------------------------------------------------------------------------
# Test 1 — is_connected returns True when db_path exists
# ---------------------------------------------------------------------------


def test_is_connected(connector) -> None:
    """Connected only once the user connected it and the chat.db exists.

    Regression: finding the database was enough, so every agent got the
    connector's tools without the user asking.
    """
    assert connector.is_connected() is False
    _local_access.grant("imessage")
    assert connector.is_connected() is True


# ---------------------------------------------------------------------------
# Test 2 — is_connected returns False for a missing file
# ---------------------------------------------------------------------------


def test_not_connected_missing_db() -> None:
    """is_connected() returns False when the database file does not exist."""
    from alp.connectors.imessage import IMessageConnector  # noqa: PLC0415

    conn = IMessageConnector(db_path="/nonexistent/path/chat.db")
    _local_access.grant("imessage")
    assert conn.is_connected() is False


# ---------------------------------------------------------------------------
# Test 3 — sync yields all 3 messages with correct source and doc_type
# ---------------------------------------------------------------------------


def test_sync_yields_messages(connector) -> None:
    """sync() yields one Document per non-NULL message (3 total)."""
    docs: list[Document] = list(connector.sync())
    assert len(docs) == 3
    for doc in docs:
        assert doc.source == "imessage"
        assert doc.doc_type == "message"


# ---------------------------------------------------------------------------
# Test 4 — sync_message_content checks specific text is present
# ---------------------------------------------------------------------------


def test_sync_message_content(connector) -> None:
    """sync() surfaces the exact message text in each Document's content."""
    docs: list[Document] = list(connector.sync())
    contents = {d.content for d in docs}
    assert "Hey, are we meeting tomorrow?" in contents
    assert "Yes at 3pm!" in contents
    assert "Group message about project" in contents


# ---------------------------------------------------------------------------
# Test 5 — sync sets author to handle identifier for received messages
# ---------------------------------------------------------------------------


def test_sync_sets_author(connector) -> None:
    """Received messages use the handle identifier; sent messages use 'me'."""
    docs: list[Document] = list(connector.sync())

    # Message 1 is received from handle +15550100
    msg1 = next(d for d in docs if d.doc_id == "imessage:1")
    assert msg1.author == "+15550100"

    # Message 2 is sent by me
    msg2 = next(d for d in docs if d.doc_id == "imessage:2")
    assert msg2.author == "me"

    # Message 3 is received from handle alice@icloud.com
    msg3 = next(d for d in docs if d.doc_id == "imessage:3")
    assert msg3.author == "alice@icloud.com"


# ---------------------------------------------------------------------------
# Test 6 — disconnect sets connected flag to False
# ---------------------------------------------------------------------------


def test_disconnect(connector) -> None:
    """disconnect() forgets the opt-in; the database stays untouched."""
    _local_access.grant("imessage")
    assert connector.is_connected() is True
    connector.disconnect()
    assert connector.is_connected() is False
    assert _local_access.granted("imessage") is False
    connector.disconnect()  # idempotent


# ---------------------------------------------------------------------------
# Test 7 — agent tools are read-only (nothing sends a message)
# ---------------------------------------------------------------------------


def test_agent_tools(connector) -> None:
    assert tool_flags(connector) == {
        "imessage_search": False,
        "imessage_read_conversation": False,
    }


def test_search_tool(connector) -> None:
    ok, content = run_tool(connector, "imessage_search", query="MEETING")
    assert ok
    assert [m["text"] for m in content["messages"]] == ["Hey, are we meeting tomorrow?"]
    assert content["messages"][0]["from"] == "+15550100"
    assert content["messages"][0]["chat"] == "Alice"

    ok, content = run_tool(connector, "imessage_search", contact="alice@icloud.com")
    assert [m["text"] for m in content["messages"]] == ["Group message about project"]

    # Digits match however the number is typed.
    ok, content = run_tool(connector, "imessage_search", contact="(555) 0100")
    assert [m["text"] for m in content["messages"]] == [
        "Yes at 3pm!",
        "Hey, are we meeting tomorrow?",
    ]

    ok, content = run_tool(connector, "imessage_search", query="%")
    assert content["messages"] == []
    ok, content = run_tool(connector, "imessage_search")
    assert not ok and "query" in content


def test_search_tool_date_bounds(connector) -> None:
    # Message 2 was sent at 700000060 s after 2001 = 2023-03-08 20:27:40 UTC.
    ok, content = run_tool(
        connector,
        "imessage_search",
        contact="Alice",
        after="2023-03-08T20:27:00+00:00",
        before="2023-03-08T20:28:00+00:00",
    )
    assert [m["text"] for m in content["messages"]] == ["Yes at 3pm!"]


def test_read_conversation_tool(connector) -> None:
    ok, content = run_tool(connector, "imessage_read_conversation", contact="+15550100")
    assert ok
    assert content["chats"] == [{"identifier": "+15550100", "name": "Alice"}]
    assert [(m["from"], m["text"]) for m in content["messages"]] == [
        ("+15550100", "Hey, are we meeting tomorrow?"),
        ("me", "Yes at 3pm!"),
    ]
    ok, content = run_tool(
        connector, "imessage_read_conversation", contact="Team Group", limit=1
    )
    assert [m["text"] for m in content["messages"]] == ["Group message about project"]
    ok, content = run_tool(connector, "imessage_read_conversation", contact="Zed")
    assert not ok and "No conversation" in content


def _typedstream(text: str) -> bytes:
    """An NSAttributedString in Apple's typedstream format, as chat.db has."""
    data = text.encode("utf-8")
    length = (
        bytes([len(data)])
        if len(data) < 0x80
        else b"\x81" + len(data).to_bytes(2, "little")
    )
    return (
        b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84"
        b"\x12NSAttributedString\x00\x84\x84\x08NSObject\x00\x85\x92"
        b"\x84\x84\x84\x08NSString\x01\x94\x84\x01+"
        + length
        + data
        + b"\x86\x84\x02iI\x01\x05\x92\x84\x84\x84\x0cNSDictionary\x00"
    )


@pytest.mark.parametrize("text", ["Short one", "Long " * 60, "Grüße 👋"])
def test_attributed_body_decoding(text) -> None:
    from alp.connectors.imessage import _attributed_body_text

    assert _attributed_body_text(_typedstream(text)) == text


@pytest.mark.parametrize("blob", [None, b"", b"garbage", b"NSString\x01+\x7fshort"])
def test_attributed_body_rejects_garbage(blob) -> None:
    from alp.connectors.imessage import _attributed_body_text

    assert _attributed_body_text(blob) == ""


def test_sync_reads_text_from_attributed_body(tmp_path: Path) -> None:
    """Regression: messages whose text is only in attributedBody were dropped."""
    from alp.connectors.imessage import IMessageConnector  # noqa: PLC0415

    db = tmp_path / "chat.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        "CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);"
        "CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, chat_identifier TEXT,"
        " display_name TEXT);"
        "CREATE TABLE message (ROWID INTEGER PRIMARY KEY, text TEXT,"
        " attributedBody BLOB, handle_id INTEGER, date INTEGER,"
        " is_from_me INTEGER DEFAULT 0);"
        "CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);"
        "INSERT INTO handle VALUES (1, '+15550100');"
        "INSERT INTO chat VALUES (1, '+15550100', NULL);"
        "INSERT INTO chat_message_join VALUES (1, 1);"
        "INSERT INTO chat_message_join VALUES (1, 2);"
    )
    conn.execute(
        "INSERT INTO message VALUES (1, NULL, ?, 1, 700000000000000000, 0)",
        (_typedstream("Only in the body"),),
    )
    conn.execute(
        "INSERT INTO message VALUES (2, NULL, ?, 1, 700000060000000000, 1)",
        (b"not a typedstream",),
    )
    conn.commit()
    conn.close()

    connector = IMessageConnector(db_path=str(db))
    docs = list(connector.sync())
    assert [(d.doc_id, d.content) for d in docs] == [("imessage:1", "Only in the body")]
    assert docs[0].thread_id == "+15550100"
    ok, content = run_tool(connector, "imessage_search", query="only in")
    assert [m["text"] for m in content["messages"]] == ["Only in the body"]


def test_sync_since_naive_is_local_time(connector, new_york_time) -> None:
    """Regression: a naive since was read as UTC instead of local time."""
    # Messages at 20:26:40, 20:27:40 and 20:28:40 UTC on 2023-03-08, which is
    # 15:26:40... in New York. 15:27 New York time skips the first one.
    docs = list(connector.sync(since=datetime(2023, 3, 8, 15, 27)))
    assert [d.doc_id for d in docs] == ["imessage:2", "imessage:3"]
    aware = datetime(2023, 3, 8, 20, 28, tzinfo=UTC)
    assert [d.doc_id for d in connector.sync(since=aware)] == ["imessage:3"]


def test_a_message_delivered_after_the_last_sync_is_indexed(
    connector, fake_db: Path, index
) -> None:
    """Regression: a message carries the time it was sent. One sent while the
    Mac was asleep and delivered after a sync was older than that sync, so it
    was never indexed."""
    index.sync(connector)
    with sqlite3.connect(fake_db) as conn:
        conn.execute(
            "INSERT INTO message VALUES "
            "(4, 'Sent last night', 1, 700000030000000000, 0, NULL)"
        )
    conn.close()

    index.sync(connector)

    assert "Sent last night" in index.contents()
    assert index.checkpoint("imessage")["cursor"] == "4"
    assert index.sync(connector) == 0


def test_cursor_reads_only_messages_added_since(connector) -> None:
    since = datetime(2026, 1, 1, tzinfo=UTC)
    added = list(connector.sync(since=since, cursor="2"))
    assert [d.doc_id for d in added] == ["imessage:3"]
    assert list(connector.sync(since=since, cursor="3")) == []
    # An unknown cursor reads everything again.
    assert len(list(connector.sync(since=since, cursor="not a row"))) == 3


def test_missing_or_unreadable_db_raises(fake_db: Path, monkeypatch) -> None:
    """Regression: an unreadable chat.db was an empty sync, not an error."""
    from alp.connectors import _apple
    from alp.connectors.imessage import IMessageConnector  # noqa: PLC0415

    with pytest.raises(_apple.AppleError, match="not found"):
        list(IMessageConnector(db_path="/nonexistent/chat.db").sync())

    def refuse(*args, **kwargs):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(_apple.sqlite3, "connect", refuse)
    with pytest.raises(_apple.AppleError, match="Full Disk Access"):
        list(IMessageConnector(db_path=str(fake_db)).sync())


# ---------------------------------------------------------------------------
# Test 8 — ConnectorRegistry contains "imessage" after import
# ---------------------------------------------------------------------------


def test_registry() -> None:
    """IMessageConnector is registered and retrievable via ConnectorRegistry."""
    from alp.connectors.imessage import IMessageConnector  # noqa: PLC0415

    ConnectorRegistry.register_value("imessage", IMessageConnector)
    assert ConnectorRegistry.contains("imessage")
    cls = ConnectorRegistry.get("imessage")
    assert cls.connector_id == "imessage"
