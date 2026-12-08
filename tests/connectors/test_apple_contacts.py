"""Tests for AppleContactsConnector — local macOS Contacts database connector.

All tests use a temporary SQLite database that mimics the real AddressBook
schema.  No actual macOS Contacts database is required.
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
    yield from fresh_opt_in("apple_contacts")


# ---------------------------------------------------------------------------
# Helper: create a fake AddressBook database
# ---------------------------------------------------------------------------


def _create_fake_contacts_db(db_path: Path) -> None:
    """Populate a SQLite file with the Apple Contacts schema and sample rows."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE ZABCDRECORD (
            Z_PK INTEGER PRIMARY KEY,
            Z_ENT INTEGER,
            Z_OPT INTEGER,
            ZISALL INTEGER,
            ZTYPE INTEGER,
            ZFIRSTNAME VARCHAR,
            ZMIDDLENAME VARCHAR,
            ZLASTNAME VARCHAR,
            ZORGANIZATION VARCHAR,
            ZJOBTITLE VARCHAR,
            ZDEPARTMENT VARCHAR,
            ZNICKNAME VARCHAR,
            ZBIRTHDAY TIMESTAMP,
            ZCREATIONDATE TIMESTAMP,
            ZMODIFICATIONDATE TIMESTAMP,
            ZUNIQUEID VARCHAR
        );

        CREATE TABLE ZABCDPHONENUMBER (
            Z_PK INTEGER PRIMARY KEY,
            Z_ENT INTEGER,
            Z_OPT INTEGER,
            ZISPRIMARY INTEGER,
            ZISPRIVATE INTEGER,
            ZORDERINGINDEX INTEGER,
            ZOWNER INTEGER,
            Z22_OWNER INTEGER,
            ZFULLNUMBER VARCHAR,
            ZLABEL VARCHAR,
            ZUNIQUEID VARCHAR,
            ZIOSLEGACYIDENTIFIER INTEGER
        );

        CREATE TABLE ZABCDEMAILADDRESS (
            Z_PK INTEGER PRIMARY KEY,
            Z_ENT INTEGER,
            Z_OPT INTEGER,
            ZISPRIMARY INTEGER,
            ZISPRIVATE INTEGER,
            ZORDERINGINDEX INTEGER,
            ZOWNER INTEGER,
            Z22_OWNER INTEGER,
            ZADDRESS VARCHAR,
            ZADDRESSNORMALIZED VARCHAR,
            ZLABEL VARCHAR,
            ZUNIQUEID VARCHAR,
            ZIOSLEGACYIDENTIFIER INTEGER
        );

        CREATE TABLE ZABCDPOSTALADDRESS (
            Z_PK INTEGER PRIMARY KEY,
            Z_ENT INTEGER,
            Z_OPT INTEGER,
            ZISPRIMARY INTEGER,
            ZISPRIVATE INTEGER,
            ZORDERINGINDEX INTEGER,
            ZOWNER INTEGER,
            Z22_OWNER INTEGER,
            ZSTREET VARCHAR,
            ZCITY VARCHAR,
            ZSTATE VARCHAR,
            ZZIPCODE VARCHAR,
            ZCOUNTRYNAME VARCHAR,
            ZLABEL VARCHAR,
            ZUNIQUEID VARCHAR,
            ZIOSLEGACYIDENTIFIER INTEGER
        );

        CREATE TABLE ZABCDURLADDRESS (
            Z_PK INTEGER PRIMARY KEY,
            Z_ENT INTEGER,
            Z_OPT INTEGER,
            ZISPRIMARY INTEGER,
            ZISPRIVATE INTEGER,
            ZORDERINGINDEX INTEGER,
            ZOWNER INTEGER,
            Z22_OWNER INTEGER,
            ZLABEL VARCHAR,
            ZUNIQUEID VARCHAR,
            ZURL VARCHAR,
            ZIOSLEGACYIDENTIFIER INTEGER
        );

        CREATE TABLE ZABCDSOCIALPROFILE (
            Z_PK INTEGER PRIMARY KEY,
            Z_ENT INTEGER,
            Z_OPT INTEGER,
            ZISPRIMARY INTEGER,
            ZISPRIVATE INTEGER,
            ZORDERINGINDEX INTEGER,
            ZOWNER INTEGER,
            Z22_OWNER INTEGER,
            ZUSERNAME VARCHAR,
            ZSERVICENAME VARCHAR,
            ZLABEL VARCHAR,
            ZUNIQUEID VARCHAR,
            ZIOSLEGACYIDENTIFIER INTEGER
        );

        CREATE TABLE ZABCDNOTE (
            Z_PK INTEGER PRIMARY KEY,
            Z_ENT INTEGER,
            Z_OPT INTEGER,
            ZCONTACT INTEGER,
            Z22_CONTACT INTEGER,
            ZTEXT VARCHAR
        );
    """)

    # ── System row (ZISALL=1, no name — should be skipped) ───────────
    conn.execute(
        "INSERT INTO ZABCDRECORD "
        "(Z_PK, ZISALL, ZFIRSTNAME, ZLASTNAME, ZORGANIZATION, "
        " ZCREATIONDATE, ZMODIFICATIONDATE, ZUNIQUEID) "
        "VALUES (1, 1, NULL, NULL, NULL, 700000000.0, 700000000.0, 'sys-all')"
    )

    # ── Contact 1: Alice Smith ───────────────────────────────────────
    conn.execute(
        "INSERT INTO ZABCDRECORD "
        "(Z_PK, ZFIRSTNAME, ZMIDDLENAME, ZLASTNAME, ZORGANIZATION, "
        " ZJOBTITLE, ZDEPARTMENT, ZNICKNAME, ZBIRTHDAY, "
        " ZCREATIONDATE, ZMODIFICATIONDATE, ZUNIQUEID) "
        "VALUES (2, 'Alice', 'M', 'Smith', 'Acme Corp', "
        " 'Engineer', 'R&D', 'Ali', 694310400.0, "
        " 694310400.0, 694396800.0, 'uid-alice')"
    )
    # Phone
    conn.execute(
        "INSERT INTO ZABCDPHONENUMBER "
        "(Z_PK, ZORDERINGINDEX, ZOWNER, ZFULLNUMBER, ZLABEL) "
        "VALUES (1, 0, 2, '+1-555-0100', '_$!<Mobile>!$_')"
    )
    # Email
    conn.execute(
        "INSERT INTO ZABCDEMAILADDRESS "
        "(Z_PK, ZORDERINGINDEX, ZOWNER, ZADDRESS, ZLABEL) "
        "VALUES (1, 0, 2, 'alice@acme.com', '_$!<Work>!$_')"
    )
    # Address
    conn.execute(
        "INSERT INTO ZABCDPOSTALADDRESS "
        "(Z_PK, ZORDERINGINDEX, ZOWNER, ZSTREET, ZCITY, ZSTATE, "
        " ZZIPCODE, ZCOUNTRYNAME, ZLABEL) "
        "VALUES (1, 0, 2, '123 Main St', 'Springfield', 'IL', "
        " '62704', 'United States', '_$!<Work>!$_')"
    )
    # URL
    conn.execute(
        "INSERT INTO ZABCDURLADDRESS "
        "(Z_PK, ZORDERINGINDEX, ZOWNER, ZURL, ZLABEL) "
        "VALUES (1, 0, 2, 'https://alice.dev', '_$!<HomePage>!$_')"
    )
    # Social profile
    conn.execute(
        "INSERT INTO ZABCDSOCIALPROFILE "
        "(Z_PK, ZORDERINGINDEX, ZOWNER, ZUSERNAME, ZSERVICENAME, ZLABEL) "
        "VALUES (1, 0, 2, '@alicesmith', 'Twitter', NULL)"
    )
    # Note
    conn.execute(
        "INSERT INTO ZABCDNOTE (Z_PK, ZCONTACT, ZTEXT) "
        "VALUES (1, 2, 'Met at WWDC 2024')"
    )

    # ── Contact 2: Acme Corp (org-only, no person name) ─────────────
    conn.execute(
        "INSERT INTO ZABCDRECORD "
        "(Z_PK, ZFIRSTNAME, ZLASTNAME, ZORGANIZATION, "
        " ZCREATIONDATE, ZMODIFICATIONDATE, ZUNIQUEID) "
        "VALUES (3, NULL, NULL, 'Acme Corp', "
        " 694310400.0, 694310400.0, 'uid-acme')"
    )
    # Phone
    conn.execute(
        "INSERT INTO ZABCDPHONENUMBER "
        "(Z_PK, ZORDERINGINDEX, ZOWNER, ZFULLNUMBER, ZLABEL) "
        "VALUES (2, 0, 3, '1-800-ACME', '_$!<Main>!$_')"
    )

    # ── Contact 3: Bob Jones (minimal — name only) ──────────────────
    conn.execute(
        "INSERT INTO ZABCDRECORD "
        "(Z_PK, ZFIRSTNAME, ZLASTNAME, "
        " ZCREATIONDATE, ZMODIFICATIONDATE, ZUNIQUEID) "
        "VALUES (4, 'Bob', 'Jones', "
        " 694400000.0, 694500000.0, 'uid-bob')"
    )

    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def fake_db(tmp_path: Path) -> Path:
    """Return path to a populated fake AddressBook database."""
    db_path = tmp_path / "AddressBook-v22.abcddb"
    _create_fake_contacts_db(db_path)
    return db_path


@pytest.fixture()
def connector(fake_db: Path):
    """AppleContactsConnector pointing at the fake DB."""
    from alp.connectors.apple_contacts import AppleContactsConnector

    return AppleContactsConnector(db_path=str(fake_db))


# ---------------------------------------------------------------------------
# Test 1 — is_connected returns True when db_path exists
# ---------------------------------------------------------------------------


def test_is_connected(connector) -> None:
    """Connected only once the user connected it and the AddressBook database exists.

    Regression: finding the database was enough, so every agent got the
    connector's tools without the user asking.
    """
    assert connector.is_connected() is False
    _local_access.grant("apple_contacts")
    assert connector.is_connected() is True


# ---------------------------------------------------------------------------
# Test 2 — is_connected returns False for a missing file
# ---------------------------------------------------------------------------


def test_not_connected_missing_db() -> None:
    """is_connected() returns False when the database file does not exist."""
    from alp.connectors.apple_contacts import AppleContactsConnector

    conn = AppleContactsConnector(db_path="/nonexistent/path/AddressBook.db")
    _local_access.grant("apple_contacts")
    assert conn.is_connected() is False


# ---------------------------------------------------------------------------
# Test 3 — sync yields 3 contacts (skips system row), correct source/type
# ---------------------------------------------------------------------------


def test_sync_yields_contacts(connector) -> None:
    """sync() yields one Document per real contact (3 total, skips system row)."""
    docs: list[Document] = list(connector.sync())
    assert len(docs) == 3
    for doc in docs:
        assert doc.source == "apple_contacts"
        assert doc.doc_type == "contact"


# ---------------------------------------------------------------------------
# Test 4 — sync extracts phone numbers, emails, addresses, URLs, socials
# ---------------------------------------------------------------------------


def test_sync_extracts_all_fields(connector) -> None:
    """sync() includes phone, email, address, URL, social, and notes in content."""
    docs: list[Document] = list(connector.sync())
    alice = next(d for d in docs if d.doc_id == "apple_contacts:uid-alice")

    assert "Alice M Smith" in alice.content
    assert "+1-555-0100" in alice.content
    assert "alice@acme.com" in alice.content
    assert "123 Main St" in alice.content
    assert "Springfield" in alice.content
    assert "https://alice.dev" in alice.content
    assert "@alicesmith" in alice.content
    assert "Met at WWDC 2024" in alice.content


# ---------------------------------------------------------------------------
# Test 5 — sync cleans Apple label markup
# ---------------------------------------------------------------------------


def test_sync_cleans_labels(connector) -> None:
    """sync() strips _$!<Label>!$_ markup from content."""
    docs: list[Document] = list(connector.sync())
    alice = next(d for d in docs if d.doc_id == "apple_contacts:uid-alice")

    assert "_$!<" not in alice.content
    assert ">!$_" not in alice.content
    assert "Mobile" in alice.content
    assert "Work" in alice.content


# ---------------------------------------------------------------------------
# Test 6 — org-only contact uses organization as title
# ---------------------------------------------------------------------------


def test_org_only_contact(connector) -> None:
    """A contact with only an organization name uses it as the title."""
    docs: list[Document] = list(connector.sync())
    acme = next(d for d in docs if d.doc_id == "apple_contacts:uid-acme")

    assert acme.title == "Acme Corp"
    assert "1-800-ACME" in acme.content


# ---------------------------------------------------------------------------
# Test 7 — minimal contact (name only, no other fields)
# ---------------------------------------------------------------------------


def test_minimal_contact(connector) -> None:
    """A contact with only a name still syncs correctly."""
    docs: list[Document] = list(connector.sync())
    bob = next(d for d in docs if d.doc_id == "apple_contacts:uid-bob")

    assert bob.title == "Bob Jones"
    assert bob.content.strip() == "Bob Jones"


# ---------------------------------------------------------------------------
# Test 8 — sync respects the since filter
# ---------------------------------------------------------------------------


def test_sync_since_filter(connector) -> None:
    """sync(since=...) skips contacts modified before the given datetime."""
    # Alice was modified at 694396800 (2023-01-03), Bob at 694500000 (2023-01-04)
    # Acme was modified at 694310400 (2023-01-02)
    # Pick a cutoff that excludes Alice and Acme but includes Bob
    cutoff = datetime(2023, 1, 3, 12, 0, 0, tzinfo=UTC)
    docs: list[Document] = list(connector.sync(since=cutoff))

    ids = {d.doc_id for d in docs}
    assert "apple_contacts:uid-bob" in ids
    # Alice's mod date (694396800) is 2023-01-03 00:00:00 UTC, before cutoff
    assert "apple_contacts:uid-alice" not in ids


# ---------------------------------------------------------------------------
# Test 9 — sync_status tracks progress
# ---------------------------------------------------------------------------


def test_sync_status(connector) -> None:
    """sync_status() reports items_synced and items_total after sync."""
    list(connector.sync())  # exhaust the generator
    status = connector.sync_status()

    assert status.items_synced == 3
    assert status.items_total == 3
    assert status.last_sync is not None


# ---------------------------------------------------------------------------
# Test 10 — metadata contains structured fields
# ---------------------------------------------------------------------------


def test_metadata_fields(connector) -> None:
    """Documents include structured metadata with name components."""
    docs: list[Document] = list(connector.sync())
    alice = next(d for d in docs if d.doc_id == "apple_contacts:uid-alice")

    assert alice.metadata["first_name"] == "Alice"
    assert alice.metadata["last_name"] == "Smith"
    assert alice.metadata["organization"] == "Acme Corp"
    assert alice.metadata["job_title"] == "Engineer"
    assert alice.metadata["nickname"] == "Ali"


# ---------------------------------------------------------------------------
# Test 11 — disconnect sets connected flag to False
# ---------------------------------------------------------------------------


def test_disconnect(connector) -> None:
    """disconnect() forgets the opt-in; the database stays untouched."""
    _local_access.grant("apple_contacts")
    assert connector.is_connected() is True
    connector.disconnect()
    assert connector.is_connected() is False
    assert _local_access.granted("apple_contacts") is False
    connector.disconnect()  # idempotent


# ---------------------------------------------------------------------------
# Test 12 — agent tools: search and get, both read-only
# ---------------------------------------------------------------------------


def test_agent_tools(connector) -> None:
    """The connector gives agents two read-only tools."""
    assert tool_flags(connector) == {
        "apple_contacts_search": False,
        "apple_contacts_get": False,
    }


@pytest.mark.parametrize(
    "query, expected",
    [
        ("alice", ["uid-alice"]),
        ("Alice Smith", ["uid-alice"]),
        ("acme.com", ["uid-alice"]),  # email address
        ("555-0100", ["uid-alice"]),  # phone number
        ("1-800", ["uid-acme"]),
        ("engineer", ["uid-alice"]),
        ("%", []),  # a LIKE wildcard is a literal character
        ("nobody", []),
    ],
)
def test_search_tool(connector, query, expected) -> None:
    ok, content = run_tool(connector, "apple_contacts_search", query=query)
    assert ok
    assert [c["contact_id"] for c in content["contacts"]] == expected


def test_search_tool_lists_emails_and_phones(connector) -> None:
    ok, content = run_tool(connector, "apple_contacts_search", query="Alice")
    alice = content["contacts"][0]
    assert alice["name"] == "Alice M Smith"
    assert alice["emails"] == ["alice@acme.com"]
    assert alice["phones"] == ["+1-555-0100"]


def test_get_tool(connector) -> None:
    ok, content = run_tool(connector, "apple_contacts_get", contact_id="uid-alice")
    assert ok and content["name"] == "Alice M Smith"
    assert "Email Work: alice@acme.com" in content["details"]
    assert "Notes: Met at WWDC 2024" in content["details"]
    ok, content = run_tool(connector, "apple_contacts_get", contact_id="uid-nobody")
    assert not ok and "No contact" in content


def test_tools_report_a_missing_store() -> None:
    from alp.connectors.apple_contacts import AppleContactsConnector

    missing = AppleContactsConnector(db_path="/nonexistent/AddressBook.db")
    ok, content = run_tool(missing, "apple_contacts_search", query="x")
    assert not ok and "not found" in content


def test_sync_since_naive_is_local_time(connector, new_york_time) -> None:
    """Regression: a naive since was read as UTC instead of local time."""
    # Bob was modified at 694500000 = 2023-01-04 04:40 UTC = 2023-01-03 23:40
    # in New York. Midnight New York time (05:00 UTC) is after that, so Bob
    # is not new; reading the naive value as UTC (00:00) said he was.
    assert list(connector.sync(since=datetime(2023, 1, 4, 0, 0))) == []
    docs = list(connector.sync(since=datetime(2023, 1, 3, 23, 30)))
    assert [d.doc_id for d in docs] == ["apple_contacts:uid-bob"]


# ---------------------------------------------------------------------------
# Test 13 — ConnectorRegistry contains "apple_contacts" after import
# ---------------------------------------------------------------------------


def test_registry() -> None:
    """AppleContactsConnector is registered and retrievable."""
    from alp.connectors.apple_contacts import AppleContactsConnector

    ConnectorRegistry.register_value("apple_contacts", AppleContactsConnector)
    assert ConnectorRegistry.contains("apple_contacts")
    cls = ConnectorRegistry.get("apple_contacts")
    assert cls.connector_id == "apple_contacts"


# ---------------------------------------------------------------------------
# Test 14 — sync handles empty database gracefully
# ---------------------------------------------------------------------------


def test_sync_empty_db(tmp_path: Path) -> None:
    """sync() yields nothing when the database has no contacts."""
    from alp.connectors.apple_contacts import AppleContactsConnector

    db_path = tmp_path / "Empty.abcddb"
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE ZABCDRECORD (
            Z_PK INTEGER PRIMARY KEY, ZFIRSTNAME VARCHAR,
            ZMIDDLENAME VARCHAR, ZLASTNAME VARCHAR,
            ZORGANIZATION VARCHAR, ZJOBTITLE VARCHAR,
            ZDEPARTMENT VARCHAR, ZNICKNAME VARCHAR,
            ZBIRTHDAY TIMESTAMP, ZCREATIONDATE TIMESTAMP,
            ZMODIFICATIONDATE TIMESTAMP, ZUNIQUEID VARCHAR
        );
        CREATE TABLE ZABCDPHONENUMBER (
            Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER,
            ZORDERINGINDEX INTEGER, ZFULLNUMBER VARCHAR, ZLABEL VARCHAR
        );
        CREATE TABLE ZABCDEMAILADDRESS (
            Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER,
            ZORDERINGINDEX INTEGER, ZADDRESS VARCHAR, ZLABEL VARCHAR
        );
        CREATE TABLE ZABCDPOSTALADDRESS (
            Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER,
            ZORDERINGINDEX INTEGER, ZSTREET VARCHAR, ZCITY VARCHAR,
            ZSTATE VARCHAR, ZZIPCODE VARCHAR, ZCOUNTRYNAME VARCHAR,
            ZLABEL VARCHAR
        );
        CREATE TABLE ZABCDURLADDRESS (
            Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER,
            ZORDERINGINDEX INTEGER, ZURL VARCHAR, ZLABEL VARCHAR
        );
        CREATE TABLE ZABCDSOCIALPROFILE (
            Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER,
            ZORDERINGINDEX INTEGER, ZUSERNAME VARCHAR,
            ZSERVICENAME VARCHAR, ZLABEL VARCHAR
        );
        CREATE TABLE ZABCDNOTE (
            Z_PK INTEGER PRIMARY KEY, ZCONTACT INTEGER, ZTEXT VARCHAR
        );
    """)
    conn.close()

    c = AppleContactsConnector(db_path=str(db_path))
    docs = list(c.sync())
    assert docs == []


# ---------------------------------------------------------------------------
# Test 15 — sync handles missing database gracefully
# ---------------------------------------------------------------------------


def test_sync_missing_db() -> None:
    """sync() raises when no AddressBook database exists (not an empty sync)."""
    from alp.connectors._apple import AppleError
    from alp.connectors.apple_contacts import AppleContactsConnector

    c = AppleContactsConnector(db_path="/nonexistent/AddressBook.db")
    with pytest.raises(AppleError, match="not found"):
        list(c.sync())


def test_sync_unreadable_db_raises(fake_db: Path, monkeypatch) -> None:
    """Without Full Disk Access the open fails: raise, don't sync nothing."""
    import sqlite3

    from alp.connectors import _apple
    from alp.connectors.apple_contacts import AppleContactsConnector

    def refuse(*args, **kwargs):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(_apple.sqlite3, "connect", refuse)
    with pytest.raises(_apple.AppleError, match="Full Disk Access"):
        list(AppleContactsConnector(db_path=str(fake_db)).sync())


# ---------------------------------------------------------------------------
# Helper: create a minimal contacts DB with just the required tables
# ---------------------------------------------------------------------------

_MINIMAL_SCHEMA = """
    CREATE TABLE ZABCDRECORD (
        Z_PK INTEGER PRIMARY KEY, ZFIRSTNAME VARCHAR,
        ZMIDDLENAME VARCHAR, ZLASTNAME VARCHAR,
        ZORGANIZATION VARCHAR, ZJOBTITLE VARCHAR,
        ZDEPARTMENT VARCHAR, ZNICKNAME VARCHAR,
        ZBIRTHDAY TIMESTAMP, ZCREATIONDATE TIMESTAMP,
        ZMODIFICATIONDATE TIMESTAMP, ZUNIQUEID VARCHAR
    );
    CREATE TABLE ZABCDPHONENUMBER (
        Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER,
        ZORDERINGINDEX INTEGER, ZFULLNUMBER VARCHAR, ZLABEL VARCHAR
    );
    CREATE TABLE ZABCDEMAILADDRESS (
        Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER,
        ZORDERINGINDEX INTEGER, ZADDRESS VARCHAR, ZLABEL VARCHAR
    );
    CREATE TABLE ZABCDPOSTALADDRESS (
        Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER,
        ZORDERINGINDEX INTEGER, ZSTREET VARCHAR, ZCITY VARCHAR,
        ZSTATE VARCHAR, ZZIPCODE VARCHAR, ZCOUNTRYNAME VARCHAR,
        ZLABEL VARCHAR
    );
    CREATE TABLE ZABCDURLADDRESS (
        Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER,
        ZORDERINGINDEX INTEGER, ZURL VARCHAR, ZLABEL VARCHAR
    );
    CREATE TABLE ZABCDSOCIALPROFILE (
        Z_PK INTEGER PRIMARY KEY, ZOWNER INTEGER,
        ZORDERINGINDEX INTEGER, ZUSERNAME VARCHAR,
        ZSERVICENAME VARCHAR, ZLABEL VARCHAR
    );
    CREATE TABLE ZABCDNOTE (
        Z_PK INTEGER PRIMARY KEY, ZCONTACT INTEGER, ZTEXT VARCHAR
    );
"""


def _create_minimal_db(db_path: Path, contacts: list[tuple]) -> None:
    """Create a DB with given contacts: [(pk, first, last, org, uid), ...]."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript(_MINIMAL_SCHEMA)
    for pk, first, last, org, uid in contacts:
        conn.execute(
            "INSERT INTO ZABCDRECORD "
            "(Z_PK, ZFIRSTNAME, ZLASTNAME, ZORGANIZATION, "
            " ZCREATIONDATE, ZMODIFICATIONDATE, ZUNIQUEID) "
            f"VALUES ({pk}, ?, ?, ?, 694310400.0, 694310400.0, ?)",
            (first, last, org, uid),
        )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Test 16 — sync reads contacts from iCloud source databases
# ---------------------------------------------------------------------------


def test_sync_reads_source_databases(tmp_path: Path) -> None:
    """sync() reads contacts from Sources/<UUID>/ databases."""
    from alp.connectors.apple_contacts import AppleContactsConnector

    # Main DB with 1 contact
    main_db = tmp_path / "AddressBook-v22.abcddb"
    _create_minimal_db(main_db, [(1, "Local", "Contact", None, "uid-local")])

    # Source DB with 2 contacts
    source_dir = tmp_path / "Sources" / "FAKE-UUID-1"
    source_dir.mkdir(parents=True)
    _create_minimal_db(
        source_dir / "AddressBook-v22.abcddb",
        [
            (1, "Cloud", "One", None, "uid-cloud1"),
            (2, "Cloud", "Two", None, "uid-cloud2"),
        ],
    )

    c = AppleContactsConnector(db_path=str(main_db))
    docs = list(c.sync())

    assert len(docs) == 3
    ids = {d.doc_id for d in docs}
    assert "apple_contacts:uid-local" in ids
    assert "apple_contacts:uid-cloud1" in ids
    assert "apple_contacts:uid-cloud2" in ids


# ---------------------------------------------------------------------------
# Test 17 — sync deduplicates contacts across sources
# ---------------------------------------------------------------------------


def test_sync_deduplicates_across_sources(tmp_path: Path) -> None:
    """sync() deduplicates contacts that appear in multiple databases."""
    from alp.connectors.apple_contacts import AppleContactsConnector

    # Main DB with Alice
    main_db = tmp_path / "AddressBook-v22.abcddb"
    _create_minimal_db(main_db, [(1, "Alice", "Smith", None, "uid-alice")])

    # Source DB also has Alice (same ZUNIQUEID) + Bob
    source_dir = tmp_path / "Sources" / "FAKE-UUID-1"
    source_dir.mkdir(parents=True)
    _create_minimal_db(
        source_dir / "AddressBook-v22.abcddb",
        [
            (1, "Alice", "Smith", None, "uid-alice"),  # duplicate
            (2, "Bob", "Jones", None, "uid-bob"),
        ],
    )

    c = AppleContactsConnector(db_path=str(main_db))
    docs = list(c.sync())

    assert len(docs) == 2
    ids = {d.doc_id for d in docs}
    assert "apple_contacts:uid-alice" in ids
    assert "apple_contacts:uid-bob" in ids


# ---------------------------------------------------------------------------
# Regression — macOS refuses to list Sources/ without Full Disk Access
# ---------------------------------------------------------------------------


@pytest.fixture
def refused_sources(tmp_path: Path):
    """An AddressBook folder whose ``Sources`` can't be listed (macOS: EPERM)."""
    sources = tmp_path / "book" / "Sources"
    sources.mkdir(parents=True)
    sources.chmod(0)
    yield tmp_path / "book" / "AddressBook-v22.abcddb"
    sources.chmod(0o700)


def test_is_connected_never_raises_when_sources_are_refused(
    refused_sources: Path, monkeypatch
) -> None:
    """Regression: listing Sources raised PermissionError out of is_connected()."""
    from alp.connectors import _apple
    from alp.connectors.apple_contacts import AppleContactsConnector

    monkeypatch.setattr(_apple, "is_macos", lambda: True)
    _local_access.grant("apple_contacts")
    connector = AppleContactsConnector(db_path=str(refused_sources))

    assert connector.is_connected() is False
    assert connector.local_setup_problem() == _apple.full_disk_access_message(
        "Contacts"
    )
    with pytest.raises(_apple.AppleError, match="Full Disk Access"):
        list(connector.sync())

    # With the main database there, it is connected without listing Sources.
    _create_fake_contacts_db(refused_sources)
    assert connector.is_connected() is True
