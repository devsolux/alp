"""Tests for the WhatsApp chat export connector."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from alp.connectors.whatsapp import WhatsAppConnector, _parse_messages
from alp.core.registry import ConnectorRegistry

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_CHAT_ALICE = """\
1/15/24, 10:30 AM - Alice: Hey, how are you?
1/15/24, 10:31 AM - Bob: Good thanks! Working on the project.
1/15/24, 10:32 AM - Alice: Great, let's discuss later.
"""

_CHAT_WORK = """\
3/20/24, 9:00 AM - Carol: Morning everyone!
3/20/24, 9:01 AM - Dave: Good morning, ready for the standup?
3/20/24, 9:02 AM - Carol: Yes, joining in 2 minutes.
3/20/24, 9:05 AM - Eve: Running a bit late, sorry.
"""

_CHAT_OLD = """\
6/10/23, 3:00 PM - Frank: This is an old message.
6/10/23, 3:01 PM - Grace: Indeed, from last year.
"""


def _write_chat(directory: Path, filename: str, content: str) -> Path:
    """Write a WhatsApp export .txt file and return its path."""
    p = directory / filename
    p.write_text(content, encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# Test 1: Parse a single export file → one Document with correct fields
# ---------------------------------------------------------------------------


def test_parse_single_export_file(tmp_path: Path) -> None:
    """A single .txt file is parsed into one Document with correct metadata."""
    _write_chat(tmp_path, "WhatsApp Chat with Alice.txt", _CHAT_ALICE)

    conn = WhatsAppConnector(export_path=str(tmp_path))
    docs = list(conn.sync())

    assert len(docs) == 1
    doc = docs[0]
    assert doc.source == "whatsapp"
    assert doc.doc_type == "message"
    assert doc.title == "WhatsApp Chat with Alice"
    # Both participants should be detected
    assert "Alice" in doc.participants
    assert "Bob" in doc.participants
    # Content should contain the messages
    assert "how are you" in doc.content
    assert "Working on the project" in doc.content


# ---------------------------------------------------------------------------
# Test 2: Multiple export files → one Document per file
# ---------------------------------------------------------------------------


def test_multiple_export_files(tmp_path: Path) -> None:
    """Multiple .txt files each produce one Document."""
    _write_chat(tmp_path, "WhatsApp Chat with Alice.txt", _CHAT_ALICE)
    _write_chat(tmp_path, "Work Group.txt", _CHAT_WORK)

    conn = WhatsAppConnector(export_path=str(tmp_path))
    docs = list(conn.sync())

    assert len(docs) == 2
    titles = {d.title for d in docs}
    assert "WhatsApp Chat with Alice" in titles
    assert "Work Group" in titles

    # Work group chat has 4 participants
    work_doc = next(d for d in docs if d.title == "Work Group")
    assert set(work_doc.participants) == {"Carol", "Dave", "Eve"}


# ---------------------------------------------------------------------------
# Test 3: since filtering — skip chats whose latest message is before cutoff
# ---------------------------------------------------------------------------


def test_since_filtering_skips_old_chats(tmp_path: Path) -> None:
    """Chats where the most recent message is before `since` are skipped."""
    _write_chat(tmp_path, "WhatsApp Chat with Alice.txt", _CHAT_ALICE)  # Jan 2024
    _write_chat(tmp_path, "Old Chat.txt", _CHAT_OLD)  # Jun 2023

    # Only include chats with messages after Feb 2024
    cutoff = datetime(2024, 2, 1, tzinfo=UTC)

    conn = WhatsAppConnector(export_path=str(tmp_path))
    docs = list(conn.sync(since=cutoff))

    # Old chat (Jun 2023) should be excluded; Alice chat (Jan 2024) also before Feb 2024
    # Both are before Feb 2024 cutoff
    assert len(docs) == 0


def test_since_filtering_includes_recent_chats(tmp_path: Path) -> None:
    """Chats with messages on or after `since` are included."""
    _write_chat(tmp_path, "Work Group.txt", _CHAT_WORK)  # Mar 2024
    _write_chat(tmp_path, "Old Chat.txt", _CHAT_OLD)  # Jun 2023

    # Cutoff between old and work chat
    cutoff = datetime(2024, 1, 1, tzinfo=UTC)

    conn = WhatsAppConnector(export_path=str(tmp_path))
    docs = list(conn.sync(since=cutoff))

    assert len(docs) == 1
    assert docs[0].title == "Work Group"


# ---------------------------------------------------------------------------
# Incremental syncs read every export that is new or changed
# ---------------------------------------------------------------------------


@pytest.fixture
def synced(tmp_path: Path):
    """An export folder with one chat, synced once; returns (folder, sync)."""
    from alp.connectors.pipeline import IngestionPipeline
    from alp.connectors.store import KnowledgeStore
    from alp.connectors.sync_engine import SyncEngine

    folder = tmp_path / "exports"
    folder.mkdir()
    _write_chat(folder, "Alice.txt", _CHAT_ALICE)
    connector = WhatsAppConnector(export_path=str(folder))
    with KnowledgeStore(db_path=tmp_path / "knowledge.db") as store:
        with SyncEngine(
            IngestionPipeline(store), state_db=str(tmp_path / "sync_state.db")
        ) as engine:

            def sync() -> set[str]:
                engine.sync(connector)
                rows = store._conn.execute("SELECT title FROM knowledge_chunks")
                return {row[0] for row in rows}

            assert sync() == {"Alice"}
            yield folder, sync


def test_an_old_chat_exported_after_the_first_sync_is_indexed(synced) -> None:
    """Regression: later syncs skipped every chat whose last message was older
    than the last sync, so an export of an old chat added to the folder was
    never indexed. Its file date can be old too (copied with ``cp -p``)."""
    folder, sync = synced
    old_chat = _write_chat(folder, "Old Chat.txt", _CHAT_OLD)
    os.utime(old_chat, (1_686_400_000, 1_686_400_000))  # June 2023

    assert sync() == {"Alice", "Old Chat"}


def test_an_export_that_was_replaced_is_read_again(synced) -> None:
    folder, sync = synced
    _write_chat(folder, "Alice.txt", _CHAT_ALICE + _CHAT_OLD)

    sync()

    [doc] = WhatsAppConnector(export_path=str(folder)).sync()
    assert "This is an old message." in doc.content


def test_unchanged_exports_are_not_opened_again(synced, monkeypatch) -> None:
    folder, sync = synced
    _write_chat(folder, "Work.txt", _CHAT_WORK)
    opened: list[str] = []
    real_read_text = Path.read_text

    def read_text(self: Path, *args, **kwargs) -> str:
        if self.parent == folder:
            opened.append(self.name)
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    sync()
    sync()

    assert opened == ["Work.txt"]


def test_an_export_that_could_not_be_read_is_tried_again(synced, monkeypatch) -> None:
    folder, sync = synced
    _write_chat(folder, "Work.txt", _CHAT_WORK)
    with monkeypatch.context() as mp:

        def refuse(self: Path, *args, **kwargs) -> str:
            raise PermissionError(self)

        mp.setattr(Path, "read_text", refuse)
        assert sync() == {"Alice"}

    assert sync() == {"Alice", "Work"}


def test_a_sync_while_the_folder_is_away_keeps_its_position(synced) -> None:
    """An unmounted folder must not bring the message-time filter back."""
    folder, sync = synced
    away = folder.rename(folder.with_name("away"))
    sync()
    away.rename(folder)
    _write_chat(folder, "Old Chat.txt", _CHAT_OLD)

    assert sync() == {"Alice", "Old Chat"}


@pytest.mark.parametrize("cursor", ["not json", "[1, 2]", "{}"])
def test_an_unknown_cursor_reads_every_export(tmp_path: Path, cursor: str) -> None:
    _write_chat(tmp_path, "Old Chat.txt", _CHAT_OLD)
    connector = WhatsAppConnector(export_path=str(tmp_path))

    docs = list(connector.sync(since=datetime.now(UTC), cursor=cursor))

    assert [doc.title for doc in docs] == ["Old Chat"]


# ---------------------------------------------------------------------------
# Test 4: is_connected returns False for missing / empty directory
# ---------------------------------------------------------------------------


def test_is_connected_missing_directory() -> None:
    """is_connected() returns False when export_path does not exist."""
    conn = WhatsAppConnector(export_path="/nonexistent/path/to/exports")
    assert not conn.is_connected()


def test_is_connected_empty_directory(tmp_path: Path) -> None:
    """is_connected() returns False when export directory has no .txt files."""
    conn = WhatsAppConnector(export_path=str(tmp_path))
    assert not conn.is_connected()


def test_is_connected_with_txt_files(tmp_path: Path) -> None:
    """is_connected() returns True when at least one .txt file exists."""
    _write_chat(tmp_path, "Chat.txt", _CHAT_ALICE)
    conn = WhatsAppConnector(export_path=str(tmp_path))
    assert conn.is_connected()


# ---------------------------------------------------------------------------
# Test 5: sync with no export_path → empty
# ---------------------------------------------------------------------------


def test_sync_no_export_path() -> None:
    """sync() yields nothing when no export_path is set."""
    conn = WhatsAppConnector()
    docs = list(conn.sync())
    assert docs == []


# ---------------------------------------------------------------------------
# Test 6: sync_status reflects items synced
# ---------------------------------------------------------------------------


def test_sync_status_after_sync(tmp_path: Path) -> None:
    """sync_status() reports items_synced and items_total correctly."""
    _write_chat(tmp_path, "Alice.txt", _CHAT_ALICE)
    _write_chat(tmp_path, "Work.txt", _CHAT_WORK)

    conn = WhatsAppConnector(export_path=str(tmp_path))
    docs = list(conn.sync())

    status = conn.sync_status()
    assert status.items_total == 2
    assert status.items_synced == len(docs)
    assert status.last_sync is not None


# ---------------------------------------------------------------------------
# Test 7: ConnectorRegistry contains "whatsapp"
# ---------------------------------------------------------------------------


def test_registry_registration() -> None:
    """WhatsAppConnector is registered under 'whatsapp' in ConnectorRegistry."""
    from alp.connectors.whatsapp import WhatsAppConnector  # noqa: PLC0415

    ConnectorRegistry.register_value("whatsapp", WhatsAppConnector)
    assert ConnectorRegistry.contains("whatsapp")
    cls = ConnectorRegistry.get("whatsapp")
    assert cls.connector_id == "whatsapp"
    assert cls.display_name == "WhatsApp"
    assert cls.auth_type == "filesystem"


# ---------------------------------------------------------------------------
# Saved export folder (set_path)
# ---------------------------------------------------------------------------


def test_set_path_saves_the_folder_owner_only_and_reloads_it(tmp_path: Path) -> None:
    """Regression: nothing could set (or keep) the export folder from the UI."""
    import json
    import os
    import stat

    exports = tmp_path / "exports"
    exports.mkdir()
    _write_chat(exports, "WhatsApp Chat with Alice.txt", _CHAT_ALICE)
    settings = tmp_path / "config" / "connectors" / "whatsapp.json"

    WhatsAppConnector(settings_path=str(settings)).set_path(str(exports))

    assert json.loads(settings.read_text()) == {"path": str(exports.resolve())}
    if os.name != "nt":
        assert stat.S_IMODE(settings.stat().st_mode) == 0o600
    restarted = WhatsAppConnector(settings_path=str(settings))
    assert restarted.is_connected()
    assert [doc.title for doc in restarted.sync()] == ["WhatsApp Chat with Alice"]


def test_default_settings_live_in_the_config_dir(tmp_path: Path, monkeypatch) -> None:
    exports = tmp_path / "exports"
    exports.mkdir()
    _write_chat(exports, "Chat.txt", _CHAT_ALICE)
    monkeypatch.setenv("ALP_HOME", str(tmp_path / "home"))

    WhatsAppConnector().set_path(str(exports))

    assert (tmp_path / "home" / "connectors" / "whatsapp.json").is_file()
    assert WhatsAppConnector().is_connected()


def test_set_path_requires_a_chat_export(tmp_path: Path) -> None:
    settings = tmp_path / "whatsapp.json"
    conn = WhatsAppConnector(settings_path=str(settings))

    with pytest.raises(ValueError, match=r"No WhatsApp chat exports"):
        conn.set_path(str(tmp_path))

    assert not settings.exists()
    assert not conn.is_connected()


@pytest.mark.parametrize(
    ("make_path", "message"),
    [
        (lambda root: "", "required"),
        (lambda root: "exports", "relative"),
        (lambda root: f"{root}/exports/../exports", "'..'"),
        (lambda root: f"{root}/missing", "not found"),
    ],
)
def test_set_path_rejects_unusable_paths(tmp_path: Path, make_path, message) -> None:
    exports = tmp_path / "exports"
    exports.mkdir()
    _write_chat(exports, "Chat.txt", _CHAT_ALICE)
    settings = tmp_path / "whatsapp.json"
    conn = WhatsAppConnector(settings_path=str(settings))

    with pytest.raises(ValueError, match=message):
        conn.set_path(make_path(tmp_path))

    assert not settings.exists()


def test_disconnect_forgets_the_saved_folder(tmp_path: Path) -> None:
    """Regression: disconnect was a no-op, so WhatsApp stayed connected."""
    exports = tmp_path / "exports"
    exports.mkdir()
    _write_chat(exports, "Chat.txt", _CHAT_ALICE)
    settings = tmp_path / "whatsapp.json"
    conn = WhatsAppConnector(settings_path=str(settings))
    conn.set_path(str(exports))

    conn.disconnect()
    conn.disconnect()  # idempotent

    assert not conn.is_connected()
    assert not settings.exists()
    assert not WhatsAppConnector(settings_path=str(settings)).is_connected()


def test_unset_folder_does_not_read_the_working_directory(
    tmp_path: Path, monkeypatch
) -> None:
    """``Path("")`` is the working directory: an unset folder must read nothing."""
    _write_chat(tmp_path, "Stray chat.txt", _CHAT_ALICE)
    monkeypatch.chdir(tmp_path)

    conn = WhatsAppConnector(settings_path=str(tmp_path / "unset.json"))

    assert not conn.is_connected()
    assert list(conn.sync()) == []


@pytest.mark.parametrize("aware", [True, False])
def test_sync_since_accepts_aware_and_naive_values(tmp_path: Path, aware: bool) -> None:
    _write_chat(tmp_path, "Work Group.txt", _CHAT_WORK)  # Mar 2024
    _write_chat(tmp_path, "Old Chat.txt", _CHAT_OLD)  # Jun 2023
    cutoff = datetime(2024, 1, 1, tzinfo=UTC)
    since = cutoff if aware else cutoff.replace(tzinfo=None)

    docs = list(WhatsAppConnector(export_path=str(tmp_path)).sync(since=since))

    assert [doc.title for doc in docs] == ["Work Group"]


@pytest.fixture
def new_york_time(monkeypatch):
    """Run the test with the computer's zone set to America/New_York."""
    import time

    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(
    "line",
    [
        "1/15/24, 10:30 AM - Alice: Hi",
        "[15/01/2024, 10:30:00] Alice: Hi",
        "15.01.24, 10:30 - Alice: Hi",
    ],
)
def test_export_times_are_read_as_local_time(new_york_time, line: str) -> None:
    """Regression: the phone's wall-clock times were stamped as UTC, which
    shifted every chat by the UTC offset (five hours in New York)."""
    [message] = _parse_messages(line)

    assert message.timestamp == datetime(2024, 1, 15, 15, 30, tzinfo=UTC)


@pytest.fixture
def berlin_time(monkeypatch):
    """Run the test with the computer's zone set to Europe/Berlin (UTC+1)."""
    import time

    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(
    "export",
    [
        "15/01/2024, 10:30 - Alice: Hi\n",
        "[15/01/2024, 10:30:00] Alice: Hi\n",
        "1/15/24, 10:30 AM - Alice: Hi\n",
    ],
    ids=["android_24h", "iphone", "android_12h"],
)
def test_message_lines_keep_the_time_the_export_shows(
    tmp_path: Path, berlin_time, export: str
) -> None:
    """Regression: the line label was written from the UTC time, so in Berlin
    ``15/01/2024, 10:30 - Alice: Hi`` was indexed as
    ``[2024-01-15 09:30] Alice: Hi``. The document timestamp stays UTC."""
    _write_chat(tmp_path, "Chat.txt", export)

    [doc] = WhatsAppConnector(export_path=str(tmp_path)).sync()

    assert doc.content == "[2024-01-15 10:30] Alice: Hi"
    assert doc.timestamp == datetime(2024, 1, 15, 9, 30, tzinfo=UTC)


def test_naive_since_is_read_as_local_time(tmp_path: Path, berlin_time) -> None:
    """Regression: a naive ``since`` (the morning digest passes one) was read
    as UTC while the export times are local, which moved the cutoff by the
    UTC offset."""
    _write_chat(tmp_path, "Chat.txt", "15/01/2024, 10:30 - Alice: Hi\n")
    connector = WhatsAppConnector(export_path=str(tmp_path))

    on_time = list(connector.sync(since=datetime(2024, 1, 15, 10, 30)))
    later = list(connector.sync(since=datetime(2024, 1, 15, 10, 31)))

    assert [doc.title for doc in on_time] == ["Chat"]
    assert later == []


# ---------------------------------------------------------------------------
# Export line formats
# ---------------------------------------------------------------------------


@pytest.fixture
def utc_time(monkeypatch):
    """Run the test with the computer's zone set to UTC."""
    import time

    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


# Each export holds the same two messages: Alice at 10:30 and Bob at 22:31 on
# 15 January 2024.  Escapes keep the invisible characters visible here:
# U+200E is the mark iPhone exports add, U+202F the narrow no-break space and
# U+00A0 the no-break space before AM/PM.
_FORMATS = {
    "android_12h": (
        "1/15/24, 10:30 AM - Alice: Hi\n1/15/24, 10:31 PM - Bob: See you\n"
    ),
    "android_12h_narrow_space": (
        "1/15/24, 10:30\u202fAM - Alice: Hi\n1/15/24, 10:31\u202fPM - Bob: See you\n"
    ),
    "android_24h": (
        "15/01/2024, 10:30 - Alice: Hi\n15/01/2024, 22:31 - Bob: See you\n"
    ),
    "dotted_two_digit_year": (
        "15.01.24, 10:30 - Alice: Hi\n15.01.24, 22:31 - Bob: See you\n"
    ),
    "dotted_four_digit_year": (
        "15.01.2024, 10:30 - Alice: Hi\n15.01.2024, 22:31 - Bob: See you\n"
    ),
    "spanish_meridiem": (
        "15/1/24, 10:30 a.\u00a0m. - Alice: Hi\n"
        "15/1/24, 10:31 p.\u00a0m. - Bob: See you\n"
    ),
    "year_first": ("2024-01-15, 10:30 - Alice: Hi\n2024-01-15, 22:31 - Bob: See you\n"),
    "iphone": (
        "\u200e[15/01/2024, 10:30:00] Alice: Hi\n"
        "\u200e[15/01/2024, 22:31:00] Bob: \u200eSee you\n"
    ),
    "iphone_12h_narrow_space": (
        "[1/15/24, 10:30:00\u202fAM] Alice: Hi\n"
        # "~ Bob": someone who is not in your contacts.
        "[1/15/24, 10:31:00\u202fPM] ~\u202fBob: See you\n"
    ),
    "iphone_dotted": (
        "[15.01.24, 10:30:00] Alice: Hi\n[15.01.24, 22:31:00] Bob: See you\n"
    ),
}


@pytest.mark.parametrize("export", _FORMATS.values(), ids=_FORMATS.keys())
def test_reads_every_export_format(tmp_path: Path, utc_time, export: str) -> None:
    _write_chat(tmp_path, "Chat.txt", export)

    [doc] = WhatsAppConnector(export_path=str(tmp_path)).sync()

    assert (
        doc.content == "[2024-01-15 10:30] Alice: Hi\n[2024-01-15 22:31] Bob: See you"
    )
    assert doc.participants == ["Alice", "Bob"]
    assert doc.timestamp == datetime(2024, 1, 15, 10, 30, tzinfo=UTC)
    assert doc.metadata["message_count"] == 2


def test_iphone_export_is_no_longer_empty(tmp_path: Path) -> None:
    """Regression: only the 12-hour Android layout was read, so an iPhone
    export (bracketed, with U+200E marks) produced no document at all."""
    _write_chat(
        tmp_path,
        "WhatsApp Chat - Trip.txt",
        "\u200e[15/01/2024, 10:30:00] Trip: \u200eMessages and calls are"
        " end-to-end encrypted. No one outside of this chat can read them.\n"
        "[15/01/2024, 10:31:12] Alice: Booked the tickets\n"
        "[16/01/2024, 08:02:45] Bob: \u200eimage omitted\n",
    )

    docs = list(WhatsAppConnector(export_path=str(tmp_path)).sync())

    assert [doc.title for doc in docs] == ["WhatsApp Chat - Trip"]
    assert "Alice: Booked the tickets" in docs[0].content
    assert {"Alice", "Bob"} <= set(docs[0].participants)


@pytest.mark.parametrize(
    "export",
    [
        "1/15/24, 10:30 AM - Messages and calls are end-to-end encrypted.\n"
        "1/15/24, 10:31 AM - Alice: Packing list:\n"
        "- passport\n"
        "\n"
        "- charger\n"
        "1/15/24, 10:32 AM - Alice changed the time to 10:30\n"
        "1/15/24, 10:33 AM - Bob: Got it\n"
        "thanks\n",
        "\u200e[15/01/2024, 10:30:00] Trip: \u200eMessages and calls are end-to-end"
        " encrypted.\n"
        "[15/01/2024, 10:31:00] Alice: Packing list:\n"
        "- passport\n"
        "\n"
        "- charger\n"
        "[15/01/2024, 10:33:00] Bob: Got it\n"
        "thanks\n",
    ],
    ids=["android", "iphone"],
)
def test_multi_line_messages_stay_with_their_sender(
    tmp_path: Path, utc_time, export: str
) -> None:
    _write_chat(tmp_path, "Chat.txt", export)

    [doc] = WhatsAppConnector(export_path=str(tmp_path)).sync()

    lines = doc.content.splitlines()
    assert "[2024-01-15 10:31] Alice: Packing list: - passport - charger" in lines
    assert lines[-1] == "[2024-01-15 10:33] Bob: Got it thanks"
    # Notices without a sender are not glued to the message above them.
    assert "changed the time" not in doc.content


def test_dated_notices_are_not_messages(utc_time) -> None:
    messages = _parse_messages(
        '15/01/2024, 10:30 - Alice created group "Trip"\n'
        "15/01/2024, 10:31 - Alice added Bob\n"
        "15/01/2024, 10:32 - Bob: Hi\n"
    )

    assert [(m.sender, m.text) for m in messages] == [("Bob", "Hi")]


# ---------------------------------------------------------------------------
# Day/month order, chosen once per file
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("export", "expected"),
    [
        pytest.param(
            # Old code read each line on its own: 1/5 as 5 January, 13/5 as 13 May.
            "1/5/24, 10:00 AM - Alice: Hi\n13/5/24, 10:00 AM - Bob: Hi\n",
            [(2024, 5, 1), (2024, 5, 13)],
            id="a-day-above-12-makes-the-whole-file-day-first",
        ),
        pytest.param(
            "5/1/24, 10:00 - Alice: Hi\n5/13/24, 10:00 - Bob: Hi\n",
            [(2024, 5, 1), (2024, 5, 13)],
            id="a-day-above-12-makes-the-whole-file-month-first",
        ),
        pytest.param(
            "2/1/24, 10:00 AM - Alice: Hi\n1/2/24, 10:00 AM - Bob: Hi\n",
            [(2024, 1, 2), (2024, 2, 1)],
            id="ambiguous-day-first-keeps-date-order",
        ),
        pytest.param(
            "1/2/24, 10:00 - Alice: Hi\n2/1/24, 10:00 - Bob: Hi\n",
            [(2024, 1, 2), (2024, 2, 1)],
            id="ambiguous-month-first-keeps-date-order",
        ),
        pytest.param(
            "1/5/24, 10:00 AM - Alice: Hi\n",
            [(2024, 1, 5)],
            id="ambiguous-12-hour-slashes-are-month-first",
        ),
        pytest.param(
            "[1/5/24, 10:00:00\u202fAM] Alice: Hi\n",
            [(2024, 1, 5)],
            id="ambiguous-12-hour-iphone-is-month-first",
        ),
        pytest.param(
            "1/5/24, 10:00 - Alice: Hi\n",
            [(2024, 5, 1)],
            id="ambiguous-24-hour-is-day-first",
        ),
        pytest.param(
            "1.5.24, 10:00 AM - Alice: Hi\n",
            [(2024, 5, 1)],
            id="ambiguous-dotted-is-day-first",
        ),
        pytest.param(
            "2024/1/5, 10:00 - Alice: Hi\n",
            [(2024, 1, 5)],
            id="year-first",
        ),
    ],
)
def test_day_month_order_is_chosen_per_file(
    utc_time, export: str, expected: list[tuple[int, int, int]]
) -> None:
    messages = _parse_messages(export)

    assert [m.timestamp.timetuple()[:3] for m in messages if m.timestamp] == expected


def test_impossible_time_keeps_the_message_with_its_written_stamp(
    tmp_path: Path,
) -> None:
    _write_chat(tmp_path, "Chat.txt", "1/15/24, 13:30 PM - Alice: Hi\n")

    [doc] = WhatsAppConnector(export_path=str(tmp_path)).sync()

    assert doc.content == "[1/15/24, 13:30 PM] Alice: Hi"


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def _wa_tools(folder: Path) -> dict:
    connector = WhatsAppConnector(
        export_path=str(folder), settings_path=str(folder / "settings.json")
    )
    return {tool.spec.name: tool for tool in connector.agent_tools()}


def _wa_json(result) -> dict:
    import json

    assert result.success, result.content
    return json.loads(result.content)


def test_agent_tools_are_read_only_and_read_no_file(tmp_path: Path) -> None:
    from unittest.mock import patch

    _write_chat(tmp_path, "Alice.txt", _CHAT_ALICE)
    with patch(
        "alp.connectors.whatsapp._parse_messages",
        side_effect=AssertionError("no file is read to list the tools"),
    ):
        tools = _wa_tools(tmp_path)

    assert {name: tool.spec.metadata["writes"] for name, tool in tools.items()} == {
        "whatsapp_list_chats": False,
        "whatsapp_search_messages": False,
        "whatsapp_read_chat": False,
    }
    assert not any("send" in name for name in tools)


def test_list_chats(tmp_path: Path) -> None:
    _write_chat(tmp_path, "WhatsApp Chat with Alice.txt", _CHAT_ALICE)
    _write_chat(tmp_path, "Work Group.txt", _CHAT_WORK)

    chats = _wa_json(_wa_tools(tmp_path)["whatsapp_list_chats"].execute())["chats"]

    assert chats[0] == {
        "chat": "WhatsApp Chat with Alice",
        "messages": 3,
        "participants": ["Alice", "Bob"],
        "first": "2024-01-15 10:30",
        "last": "2024-01-15 10:32",
    }
    assert chats[1]["chat"] == "Work Group"


def test_search_messages_newest_first_with_filters(tmp_path: Path) -> None:
    _write_chat(tmp_path, "Alice.txt", _CHAT_ALICE)
    _write_chat(tmp_path, "Work Group.txt", _CHAT_WORK)
    search = _wa_tools(tmp_path)["whatsapp_search_messages"]

    everywhere = _wa_json(search.execute(query="GOOD"))
    assert [(m["chat"], m["sender"]) for m in everywhere["messages"]] == [
        ("Work Group", "Dave"),
        ("Alice", "Bob"),
    ]
    assert everywhere["messages"][0]["time"] == "2024-03-20 09:01"

    by_sender = _wa_json(search.execute(query="good", sender="bob"))
    assert [m["text"] for m in by_sender["messages"]] == [
        "Good thanks! Working on the project."
    ]
    in_chat = _wa_json(search.execute(query="good", chat="work"))
    assert in_chat["total_matches"] == 1
    dated = _wa_json(search.execute(query="good", since="2024-02-01", limit=5))
    assert [m["chat"] for m in dated["messages"]] == ["Work Group"]


def test_read_chat_returns_the_most_recent_messages(tmp_path: Path) -> None:
    _write_chat(tmp_path, "Work Group.txt", _CHAT_WORK)
    read = _wa_tools(tmp_path)["whatsapp_read_chat"]

    result = _wa_json(read.execute(chat="work group", limit=2))

    assert result["chat"] == "Work Group"
    assert result["total_messages"] == 4
    assert [m["sender"] for m in result["messages"]] == ["Carol", "Eve"]
    assert _wa_json(read.execute(chat="Work", before="2024-03-20"))["messages"] == []


@pytest.mark.parametrize(
    ("tool", "params", "message"),
    [
        ("whatsapp_read_chat", {"chat": "Nobody"}, "No chat matches 'Nobody'"),
        ("whatsapp_read_chat", {"chat": "Chat"}, "2 chats match 'Chat'"),
        ("whatsapp_read_chat", {"chat": "../../etc/passwd"}, "No chat matches"),
        ("whatsapp_read_chat", {}, "'chat' must be a non-empty string"),
        ("whatsapp_search_messages", {"query": ""}, "'query' must be"),
        (
            "whatsapp_search_messages",
            {"query": "x", "since": "January"},
            "'since' must be a date",
        ),
    ],
)
def test_tools_report_bad_arguments(
    tmp_path: Path, tool: str, params: dict, message: str
) -> None:
    _write_chat(tmp_path, "Chat with Alice.txt", _CHAT_ALICE)
    _write_chat(tmp_path, "Chat with Frank.txt", _CHAT_OLD)

    result = _wa_tools(tmp_path)[tool].execute(**params)

    assert result.success is False
    assert message in result.content


def test_tools_fail_clearly_when_the_folder_is_gone(tmp_path: Path) -> None:
    import shutil

    folder = tmp_path / "exports"
    folder.mkdir()
    _write_chat(folder, "Alice.txt", _CHAT_ALICE)
    tools = _wa_tools(folder)
    shutil.rmtree(folder)

    result = tools["whatsapp_list_chats"].execute()

    assert result.success is False
    assert "no longer exists" in result.content
