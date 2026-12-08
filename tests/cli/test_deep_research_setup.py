"""Tests for the deep-research-setup CLI command."""

from __future__ import annotations

import gzip
import sqlite3
from pathlib import Path

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_fake_notes_db(db_path: Path) -> None:
    """Create a minimal Apple Notes SQLite database."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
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
    """)
    content = gzip.compress(b"Test note about meetings")
    conn.execute(
        "INSERT INTO ZICCLOUDSYNCINGOBJECT VALUES "
        "(1, NULL, 'Test Note', 694310400.0, 'n1', 1)"
    )
    conn.execute("INSERT INTO ZICNOTEDATA VALUES (1, ?, 1)", (content,))
    conn.commit()
    conn.close()


def _create_fake_imessage_db(db_path: Path) -> None:
    """Create a minimal iMessage SQLite database."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript("""
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
        CREATE TABLE chat (
            ROWID INTEGER PRIMARY KEY,
            chat_identifier TEXT, display_name TEXT
        );
        CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);
        CREATE TABLE message (
            ROWID INTEGER PRIMARY KEY, text TEXT, handle_id INTEGER,
            date INTEGER, is_from_me INTEGER
        );
    """)
    conn.execute("INSERT INTO handle VALUES (1, '+15551234567')")
    conn.execute("INSERT INTO chat VALUES (1, '+15551234567', 'Test Chat')")
    conn.execute("INSERT INTO chat_message_join VALUES (1, 1)")
    conn.execute(
        "INSERT INTO message VALUES (1, 'Hello from test', 1, 694310400000000000, 0)"
    )
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_detect_local_sources(tmp_path: Path) -> None:
    """Auto-detection finds Apple Notes and iMessage when DBs exist."""
    from alp.cli.deep_research_setup_cmd import detect_local_sources

    notes_db = tmp_path / "NoteStore.sqlite"
    imessage_db = tmp_path / "chat.db"
    _create_fake_notes_db(notes_db)
    _create_fake_imessage_db(imessage_db)

    sources = detect_local_sources(
        notes_db_path=notes_db,
        imessage_db_path=imessage_db,
        obsidian_vault_path=None,
    )
    ids = [s["connector_id"] for s in sources]
    assert "apple_notes" in ids
    assert "imessage" in ids


def test_detect_skips_missing_sources(tmp_path: Path) -> None:
    """Auto-detection skips sources whose files don't exist."""
    from alp.cli.deep_research_setup_cmd import detect_local_sources

    sources = detect_local_sources(
        notes_db_path=tmp_path / "nonexistent.sqlite",
        imessage_db_path=tmp_path / "nonexistent.db",
        obsidian_vault_path=None,
    )
    assert len(sources) == 0


def test_detect_includes_obsidian_when_vault_exists(tmp_path: Path) -> None:
    """Auto-detection includes Obsidian when vault path exists."""
    from alp.cli.deep_research_setup_cmd import detect_local_sources

    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# Hello")

    sources = detect_local_sources(
        notes_db_path=tmp_path / "nonexistent.sqlite",
        imessage_db_path=tmp_path / "nonexistent.db",
        obsidian_vault_path=vault,
    )
    ids = [s["connector_id"] for s in sources]
    assert "obsidian" in ids


def test_ingest_sources(tmp_path: Path) -> None:
    """ingest_sources connects and ingests documents into KnowledgeStore."""
    from alp.cli.deep_research_setup_cmd import (
        detect_local_sources,
        ingest_sources,
    )
    from alp.connectors.store import KnowledgeStore

    notes_db = tmp_path / "NoteStore.sqlite"
    _create_fake_notes_db(notes_db)

    sources = detect_local_sources(
        notes_db_path=notes_db,
        imessage_db_path=tmp_path / "nonexistent.db",
        obsidian_vault_path=None,
    )

    db_path = tmp_path / "knowledge.db"
    state_db = str(tmp_path / "sync_state.db")
    store = KnowledgeStore(str(db_path))
    total = ingest_sources(sources, store, state_db=state_db)

    assert total > 0
    assert store.count() > 0
    store.close()


def test_detect_token_sources_finds_connected(tmp_path: Path) -> None:
    """detect_token_sources finds sources with valid credential files."""
    from alp.cli.deep_research_setup_cmd import detect_token_sources

    connectors_dir = tmp_path / "connectors"
    connectors_dir.mkdir()
    (connectors_dir / "slack.json").write_text('{"token": "xoxb-test"}')
    (connectors_dir / "notion.json").write_text('{"token": "ntn_test"}')

    sources = detect_token_sources(connectors_dir=connectors_dir)
    ids = [s["connector_id"] for s in sources]
    assert "slack" in ids
    assert "notion" in ids


def test_detect_token_sources_skips_empty(tmp_path: Path) -> None:
    """detect_token_sources skips files with empty or invalid JSON."""
    from alp.cli.deep_research_setup_cmd import detect_token_sources

    connectors_dir = tmp_path / "connectors"
    connectors_dir.mkdir()
    (connectors_dir / "slack.json").write_text("{}")
    (connectors_dir / "notion.json").write_text("invalid json")

    sources = detect_token_sources(connectors_dir=connectors_dir)
    assert len(sources) == 0


def test_detect_token_sources_empty_dir(tmp_path: Path) -> None:
    """detect_token_sources returns empty list when no credential files exist."""
    from alp.cli.deep_research_setup_cmd import detect_token_sources

    connectors_dir = tmp_path / "connectors"
    connectors_dir.mkdir()

    sources = detect_token_sources(connectors_dir=connectors_dir)
    assert len(sources) == 0


def _prompt_recorder(answers: list[str]):
    """Return a fake ``click.prompt`` and the list of calls it records."""
    calls: list[tuple[str, bool]] = []
    queue = list(answers)

    def fake_prompt(text, *args, hide_input=False, **kwargs):
        calls.append((text, hide_input))
        return queue.pop(0)

    return fake_prompt, calls


def test_token_prompt_hides_the_secret_and_asks_for_a_slack_user_token(
    monkeypatch,
) -> None:
    """Regression: the token was echoed while typed, and Slack asked for an
    ``xoxb-`` bot token that the connector refuses."""
    from alp.cli import deep_research_setup_cmd as setup

    slack = next(t for t in setup._TOKEN_SOURCES if t["connector_id"] == "slack")
    assert "xoxp-" in slack["secret_label"]
    assert "xoxb" not in slack["secret_label"]

    fake_prompt, calls = _prompt_recorder([" xoxp-secret "])
    monkeypatch.setattr(setup.click, "prompt", fake_prompt)
    assert setup._prompt_credential(slack) == "xoxp-secret"
    assert calls == [("Paste your Slack user token (xoxp-...)", True)]


def test_mail_prompt_shows_the_address_and_hides_the_app_password(
    monkeypatch,
) -> None:
    from alp.cli import deep_research_setup_cmd as setup

    gmail = next(t for t in setup._TOKEN_SOURCES if t["connector_id"] == "gmail_imap")
    fake_prompt, calls = _prompt_recorder(["me@example.com", "abcd efgh"])
    monkeypatch.setattr(setup.click, "prompt", fake_prompt)

    assert setup._prompt_credential(gmail) == "me@example.com:abcd efgh"
    assert calls == [
        ("Email address", False),
        ("Paste your Gmail app password", True),
    ]


def test_rejected_credential_is_reported_without_the_secret(
    monkeypatch, tmp_path: Path
) -> None:
    """A refused token printed a traceback and ended the setup."""
    import io

    from rich.console import Console

    from alp.cli import deep_research_setup_cmd as setup

    class RejectingConnector:
        def handle_callback(self, code: str) -> None:
            raise ValueError(f"token {code} was refused")

    monkeypatch.setattr(setup, "DEFAULT_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(
        setup, "_instantiate_connector", lambda *_: RejectingConnector()
    )
    confirms = iter([True, False])
    monkeypatch.setattr(setup.click, "confirm", lambda *a, **k: next(confirms))
    fake_prompt, _calls = _prompt_recorder(["notion", "ntn_secret"])
    monkeypatch.setattr(setup.click, "prompt", fake_prompt)
    out = io.StringIO()

    connected = setup._prompt_connect_sources(Console(file=out, width=200))

    assert connected == []
    text = out.getvalue()
    assert "Notion is not connected: token *** was refused" in text
    assert "ntn_secret" not in text


def test_detect_token_sources_needs_a_finished_outlook_sign_in(
    tmp_path: Path,
) -> None:
    """Outlook signs in with Microsoft OAuth: a saved app registration alone
    (client ID and secret, no access token) is not a connected source."""
    from alp.cli.deep_research_setup_cmd import detect_token_sources

    connectors_dir = tmp_path / "connectors"
    connectors_dir.mkdir()
    creds = connectors_dir / "outlook.json"
    creds.write_text('{"client_id": "app-id", "client_secret": "app-secret"}')
    assert detect_token_sources(connectors_dir=connectors_dir) == []

    creds.write_text(
        '{"access_token": "at", "refresh_token": "rt", '
        '"client_id": "app-id", "client_secret": "app-secret"}'
    )
    ids = [
        s["connector_id"] for s in detect_token_sources(connectors_dir=connectors_dir)
    ]
    assert ids == ["outlook"]


def test_outlook_is_not_offered_as_a_pasted_credential(
    monkeypatch, tmp_path: Path
) -> None:
    """Regression: setup asked for an Outlook app password, which Microsoft no
    longer accepts. It now points to ``alp connect outlook`` instead."""
    import io

    import click
    from rich.console import Console

    from alp.cli import deep_research_setup_cmd as setup

    outlook = next(t for t in setup._TOKEN_SOURCES if t["connector_id"] == "outlook")
    assert "secret_label" not in outlook
    assert "asks_email" not in outlook

    monkeypatch.setattr(setup, "DEFAULT_CONFIG_DIR", tmp_path)
    confirms = iter([True, False])
    monkeypatch.setattr(setup.click, "confirm", lambda *a, **k: next(confirms))
    offered: list[list[str]] = []

    def fake_prompt(text, *args, type=None, **kwargs):  # noqa: A002
        if isinstance(type, click.Choice):
            offered.append(list(type.choices))
        raise click.Abort()

    monkeypatch.setattr(setup.click, "prompt", fake_prompt)
    out = io.StringIO()

    try:
        setup._prompt_connect_sources(Console(file=out, width=200))
    except click.Abort:
        pass

    assert "run `alp connect outlook`" in out.getvalue()
    assert offered and "outlook" not in offered[0]
    assert "gmail_imap" in offered[0]


def test_ingesting_a_mac_app_connects_it(monkeypatch, tmp_path: Path) -> None:
    """Agreeing to ingest is the opt-in a local connector needs.

    Without it the app's data was indexed while the Connectors page showed the
    connector as not connected and agents got none of its tools.
    """
    from click.testing import CliRunner

    from alp.cli import deep_research_setup_cmd as setup
    from alp.connectors import _local_access

    class LocalNotes:
        connector_id = "apple_notes"
        display_name = "Apple Notes"
        auth_type = "local"

    synced: list[str] = []

    class FakeEngine:
        def __init__(self, *_a, **_k) -> None:
            pass

        def sync(self, connector) -> int:
            synced.append(connector.connector_id)
            return 3

    granted: list[str] = []
    monkeypatch.setattr(setup, "DEFAULT_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(
        setup,
        "detect_local_sources",
        lambda **_: [
            {"connector_id": "apple_notes", "display_name": "Apple Notes", "config": {}}
        ],
    )
    monkeypatch.setattr(setup, "detect_token_sources", lambda: [])
    monkeypatch.setattr(setup, "_prompt_connect_sources", lambda _console: [])
    monkeypatch.setattr(setup, "_instantiate_connector", lambda *_: LocalNotes())
    monkeypatch.setattr(setup, "SyncEngine", FakeEngine)
    monkeypatch.setattr(setup, "available_embedder", lambda: object())
    monkeypatch.setattr(
        _local_access, "connect_local", lambda cid, _c: granted.append(cid)
    )

    result = CliRunner().invoke(setup.deep_research_setup, ["--skip-chat"], input="y\n")

    assert result.exit_code == 0, result.output
    assert granted == ["apple_notes"]
    assert synced == ["apple_notes"]
