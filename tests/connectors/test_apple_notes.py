"""Tests for AppleNotesConnector — local macOS Notes database connector.

All tests use a temporary SQLite database that mimics the real NoteStore.sqlite
schema.  No actual macOS Notes database is required.
"""

from __future__ import annotations

import gzip
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from alp.connectors import _local_access
from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry
from tests.connectors.apple_fakes import (
    FakeScripts,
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
    yield from fresh_opt_in("apple_notes")


# ---------------------------------------------------------------------------
# Helper: create a fake NoteStore.sqlite
# ---------------------------------------------------------------------------


def _create_fake_notes_db(db_path: Path) -> None:
    """Populate a SQLite file with the Apple Notes schema and sample rows."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE ZICCLOUDSYNCINGOBJECT (
            Z_PK INTEGER PRIMARY KEY,
            ZTITLE TEXT,
            ZTITLE1 TEXT,
            ZMODIFICATIONDATE REAL,
            ZIDENTIFIER TEXT,
            ZNOTE INTEGER
        );
        CREATE TABLE ZICNOTEDATA (
            Z_PK INTEGER PRIMARY KEY,
            ZDATA BLOB,
            ZNOTE INTEGER
        );
    """
    )

    # Note 1 — Shopping List
    html1 = "<html><body><h1>Shopping List</h1><p>Milk, eggs, bread</p></body></html>"
    compressed1 = gzip.compress(html1.encode())
    conn.execute(
        "INSERT INTO ZICCLOUDSYNCINGOBJECT VALUES "
        "(1, NULL, 'Shopping List', 694310400.0, 'note-001', 1)"
    )
    conn.execute("INSERT INTO ZICNOTEDATA VALUES (1, ?, 1)", (compressed1,))

    # Note 2 — Meeting Notes
    html2 = "<html><body><p>Meeting notes from Monday</p></body></html>"
    compressed2 = gzip.compress(html2.encode())
    conn.execute(
        "INSERT INTO ZICCLOUDSYNCINGOBJECT VALUES "
        "(2, NULL, 'Meeting Notes', 694396800.0, 'note-002', 2)"
    )
    conn.execute("INSERT INTO ZICNOTEDATA VALUES (2, ?, 2)", (compressed2,))

    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def fake_db(tmp_path: Path) -> Path:
    """Return path to a populated fake NoteStore.sqlite."""
    db_path = tmp_path / "NoteStore.sqlite"
    _create_fake_notes_db(db_path)
    return db_path


@pytest.fixture()
def connector(fake_db: Path):
    """AppleNotesConnector pointing at the fake DB."""
    from alp.connectors.apple_notes import AppleNotesConnector  # noqa: PLC0415

    return AppleNotesConnector(db_path=str(fake_db))


# ---------------------------------------------------------------------------
# Test 1 — is_connected returns True when db_path exists
# ---------------------------------------------------------------------------


def test_is_connected(connector) -> None:
    """Connected only once the user connected it and the NoteStore.sqlite exists.

    Regression: finding the database was enough, so every agent got the
    connector's tools without the user asking.
    """
    assert connector.is_connected() is False
    _local_access.grant("apple_notes")
    assert connector.is_connected() is True


# ---------------------------------------------------------------------------
# Test 2 — is_connected returns False for a missing file
# ---------------------------------------------------------------------------


def test_not_connected_missing_db() -> None:
    """is_connected() returns False when the database file does not exist."""
    from alp.connectors.apple_notes import AppleNotesConnector  # noqa: PLC0415

    conn = AppleNotesConnector(db_path="/nonexistent/path/NoteStore.sqlite")
    _local_access.grant("apple_notes")
    assert conn.is_connected() is False


# ---------------------------------------------------------------------------
# Test 3 — sync yields 2 notes with correct source and doc_type
# ---------------------------------------------------------------------------


def test_sync_yields_notes(connector) -> None:
    """sync() yields one Document per note (2 total)."""
    docs: list[Document] = list(connector.sync())
    assert len(docs) == 2
    for doc in docs:
        assert doc.source == "apple_notes"
        assert doc.doc_type == "note"


# ---------------------------------------------------------------------------
# Test 4 — sync decompresses content and strips HTML tags
# ---------------------------------------------------------------------------


def test_sync_decompresses_content(connector) -> None:
    """sync() produces plain text with no HTML tags in content."""
    docs: list[Document] = list(connector.sync())

    for doc in docs:
        # No HTML tags should remain
        assert "<" not in doc.content
        assert ">" not in doc.content

    # Content should include the text from the HTML bodies
    contents = {d.content for d in docs}
    combined = " ".join(contents)
    assert "Shopping List" in combined or "Milk" in combined or "eggs" in combined
    assert "Meeting notes" in combined


# ---------------------------------------------------------------------------
# Test 5 — sync sets doc_type to "note"
# ---------------------------------------------------------------------------


def test_sync_sets_doc_type_note(connector) -> None:
    """All documents yielded by sync() have doc_type == 'note'."""
    docs: list[Document] = list(connector.sync())
    for doc in docs:
        assert doc.doc_type == "note"


# ---------------------------------------------------------------------------
# Test 6 — sync sets correct doc_id and title
# ---------------------------------------------------------------------------


def test_sync_doc_ids_and_titles(connector) -> None:
    """sync() sets doc_id from ZIDENTIFIER and title from ZTITLE."""
    docs: list[Document] = list(connector.sync())

    doc1 = next(d for d in docs if d.doc_id == "apple_notes:note-001")
    assert doc1.title == "Shopping List"

    doc2 = next(d for d in docs if d.doc_id == "apple_notes:note-002")
    assert doc2.title == "Meeting Notes"


# ---------------------------------------------------------------------------
# Test 7 — disconnect sets connected flag to False
# ---------------------------------------------------------------------------


def test_disconnect(connector) -> None:
    """disconnect() forgets the opt-in; the database stays untouched."""
    _local_access.grant("apple_notes")
    assert connector.is_connected() is True
    connector.disconnect()
    assert connector.is_connected() is False
    assert _local_access.granted("apple_notes") is False
    connector.disconnect()  # idempotent


# ---------------------------------------------------------------------------
# Test 8 — agent tools: search, read, create
# ---------------------------------------------------------------------------


def test_agent_tools(connector) -> None:
    assert tool_flags(connector) == {
        "apple_notes_search": False,
        "apple_notes_read": False,
        "apple_notes_create": True,
    }


def test_search_tool_matches_title_and_body_newest_first(connector) -> None:
    ok, content = run_tool(connector, "apple_notes_search", query="milk eggs")
    assert ok and [n["note_id"] for n in content["notes"]] == ["note-001"]
    assert "Milk" in content["notes"][0]["snippet"]

    ok, content = run_tool(connector, "apple_notes_search", query="notes")
    # "Meeting Notes" (newer) before anything older.
    assert [n["note_id"] for n in content["notes"]] == ["note-002"]

    ok, content = run_tool(connector, "apple_notes_search", query="zzz")
    assert ok and content["notes"] == []


def test_read_tool(connector) -> None:
    ok, content = run_tool(connector, "apple_notes_read", note_id="note-002")
    assert ok and content["title"] == "Meeting Notes"
    assert "Meeting notes from Monday" in content["text"]
    ok, content = run_tool(connector, "apple_notes_read", note_id="nope")
    assert not ok and "No note" in content


def test_create_tool_escapes_html(connector, monkeypatch) -> None:
    from alp.connectors import apple_notes

    fake = FakeScripts({"create_note": {"title": "Plan <b>", "folder": "Notes"}})
    monkeypatch.setattr(apple_notes, "_notes_api", fake)
    ok, content = run_tool(
        connector,
        "apple_notes_create",
        title="Plan <b>",
        body="line 1 & 2\n\n<script>x</script>",
        folder="Work",
    )
    assert ok and content == {"title": "Plan <b>", "folder": "Notes"}
    assert fake.payloads("create_note") == [
        {
            "html": "<div><h1>Plan &lt;b&gt;</h1></div>"
            "<div>line 1 &amp; 2</div><div><br></div>"
            "<div>&lt;script&gt;x&lt;/script&gt;</div>",
            "folder": "Work",
        }
    ]


def test_missing_or_unreadable_db_raises(fake_db: Path, monkeypatch) -> None:
    """Regression: an unreadable store was an empty sync, not an error."""
    from alp.connectors import _apple
    from alp.connectors.apple_notes import AppleNotesConnector  # noqa: PLC0415

    missing = AppleNotesConnector(db_path="/nonexistent/NoteStore.sqlite")
    with pytest.raises(_apple.AppleError, match="not found"):
        list(missing.sync())

    def refuse(*args, **kwargs):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(_apple.sqlite3, "connect", refuse)
    with pytest.raises(_apple.AppleError, match="Full Disk Access"):
        list(AppleNotesConnector(db_path=str(fake_db)).sync())


def test_sync_since_naive_is_local_time(connector, new_york_time) -> None:
    """Regression: a naive since was read as UTC instead of local time."""
    # Meeting Notes changed at 2023-01-03 00:00 UTC = 2023-01-02 19:00 in New
    # York. 20:00 New York time is after that; read as UTC it was before.
    assert list(connector.sync(since=datetime(2023, 1, 2, 20, 0))) == []
    docs = list(connector.sync(since=datetime(2023, 1, 2, 18, 0)))
    assert [d.doc_id for d in docs] == ["apple_notes:note-002"]


def _add_note(db_path: Path, pk: int, title: str, body: bytes | None) -> None:
    """A note last edited in January 2023, as iCloud writes it to the store."""
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO ZICCLOUDSYNCINGOBJECT VALUES (?, NULL, ?, 694396800.0, ?, ?)",
        (pk, title, f"note-{pk:03d}", pk),
    )
    conn.execute(
        "INSERT INTO ZICNOTEDATA VALUES (?, ?, ?)",
        (pk, gzip.compress(body) if body is not None else None, pk),
    )
    conn.commit()
    conn.close()


def test_a_note_icloud_delivers_late_is_indexed(connector, fake_db, index) -> None:
    """Regression: a note edited on the phone before a sync that reached this
    Mac after it was older than that sync, so it was never indexed."""
    index.sync(connector)
    _add_note(fake_db, 3, "From phone", b"<p>written on the train</p>")
    _add_note(fake_db, 4, "No text yet", None)
    index.sync(connector)
    assert "From phone" in index.titles()

    # The text of a note can follow its entry, with the same date.
    conn = sqlite3.connect(str(fake_db))
    conn.execute(
        "UPDATE ZICNOTEDATA SET ZDATA = ? WHERE ZNOTE = 4",
        (gzip.compress(b"<p>now with text</p>"),),
    )
    conn.commit()
    conn.close()
    index.sync(connector)
    assert "No text yet" in index.titles()


def test_unchanged_notes_are_not_unpacked_again(connector, index, monkeypatch) -> None:
    from alp.connectors import apple_notes  # noqa: PLC0415

    index.sync(connector)
    monkeypatch.setattr(
        apple_notes, "_extract_text_from_zdata", lambda zdata: pytest.fail("unpacked")
    )
    assert index.sync(connector) == 0


# ---------------------------------------------------------------------------
# Test 9 — ConnectorRegistry contains "apple_notes" after import
# ---------------------------------------------------------------------------


def test_registry() -> None:
    """AppleNotesConnector is registered and retrievable via ConnectorRegistry."""
    from alp.connectors.apple_notes import AppleNotesConnector  # noqa: PLC0415

    ConnectorRegistry.register_value("apple_notes", AppleNotesConnector)
    assert ConnectorRegistry.contains("apple_notes")
    cls = ConnectorRegistry.get("apple_notes")
    assert cls.connector_id == "apple_notes"


# ---------------------------------------------------------------------------
# Test 10 — modern modification timestamp drives incremental sync
# ---------------------------------------------------------------------------


def test_incremental_sync_uses_modern_note_modification_date(tmp_path: Path) -> None:
    """Modern Notes rows use ZMODIFICATIONDATE1 for incremental sync."""
    db_path = tmp_path / "ModernNoteStore.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE ZICCLOUDSYNCINGOBJECT (
            Z_PK INTEGER PRIMARY KEY,
            ZTITLE TEXT,
            ZTITLE1 TEXT,
            ZMODIFICATIONDATE REAL,
            ZMODIFICATIONDATE1 REAL,
            ZIDENTIFIER TEXT
        );
        CREATE TABLE ZICNOTEDATA (
            Z_PK INTEGER PRIMARY KEY,
            ZDATA BLOB,
            ZNOTE INTEGER
        );
    """
    )
    compressed = gzip.compress(b"<p>New movie list</p>")
    conn.execute(
        "INSERT INTO ZICCLOUDSYNCINGOBJECT VALUES "
        "(1, NULL, 'Movies', NULL, 800000000.0, 'note-modern')"
    )
    conn.execute("INSERT INTO ZICNOTEDATA VALUES (1, ?, 1)", (compressed,))
    conn.commit()
    conn.close()

    from alp.connectors.apple_notes import AppleNotesConnector  # noqa: PLC0415

    connector = AppleNotesConnector(db_path=str(db_path))
    docs = list(connector.sync(since=datetime(2026, 1, 1, tzinfo=UTC)))

    assert [doc.doc_id for doc in docs] == ["apple_notes:note-modern"]


# ---------------------------------------------------------------------------
# Test 11 — Notes rows without the newer timestamp use ZMODIFICATIONDATE
# ---------------------------------------------------------------------------


def test_incremental_sync_falls_back_to_zmodificationdate(connector) -> None:
    """Older Notes rows continue to use ZMODIFICATIONDATE."""
    docs = list(connector.sync(since=datetime(2023, 1, 1, tzinfo=UTC)))

    assert {doc.doc_id for doc in docs} == {
        "apple_notes:note-001",
        "apple_notes:note-002",
    }
