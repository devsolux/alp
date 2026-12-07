"""Live smoke tests for connectors that need real API credentials.

``tests/conftest.py`` points ``ALP_HOME`` at a fresh temp dir, so the default
credential paths are always empty here. Opt in by pointing ``ALP_LIVE_HOME`` at
the ALP home that holds your real credentials (usually ``~/.alp``)::

    ALP_LIVE_HOME=~/.alp LANGUAGE=en uv run pytest \\
        tests/connectors/test_new_connectors_live.py -m cloud -v

Without it every test skips and says why. The credential files are used in
place, never copied: when Strava or Spotify refresh an expired token, the new
tokens are written back to that file exactly as the app would (Strava stops
accepting the old refresh token, so refreshing a copy would break the real
file).
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from alp.connectors._stubs import Document

_LIVE_HOME_ENV = "ALP_LIVE_HOME"


def _live_credentials(*filenames: str) -> str:
    """Return the first existing ``connectors/<filename>`` in the live home."""
    raw = os.environ.get(_LIVE_HOME_ENV, "").strip()
    if not raw:
        pytest.skip(
            f"set {_LIVE_HOME_ENV} to the ALP home with your real credentials "
            "(for example ~/.alp) to run live connector tests"
        )
    connectors_dir = Path(raw).expanduser() / "connectors"
    for filename in filenames:
        path = connectors_dir / filename
        if path.is_file():
            return str(path)
    pytest.skip(f"no {' or '.join(filenames)} in {connectors_dir}")


@pytest.mark.cloud
class TestOuraLive:
    def test_sync_returns_documents(self):
        from alp.connectors.oura import OuraConnector

        conn = OuraConnector(token_path=_live_credentials("oura.json"))
        docs = list(conn.sync(since=datetime.now() - timedelta(days=1)))
        assert len(docs) > 0
        assert all(isinstance(d, Document) for d in docs)
        assert all(d.source == "oura" for d in docs)


@pytest.mark.cloud
class TestStravaLive:
    def test_sync_returns_documents(self):
        from alp.connectors.strava import StravaConnector

        conn = StravaConnector(token_path=_live_credentials("strava.json"))
        docs = list(conn.sync(since=datetime.now() - timedelta(days=7)))
        assert all(isinstance(d, Document) for d in docs)
        assert all(d.source == "strava" for d in docs)


@pytest.mark.cloud
class TestSpotifyLive:
    def test_sync_returns_documents(self):
        from alp.connectors.spotify import SpotifyConnector

        conn = SpotifyConnector(token_path=_live_credentials("spotify.json"))
        docs = list(conn.sync(since=datetime.now() - timedelta(days=1)))
        assert all(isinstance(d, Document) for d in docs)
        assert all(d.source == "spotify" for d in docs)


@pytest.mark.cloud
class TestGoogleTasksLive:
    def test_sync_returns_documents(self):
        from alp.connectors.google_tasks import GoogleTasksConnector

        conn = GoogleTasksConnector(
            credentials_path=_live_credentials("google_tasks.json", "google.json")
        )
        docs = list(conn.sync(since=datetime.now() - timedelta(days=7)))
        assert all(isinstance(d, Document) for d in docs)
        assert all(d.source == "google_tasks" for d in docs)


def test_live_credentials_come_from_the_opt_in_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: the live tests used default paths under the temp ALP_HOME
    and failed with FileNotFoundError. Not a cloud test: it makes no calls."""
    import json

    from alp.connectors.oura import OuraConnector

    connectors_dir = tmp_path / "connectors"
    connectors_dir.mkdir()
    (connectors_dir / "oura.json").write_text(
        json.dumps({"token": "placeholder"}), encoding="utf-8"
    )
    (connectors_dir / "google.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv(_LIVE_HOME_ENV, str(tmp_path))

    oura_path = _live_credentials("oura.json")
    assert oura_path == str(connectors_dir / "oura.json")
    assert OuraConnector(token_path=oura_path).is_connected()
    assert _live_credentials("google_tasks.json", "google.json") == str(
        connectors_dir / "google.json"
    )
