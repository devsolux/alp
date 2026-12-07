"""Tests for SpotifyConnector — Spotify Web API."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

# Imported at collection, before the autouse registry clear, so the
# decorator's registration does not collide with register_value below.
from alp.connectors.spotify import SpotifyConnector
from alp.core.registry import ConnectorRegistry


def test_spotify_registered():
    ConnectorRegistry.register_value("spotify", SpotifyConnector)
    assert ConnectorRegistry.contains("spotify")
    cls = ConnectorRegistry.get("spotify")
    assert cls.connector_id == "spotify"
    assert cls.display_name == "Spotify"
    assert cls.auth_type == "oauth"


_RECENTLY_PLAYED_RESPONSE = {
    "items": [
        {
            "played_at": "2026-04-01T08:30:00Z",
            "track": {
                "id": "track1",
                "name": "Bohemian Rhapsody",
                "artists": [{"name": "Queen"}],
                "album": {"name": "A Night at the Opera"},
                "duration_ms": 354000,
                "external_urls": {"spotify": "https://open.spotify.com/track/track1"},
            },
        },
        {
            "played_at": "2026-04-01T08:25:00Z",
            "track": {
                "id": "track2",
                "name": "Stairway to Heaven",
                "artists": [{"name": "Led Zeppelin"}],
                "album": {"name": "Led Zeppelin IV"},
                "duration_ms": 482000,
                "external_urls": {"spotify": "https://open.spotify.com/track/track2"},
            },
        },
    ]
}


@pytest.fixture()
def connector(tmp_path):
    from alp.connectors.spotify import SpotifyConnector

    token_path = tmp_path / "spotify.json"
    token_path.write_text('{"access_token": "fake-token"}', encoding="utf-8")
    return SpotifyConnector(token_path=str(token_path))


def test_sync_yields_tracks(connector):
    with patch(
        "alp.connectors.spotify._spotify_api_get",
        return_value=_RECENTLY_PLAYED_RESPONSE,
    ):
        docs = list(connector.sync(since=datetime(2026, 4, 1)))

    assert len(docs) == 2
    assert docs[0].source == "spotify"
    assert docs[0].doc_type == "recently_played"
    assert "Queen" in docs[0].title
    assert docs[0].metadata["track_name"] == "Bohemian Rhapsody"


@pytest.mark.parametrize(
    "contents",
    [
        '{"client_id": "id", "client_secret": "secret"}',
        '{"access_token": ""}',
        "not-json",
    ],
)
def test_client_registration_file_is_not_connected(
    tmp_path: Path,
    contents: str,
) -> None:
    from alp.connectors.spotify import SpotifyConnector

    token_path = tmp_path / "spotify.json"
    token_path.write_text(contents, encoding="utf-8")

    assert SpotifyConnector(token_path=str(token_path)).is_connected() is False


# ---------------------------------------------------------------------------
# since handling, token refresh and error statuses
# ---------------------------------------------------------------------------


def _status_error(status: int) -> Exception:
    import httpx

    request = httpx.Request(
        "GET", "https://api.spotify.com/v1/me/player/recently-played"
    )
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


def _full_tokens(tmp_path: Path) -> Path:
    import json

    token_path = tmp_path / "spotify.json"
    token_path.write_text(
        json.dumps(
            {
                "access_token": "expired-access",
                "refresh_token": "refresh-1",
                "client_id": "client-id",
                "client_secret": "client-secret",
            }
        ),
        encoding="utf-8",
    )
    return token_path


@pytest.mark.parametrize(
    "since",
    [
        datetime(2026, 4, 1, 8, 0, tzinfo=UTC),
        datetime(2026, 4, 1, 8, 0, tzinfo=UTC).astimezone().replace(tzinfo=None),
    ],
    ids=["aware", "naive-local"],
)
def test_sync_after_param_from_naive_and_aware_since(connector, since) -> None:
    with patch(
        "alp.connectors.spotify._spotify_api_get", return_value={"items": []}
    ) as api_get:
        assert list(connector.sync(since=since)) == []

    params = api_get.call_args.kwargs["params"]
    expected_ms = int(datetime(2026, 4, 1, 8, 0, tzinfo=UTC).timestamp() * 1000)
    assert params == {"limit": "50", "after": str(expected_ms)}


def test_401_refreshes_once_persists_tokens_and_retries(tmp_path: Path) -> None:
    import json
    import stat

    token_path = _full_tokens(tmp_path)
    seen_tokens: list[str] = []

    def api_get(token, endpoint, params=None):
        seen_tokens.append(token)
        if token == "expired-access":
            raise _status_error(401)
        return _RECENTLY_PLAYED_RESPONSE

    # Spotify may leave out refresh_token; the stored one then stays valid.
    refresh_response = {
        "access_token": "fresh-access",
        "token_type": "Bearer",
        "expires_in": 3600,
        "scope": "user-read-recently-played",
    }
    with (
        patch("alp.connectors.spotify._spotify_api_get", side_effect=api_get),
        patch(
            "alp.connectors.spotify._spotify_refresh_token",
            return_value=refresh_response,
        ) as refresh,
    ):
        docs = list(SpotifyConnector(token_path=str(token_path)).sync())

    assert len(docs) == 2
    assert seen_tokens == ["expired-access", "fresh-access"]
    refresh.assert_called_once_with("client-id", "client-secret", "refresh-1")
    stored = json.loads(token_path.read_text(encoding="utf-8"))
    assert stored["access_token"] == "fresh-access"
    assert stored["refresh_token"] == "refresh-1"
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600


def test_401_without_refresh_token_asks_to_reconnect(connector) -> None:
    from alp.connectors.oauth import ReconnectRequiredError

    with (
        patch(
            "alp.connectors.spotify._spotify_api_get", side_effect=_status_error(401)
        ),
        pytest.raises(ReconnectRequiredError) as info,
    ):
        list(connector.sync())

    assert str(info.value).endswith("Disconnect Spotify and connect it again.")
    assert "fake-token" not in str(info.value)


def test_expired_refresh_token_asks_to_reconnect(tmp_path: Path) -> None:
    """Spotify answers invalid_grant (HTTP 400) once the refresh token expires."""
    from alp.connectors.oauth import ReconnectRequiredError

    token_path = _full_tokens(tmp_path)
    with (
        patch(
            "alp.connectors.spotify._spotify_api_get", side_effect=_status_error(401)
        ),
        patch(
            "alp.connectors.spotify._spotify_refresh_token",
            side_effect=_status_error(400),
        ),
        pytest.raises(ReconnectRequiredError, match="refused the stored refresh"),
    ):
        list(SpotifyConnector(token_path=str(token_path)).sync())


@pytest.mark.parametrize("status", [403, 429])
def test_403_and_429_raise_without_refresh(tmp_path: Path, status: int) -> None:
    import httpx

    token_path = _full_tokens(tmp_path)
    with (
        patch(
            "alp.connectors.spotify._spotify_api_get",
            side_effect=_status_error(status),
        ),
        patch(
            "alp.connectors.spotify._spotify_refresh_token",
            side_effect=AssertionError("only a 401 refreshes"),
        ),
        pytest.raises(httpx.HTTPStatusError) as info,
    ):
        list(SpotifyConnector(token_path=str(token_path)).sync())

    assert str(status) in str(info.value)


def test_refresh_helper_uses_basic_auth() -> None:
    from unittest.mock import MagicMock

    from alp.connectors.spotify import _spotify_refresh_token

    response = MagicMock()
    response.json.return_value = {"access_token": "a"}
    with patch("alp.connectors.spotify.httpx.post", return_value=response) as post:
        assert _spotify_refresh_token("cid", "secret", "refresh") == {
            "access_token": "a"
        }

    assert post.call_args.args == ("https://accounts.spotify.com/api/token",)
    assert post.call_args.kwargs["data"] == {
        "grant_type": "refresh_token",
        "refresh_token": "refresh",
    }
    # Authorization code flow: client credentials go in a Basic header.
    assert post.call_args.kwargs["auth"] == ("cid", "secret")
    assert post.call_args.kwargs["timeout"] == 30.0
    response.raise_for_status.assert_called_once()


def test_handle_callback_exchanges_code_with_cli_redirect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import alp.connectors.oauth as oauth_mod

    conn_dir = tmp_path / "connectors"
    monkeypatch.setattr(oauth_mod, "_CONNECTORS_DIR", conn_dir)
    oauth_mod.save_client_credentials(oauth_mod.OAUTH_PROVIDERS["spotify"], "c", "s")

    with patch(
        "alp.connectors.oauth._exchange_token",
        return_value={"access_token": "access", "refresh_token": "refresh"},
    ) as exchange:
        SpotifyConnector(token_path=str(conn_dir / "spotify.json")).handle_callback(
            "code-123"
        )

    assert exchange.call_args.args[-1] == "http://127.0.0.1:8888/callback"
    assert SpotifyConnector(token_path=str(conn_dir / "spotify.json")).is_connected()
