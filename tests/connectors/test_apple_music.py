"""Tests for AppleMusicConnector -- local Music.app via JXA.

``_music_api`` is replaced by a fake, so no Music.app interaction is needed.
The library script returns one array per track property.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from alp.connectors import _apple, _local_access
from alp.connectors import apple_music as module
from alp.connectors._stubs import Document
from alp.connectors.apple_music import AppleMusicConnector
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
    yield from fresh_opt_in("apple_music")


_LIBRARY = {
    "name": ["Bohemian Rhapsody", "Blinding Lights"],
    "artist": ["Queen", "The Weeknd"],
    "album": ["A Night at the Opera", "After Hours"],
    "duration": [354.0, 200.0],
    "genre": ["Rock", "Pop"],
    "played_count": [42, 18],
    "played_date": ["2026-03-15T14:30:00.000Z", None],
}


@pytest.fixture
def library(monkeypatch):
    fake = FakeScripts({"library": _LIBRARY})
    monkeypatch.setattr(module, "_music_api", fake)
    return fake


def test_apple_music_registered():
    """AppleMusicConnector is discoverable via ConnectorRegistry."""
    ConnectorRegistry.register_value("apple_music", AppleMusicConnector)
    cls = ConnectorRegistry.get("apple_music")
    assert cls.connector_id == "apple_music"
    assert cls.display_name == "Apple Music"
    assert cls.auth_type == "local"


def test_is_connected_runs_no_script(no_osascript, monkeypatch):
    """Regression: is_connected() ran osascript (up to 10 s) on every call."""
    monkeypatch.setattr(_apple, "is_macos", lambda: True)
    monkeypatch.setattr(_apple, "app_installed", lambda name: name == "Music")
    assert AppleMusicConnector().is_connected() is False  # never connected
    _local_access.grant("apple_music")
    assert AppleMusicConnector().is_connected() is True
    monkeypatch.setattr(_apple, "is_macos", lambda: False)
    assert AppleMusicConnector().is_connected() is False


def test_sync_yields_tracks(library):
    docs: list[Document] = list(AppleMusicConnector().sync())

    assert len(docs) == 2
    assert all(d.source == "apple_music" and d.doc_type == "track" for d in docs)
    queen, weeknd = docs
    assert queen.author == "Queen"
    assert "Bohemian Rhapsody" in queen.title
    content = json.loads(queen.content)
    assert content["album"] == "A Night at the Opera"
    assert content["play_count"] == 42
    assert content["played_date"] == "2026-03-15T14:30:00+00:00"
    assert queen.timestamp == datetime(2026, 3, 15, 14, 30, tzinfo=UTC)
    assert queen.metadata == {
        "album": "A Night at the Opera",
        "duration_s": 354.0,
        "genre": "Rock",
        "play_count": 42,
    }
    assert json.loads(weeknd.content)["played_date"] == "never"
    assert weeknd.timestamp.tzinfo is not None
    # doc_id stays the hash of name and artist.
    assert queen.doc_id == module._track_doc_id("Bohemian Rhapsody", "Queen")


def test_sync_since_aware_and_naive(library, new_york_time):
    """Tracks played before since are skipped; never-played ones stay."""
    after = list(AppleMusicConnector().sync(since=datetime(2026, 3, 16, tzinfo=UTC)))
    assert [d.author for d in after] == ["The Weeknd"]
    # 10:29 New York time is 14:29 UTC (DST), just before the play.
    naive = list(AppleMusicConnector().sync(since=datetime(2026, 3, 15, 10, 29)))
    assert [d.author for d in naive] == ["Queen", "The Weeknd"]
    naive = list(AppleMusicConnector().sync(since=datetime(2026, 3, 15, 10, 31)))
    assert [d.author for d in naive] == ["The Weeknd"]


def test_sync_raises_when_music_is_not_running(monkeypatch):
    """Regression: a failed read was an empty sync instead of an error."""
    fake = FakeScripts(
        {"library": raises_apple_error("Music is not running. Open the Music app.")}
    )
    monkeypatch.setattr(module, "_music_api", fake)
    connector = AppleMusicConnector()
    with pytest.raises(_apple.AppleError, match="not running"):
        list(connector.sync())
    assert connector.sync_status().state == "error"


def test_library_is_found_by_kind_not_name():
    """Regression: playlist "Library" is "Mediathek" on a German Mac."""
    script = module.ALL_SCRIPTS["library"]
    assert '"Library"' not in script
    assert 'kind() === "library"' in script


def test_disconnect_forgets_the_opt_in():
    _local_access.grant("apple_music")
    AppleMusicConnector().disconnect()
    assert _local_access.granted("apple_music") is False
    AppleMusicConnector().disconnect()  # idempotent


def test_tool_names_and_write_flags():
    assert tool_flags(AppleMusicConnector()) == {
        "apple_music_search": False,
        "apple_music_now_playing": False,
        "apple_music_play": True,
        "apple_music_pause": True,
    }


def test_search_and_now_playing(monkeypatch):
    playing = {
        "running": True,
        "state": "playing",
        "track": {"database_id": 7, "name": "Blinding Lights", "artist": "The Weeknd"},
        "position": 12.5,
    }
    fake = FakeScripts(
        {
            "search": {
                "count": 1,
                "tracks": [{"database_id": 7, "name": "Blinding Lights"}],
            },
            "now_playing": playing,
        }
    )
    monkeypatch.setattr(module, "_music_api", fake)
    connector = AppleMusicConnector()
    ok, content = run_tool(connector, "apple_music_search", query="weeknd", limit=999)
    assert ok and content["tracks"][0]["database_id"] == 7
    assert fake.payloads("search") == [{"query": "weeknd", "limit": 100}]
    ok, content = run_tool(connector, "apple_music_now_playing")
    assert ok and content == playing

    fake.answers["now_playing"] = {"running": False}
    ok, content = run_tool(connector, "apple_music_now_playing")
    assert content == {"running": False, "state": "not running"}


def test_play_and_pause(monkeypatch):
    fake = FakeScripts(
        {
            "play": {"running": True, "state": "playing"},
            "pause": {"running": True, "state": "paused"},
        }
    )
    monkeypatch.setattr(module, "_music_api", fake)
    connector = AppleMusicConnector()
    assert run_tool(connector, "apple_music_play", database_id=7)[0]
    assert run_tool(connector, "apple_music_play", query="queen")[0]
    assert run_tool(connector, "apple_music_play")[0]
    assert fake.payloads("play") == [{"database_id": 7}, {"query": "queen"}, {}]
    ok, content = run_tool(connector, "apple_music_pause")
    assert ok and content["state"] == "paused"


@pytest.mark.parametrize(
    "params, message",
    [
        ({"database_id": -1}, "positive"),
        ({"database_id": "7"}, "integer"),
        ({"database_id": 7, "query": "x"}, "not both"),
    ],
)
def test_play_rejects_bad_arguments(monkeypatch, params, message):
    fake = FakeScripts({"play": {}})
    monkeypatch.setattr(module, "_music_api", fake)
    ok, content = run_tool(AppleMusicConnector(), "apple_music_play", **params)
    assert not ok and message in content
    assert fake.payloads("play") == []
