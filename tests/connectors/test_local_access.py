"""Tests for the opt-in of local connectors (``_local_access``).

A local connector needs no credential, so it is connected only after the user
connects it: before, finding its data on the Mac was enough, and every agent
got its write tools without the user asking.
"""

from __future__ import annotations

import json
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from alp.connectors import _apple, _local_access
from alp.connectors._local_access import LocalAccessError, connect_local
from tests.connectors.apple_fakes import fresh_opt_in, refuse_subprocess

_LOCAL_IDS = (
    "apple_calendar",
    "apple_contacts",
    "apple_health",
    "apple_mail",
    "apple_music",
    "apple_notes",
    "apple_reminders",
    "hackernews",
    "icloud_drive",
    "imessage",
)


@pytest.fixture(autouse=True)
def _not_connected():
    yield from fresh_opt_in(*_LOCAL_IDS, "test_local")


@pytest.fixture
def on_a_mac(monkeypatch):
    """A Mac with every Apple app installed; no script may run."""
    monkeypatch.setattr(_apple, "is_macos", lambda: True)
    monkeypatch.setattr(_apple, "app_installed", lambda name: True)
    refuse_subprocess(monkeypatch)


# --- the opt-in file -------------------------------------------------------


def test_grant_writes_an_owner_only_file():
    _local_access.grant("test_local")
    path = _local_access.access_path("test_local")
    assert path.name == "test_local.json"
    assert path.parent.name == "connectors"
    assert json.loads(path.read_text()) == {"enabled": True}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert _local_access.granted("test_local") is True


def test_grant_and_revoke_are_idempotent():
    _local_access.grant("test_local")
    _local_access.grant("test_local")
    assert _local_access.granted("test_local") is True
    _local_access.revoke("test_local")
    _local_access.revoke("test_local")
    assert _local_access.granted("test_local") is False
    assert not _local_access.access_path("test_local").exists()


@pytest.mark.parametrize(
    "content", ["", "not json", "[]", '{"enabled": "yes"}', '{"enabled": false}']
)
def test_granted_is_false_for_a_malformed_file(content):
    path = _local_access.access_path("test_local")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    assert _local_access.granted("test_local") is False


@pytest.mark.parametrize("bad", ["../escape", "Apple", "", "a/b", "x" * 65, None])
def test_bad_ids_are_refused_and_never_granted(bad):
    assert _local_access.granted(bad) is False
    with pytest.raises(ValueError):
        _local_access.grant(bad)
    with pytest.raises(ValueError):
        _local_access.revoke(bad)


def test_granted_never_raises_when_the_home_is_unusable(monkeypatch):
    from alp.core.paths import ConfigurationError

    def refuse():
        raise ConfigurationError("ALP home is inside the source tree")

    # A context, so the fixture that revokes after the test sees the real home.
    with monkeypatch.context() as patched:
        patched.setattr(_local_access, "get_config_dir", refuse)
        assert _local_access.granted("test_local") is False


# --- connect_local ---------------------------------------------------------


class _Local:
    connector_id = "test_local"
    display_name = "Test Source"

    def __init__(self, *, problem: str | None = None, readable: bool = True):
        self.problem = problem
        self.readable = readable

    def local_setup_problem(self) -> str | None:
        return self.problem

    def is_connected(self) -> bool:
        return _local_access.granted(self.connector_id) and self.readable


def test_connect_local_keeps_the_opt_in():
    connect_local("test_local", _Local())
    assert _local_access.granted("test_local") is True


def test_connect_local_refuses_with_the_problem_and_revokes():
    with pytest.raises(LocalAccessError, match="^Grant Full Disk Access.$"):
        connect_local("test_local", _Local(problem="Grant Full Disk Access."))
    assert _local_access.granted("test_local") is False


def test_connect_local_refuses_when_still_not_connected():
    with pytest.raises(
        LocalAccessError,
        match="^Test Source found nothing it can read on this Mac.$",
    ):
        connect_local("test_local", _Local(readable=False))
    assert _local_access.granted("test_local") is False


def test_connect_local_revokes_when_the_check_fails():
    class Broken(_Local):
        def local_setup_problem(self):
            raise OSError("disk gone")

    with pytest.raises(OSError):
        connect_local("test_local", Broken())
    assert _local_access.granted("test_local") is False


# --- every local connector -------------------------------------------------


def _readable(connector_id: str, tmp_path: Path) -> Any:
    """Return *connector_id* with its data present and readable in tmp_path."""
    from alp.connectors.apple_calendar import AppleCalendarConnector
    from alp.connectors.apple_contacts import AppleContactsConnector
    from alp.connectors.apple_health import AppleHealthConnector
    from alp.connectors.apple_mail import AppleMailConnector
    from alp.connectors.apple_music import AppleMusicConnector
    from alp.connectors.apple_notes import AppleNotesConnector
    from alp.connectors.apple_reminders import AppleRemindersConnector
    from alp.connectors.hackernews import HackerNewsConnector
    from alp.connectors.icloud_drive import ICloudDriveConnector
    from alp.connectors.imessage import IMessageConnector

    db = tmp_path / "store.sqlite"
    db.touch()  # SQLite opens an empty file as an empty database
    folder = tmp_path / "folder"
    folder.mkdir()
    factories: dict[str, Callable[[], Any]] = {
        "apple_calendar": lambda: AppleCalendarConnector(db_path=str(db)),
        "apple_contacts": lambda: AppleContactsConnector(db_path=str(db)),
        "apple_health": lambda: AppleHealthConnector(
            export_path=str(db), healthkit_db_path=str(tmp_path / "none")
        ),
        "apple_mail": lambda: AppleMailConnector(mail_dir=str(folder)),
        "apple_music": AppleMusicConnector,
        "apple_notes": lambda: AppleNotesConnector(db_path=str(db)),
        "apple_reminders": AppleRemindersConnector,
        "hackernews": HackerNewsConnector,
        "icloud_drive": lambda: ICloudDriveConnector(root=str(folder)),
        "imessage": lambda: IMessageConnector(db_path=str(db)),
    }
    return factories[connector_id]()


@pytest.mark.parametrize("connector_id", _LOCAL_IDS)
def test_local_connector_needs_the_opt_in(connector_id, tmp_path, on_a_mac):
    connector = _readable(connector_id, tmp_path)
    assert connector.connector_id == connector_id
    assert connector.auth_type == "local"
    # The data is there, but the user never connected it.
    assert connector.is_connected() is False
    assert connector.local_setup_problem() is None

    connect_local(connector_id, connector)
    assert connector.is_connected() is True

    connector.disconnect()
    assert connector.is_connected() is False
    assert _local_access.granted(connector_id) is False
    connector.disconnect()  # idempotent


def _missing(connector_id: str, tmp_path: Path) -> Any:
    """Return *connector_id* with nothing to read in tmp_path."""
    from alp.connectors.apple_calendar import AppleCalendarConnector
    from alp.connectors.apple_contacts import AppleContactsConnector
    from alp.connectors.apple_health import AppleHealthConnector
    from alp.connectors.apple_mail import AppleMailConnector
    from alp.connectors.apple_notes import AppleNotesConnector
    from alp.connectors.icloud_drive import ICloudDriveConnector
    from alp.connectors.imessage import IMessageConnector

    gone = tmp_path / "gone"
    return {
        "apple_calendar": lambda: AppleCalendarConnector(db_path=str(gone)),
        "apple_contacts": lambda: AppleContactsConnector(db_path=str(gone)),
        "apple_health": lambda: AppleHealthConnector(
            export_path=str(gone / "export.xml"),
            healthkit_db_path=str(gone / "healthdb_secure.sqlite"),
        ),
        "apple_mail": lambda: AppleMailConnector(mail_dir=str(gone)),
        "apple_notes": lambda: AppleNotesConnector(db_path=str(gone)),
        "icloud_drive": lambda: ICloudDriveConnector(root=str(gone)),
        "imessage": lambda: IMessageConnector(db_path=str(gone)),
    }[connector_id]()


@pytest.mark.parametrize(
    "connector_id, message",
    [
        ("apple_calendar", "The Calendar data was not found"),
        ("apple_contacts", "The Contacts data was not found"),
        ("apple_health", "ALP found no Health data on this Mac"),
        ("apple_mail", "Mail is not set up on this Mac"),
        ("apple_notes", "The Notes data was not found"),
        ("icloud_drive", "iCloud Drive was not found on this Mac"),
        ("imessage", "The Messages data was not found"),
    ],
)
def test_connect_refuses_when_the_data_is_missing(
    connector_id, message, tmp_path, on_a_mac
):
    connector = _missing(connector_id, tmp_path)
    with pytest.raises(LocalAccessError, match=f"^{message}"):
        connect_local(connector_id, connector)
    assert _local_access.granted(connector_id) is False
    assert connector.is_connected() is False


@pytest.mark.parametrize(
    "connector_id, app",
    [
        ("apple_calendar", "Calendar"),
        ("apple_contacts", "Contacts"),
        ("apple_notes", "Notes"),
        ("imessage", "Messages"),
    ],
)
def test_connect_names_full_disk_access_when_macos_refuses(
    connector_id, app, tmp_path, on_a_mac
):
    """``stat`` works without Full Disk Access; opening the store does not."""
    connector = _readable(connector_id, tmp_path)
    (tmp_path / "store.sqlite").unlink()
    (tmp_path / "store.sqlite").mkdir()  # exists, but SQLite can't open it
    with pytest.raises(LocalAccessError) as refused:
        connect_local(connector_id, connector)
    assert str(refused.value) == _apple.full_disk_access_message(app)
    assert _local_access.granted(connector_id) is False


def test_health_names_full_disk_access_for_healthkit(tmp_path, on_a_mac):
    from alp.connectors.apple_health import AppleHealthConnector

    healthkit = tmp_path / "healthdb_secure.sqlite"
    healthkit.mkdir()
    connector = AppleHealthConnector(
        export_path=str(tmp_path / "none.xml"), healthkit_db_path=str(healthkit)
    )
    assert connector.local_setup_problem() == _apple.full_disk_access_message("Health")


def test_health_export_needs_no_mac(tmp_path, monkeypatch):
    from alp.connectors.apple_health import AppleHealthConnector

    monkeypatch.setattr(_apple, "is_macos", lambda: False)
    export = tmp_path / "export.xml"
    export.write_text("<HealthData/>")
    connector = AppleHealthConnector(
        export_path=str(export), healthkit_db_path=str(tmp_path / "none")
    )
    assert connector.local_setup_problem() is None


@pytest.mark.parametrize(
    "connector_id, display_name",
    [
        ("apple_calendar", "Apple Calendar"),
        ("apple_contacts", "Apple Contacts"),
        ("apple_mail", "Apple Mail"),
        ("apple_music", "Apple Music"),
        ("apple_notes", "Apple Notes"),
        ("apple_reminders", "Apple Reminders"),
        ("icloud_drive", "iCloud Drive"),
        ("imessage", "iMessage"),
    ],
)
def test_connect_refuses_off_a_mac(connector_id, display_name, tmp_path, monkeypatch):
    connector = _readable(connector_id, tmp_path)
    monkeypatch.setattr(_apple, "is_macos", lambda: False)
    with pytest.raises(LocalAccessError, match=f"^{display_name} works only on a Mac"):
        connect_local(connector_id, connector)
    assert _local_access.granted(connector_id) is False


@pytest.mark.parametrize(
    "connector_id, app",
    [
        ("apple_mail", "Mail"),
        ("apple_music", "Music"),
        ("apple_reminders", "Reminders"),
    ],
)
def test_connect_refuses_without_the_app(connector_id, app, tmp_path, monkeypatch):
    connector = _readable(connector_id, tmp_path)
    monkeypatch.setattr(_apple, "is_macos", lambda: True)
    monkeypatch.setattr(_apple, "app_installed", lambda name: False)
    with pytest.raises(
        LocalAccessError, match=f"^The {app} app is not installed on this Mac.$"
    ):
        connect_local(connector_id, connector)


def test_hackernews_has_no_setup_problem():
    from alp.connectors.hackernews import HackerNewsConnector

    assert HackerNewsConnector().local_setup_problem() is None


def test_present_answers_false_where_stat_raises(tmp_path):
    """Python 3.13's ``Path.exists`` raises for a folder the user can't enter."""
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        with pytest.raises(PermissionError):
            (locked / "chat.db").exists()
        assert _apple.present(locked / "chat.db") is False
    finally:
        locked.chmod(0o700)
