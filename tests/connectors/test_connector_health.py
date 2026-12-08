"""Health check tests for all connectors.

Verifies that each connector can be instantiated, reports connection
status correctly, and has the required interface methods.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

# tests/conftest.py points ALP_HOME at a fresh temp dir, so the store checks
# below read a real knowledge.db only when this names your ALP home.
_LIVE_HOME_ENV = "ALP_LIVE_HOME"

# All connectors that should be testable without credentials
_LOCAL_CONNECTORS = [
    ("apple_notes", "alp.connectors.apple_notes", "AppleNotesConnector"),
    ("imessage", "alp.connectors.imessage", "IMessageConnector"),
    ("apple_reminders", "alp.connectors.apple_reminders", "AppleRemindersConnector"),
    ("apple_mail", "alp.connectors.apple_mail", "AppleMailConnector"),
    ("icloud_drive", "alp.connectors.icloud_drive", "ICloudDriveConnector"),
]

_TOKEN_CONNECTORS = [
    ("gmail_imap", "alp.connectors.gmail_imap", "GmailIMAPConnector"),
    ("outlook", "alp.connectors.outlook", "OutlookConnector"),
    ("slack", "alp.connectors.slack_connector", "SlackConnector"),
    ("notion", "alp.connectors.notion", "NotionConnector"),
    ("granola", "alp.connectors.granola", "GranolaConnector"),
    ("gdrive", "alp.connectors.gdrive", "GDriveConnector"),
    ("gcalendar", "alp.connectors.gcalendar", "GCalendarConnector"),
    ("gcontacts", "alp.connectors.gcontacts", "GContactsConnector"),
    ("dropbox", "alp.connectors.dropbox", "DropboxConnector"),
    ("gchat", "alp.connectors.gchat", "GChatConnector"),
    ("gdocs", "alp.connectors.gdocs", "GDocsConnector"),
    ("gsheets", "alp.connectors.gsheets", "GSheetsConnector"),
    ("gslides", "alp.connectors.gslides", "GSlidesConnector"),
]

_ALL_CONNECTORS = _LOCAL_CONNECTORS + _TOKEN_CONNECTORS


@pytest.mark.parametrize(
    "connector_id,module_path,class_name",
    _ALL_CONNECTORS,
    ids=[c[0] for c in _ALL_CONNECTORS],
)
def test_connector_instantiates(
    connector_id: str,
    module_path: str,
    class_name: str,
) -> None:
    """Every connector can be instantiated without errors."""
    import importlib

    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    instance = cls()
    assert instance is not None


@pytest.mark.parametrize(
    "connector_id,module_path,class_name",
    _ALL_CONNECTORS,
    ids=[c[0] for c in _ALL_CONNECTORS],
)
def test_connector_has_required_methods(
    connector_id: str,
    module_path: str,
    class_name: str,
) -> None:
    """Every connector implements the BaseConnector interface."""
    import importlib

    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    instance = cls()
    assert hasattr(instance, "is_connected")
    assert hasattr(instance, "disconnect")
    assert hasattr(instance, "sync")
    assert hasattr(instance, "sync_status")
    assert callable(instance.is_connected)
    assert callable(instance.disconnect)
    assert callable(instance.sync)


@pytest.mark.parametrize(
    "connector_id,module_path,class_name",
    _TOKEN_CONNECTORS,
    ids=[c[0] for c in _TOKEN_CONNECTORS],
)
def test_connector_not_connected_without_creds(
    connector_id: str,
    module_path: str,
    class_name: str,
) -> None:
    """Token connectors report not connected without credentials."""
    import importlib

    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    # Use a temp credentials path that doesn't exist
    try:
        instance = cls(credentials_path="/tmp/nonexistent_creds.json")
    except TypeError:
        instance = cls()
    assert instance.is_connected() is False


@pytest.mark.parametrize(
    "connector_id,module_path,class_name",
    _LOCAL_CONNECTORS,
    ids=[c[0] for c in _LOCAL_CONNECTORS],
)
def test_local_connector_not_connected_until_the_user_connects_it(
    connector_id: str,
    module_path: str,
    class_name: str,
) -> None:
    """A local connector needs the user's opt-in, even where its data exists.

    The opt-in is checked first, so this reads none of the Mac's data.
    """
    import importlib

    from alp.connectors import _local_access

    _local_access.revoke(connector_id)
    cls = getattr(importlib.import_module(module_path), class_name)
    assert cls.auth_type == "local"
    assert cls().is_connected() is False


@pytest.mark.parametrize(
    "connector_id,module_path,class_name",
    _ALL_CONNECTORS,
    ids=[c[0] for c in _ALL_CONNECTORS],
)
def test_connector_has_metadata(
    connector_id: str,
    module_path: str,
    class_name: str,
) -> None:
    """Every connector has connector_id, display_name, and auth_type."""
    import importlib

    mod = importlib.import_module(module_path)
    cls = getattr(mod, class_name)
    assert hasattr(cls, "connector_id")
    assert hasattr(cls, "display_name")
    assert hasattr(cls, "auth_type")
    assert cls.connector_id == connector_id
    assert isinstance(cls.display_name, str)
    assert cls.auth_type in ("oauth", "token", "local", "filesystem")


def _live_knowledge_db() -> Path:
    """Return the real ``knowledge.db`` named by ``ALP_LIVE_HOME``, or skip."""
    raw = os.environ.get(_LIVE_HOME_ENV, "").strip()
    if not raw:
        pytest.skip(
            f"set {_LIVE_HOME_ENV} to your ALP home (for example ~/.alp) to "
            "check its knowledge.db"
        )
    db_path = (Path(raw).expanduser() / "knowledge.db").resolve()
    if not db_path.is_file():
        pytest.skip(f"no knowledge.db in {db_path.parent}")
    return db_path


def _open_read_only(db_path: Path) -> sqlite3.Connection:
    # Read-only on purpose: KnowledgeStore() would run schema migrations on
    # the user's real database.
    return sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)


def test_knowledge_store_has_data() -> None:
    """A populated KnowledgeStore has chunks and at least one source.

    Opt-in through ``ALP_LIVE_HOME``; skips when the store is empty.
    """
    with closing(_open_read_only(_live_knowledge_db())) as conn:
        count = conn.execute("SELECT COUNT(*) FROM knowledge_chunks").fetchone()[0]
        if count == 0:
            pytest.skip("KnowledgeStore exists but has no indexed data")
        rows = conn.execute("SELECT DISTINCT source FROM knowledge_chunks").fetchall()

    assert [r[0] for r in rows], "No sources in KnowledgeStore"


def test_knowledge_store_sources_have_chunks() -> None:
    """Each source in a populated store has at least one chunk.

    Opt-in through ``ALP_LIVE_HOME``; skips when the store is empty.
    """
    with closing(_open_read_only(_live_knowledge_db())) as conn:
        rows = conn.execute(
            "SELECT source, COUNT(*) AS n FROM knowledge_chunks "
            "GROUP BY source ORDER BY n DESC"
        ).fetchall()

    if not rows:
        pytest.skip("KnowledgeStore exists but has no indexed data")
    for source, count in rows:
        assert count > 0, f"Source '{source}' has 0 chunks"


def test_live_store_checks_use_the_opt_in_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: the checks read DEFAULT_CONFIG_DIR, a temp dir, and always
    skipped. They must read the home named by ALP_LIVE_HOME, without writing."""
    db_path = tmp_path / "knowledge.db"
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("CREATE TABLE knowledge_chunks (source TEXT)")
        conn.execute("INSERT INTO knowledge_chunks VALUES ('notion')")
        conn.commit()
    before = db_path.read_bytes()
    monkeypatch.setenv(_LIVE_HOME_ENV, str(tmp_path))

    test_knowledge_store_has_data()
    test_knowledge_store_sources_have_chunks()

    assert db_path.read_bytes() == before


def test_live_store_checks_skip_without_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(_LIVE_HOME_ENV, raising=False)
    with pytest.raises(pytest.skip.Exception, match=_LIVE_HOME_ENV):
        _live_knowledge_db()
