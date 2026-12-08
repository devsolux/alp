"""Spotify connector — recently played tracks via Spotify Web API.

Uses OAuth2 tokens stored locally. Requires user-read-recently-played scope.
Spotify access tokens expire after one hour: a 401 refreshes the token once
with the stored refresh token and retries. Agents get one read tool, the
recently played tracks; that scope allows nothing else (no top items, no
playback state or control).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.agent_tools import (
    ConnectorTool,
    ConnectorToolError,
    bounded_int,
    optional_str,
)
from alp.connectors.oauth import call_with_token_refresh, stored_token
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

_SPOTIFY_API_BASE = "https://api.spotify.com/v1"
_SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"
_DEFAULT_TOKEN_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "spotify.json")


def _spotify_api_get(
    token: str, endpoint: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Call a Spotify Web API endpoint."""
    resp = httpx.get(
        f"{_SPOTIFY_API_BASE}/{endpoint}",
        headers={"Authorization": f"Bearer {token}"},
        params=params or {},
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


def _played_at(value: object) -> datetime | None:
    """Parse a ``played_at`` such as ``2026-04-01T08:30:00.123Z`` as aware UTC."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _artists(track: dict[str, Any]) -> str:
    return ", ".join(
        str(artist.get("name", ""))
        for artist in track.get("artists") or []
        if isinstance(artist, dict) and artist.get("name")
    )


def _spotify_refresh_token(
    client_id: str, client_secret: str, refresh_token: str
) -> dict[str, Any]:
    """Refresh an expired Spotify access token (authorization code flow).

    The client authenticates with HTTP Basic auth. The response may omit
    ``refresh_token``, in which case the stored one stays valid.
    """
    resp = httpx.post(
        _SPOTIFY_TOKEN_URL,
        data={"grant_type": "refresh_token", "refresh_token": refresh_token},
        auth=(client_id, client_secret),
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


@ConnectorRegistry.register("spotify")
class SpotifyConnector(BaseConnector):
    """Sync recently played tracks from Spotify."""

    connector_id = "spotify"
    display_name = "Spotify"
    auth_type = "oauth"

    def __init__(self, *, token_path: str = _DEFAULT_TOKEN_PATH) -> None:
        self._token_path = Path(token_path)
        self._status = SyncStatus()

    def is_connected(self) -> bool:
        return bool(stored_token(str(self._token_path)))

    def disconnect(self) -> None:
        if self._token_path.exists():
            self._token_path.unlink()

    def auth_url(self) -> str:
        """Return Spotify OAuth authorization URL."""
        from urllib.parse import urlencode

        from alp.connectors.oauth import (
            cli_redirect_uri,
            get_client_credentials,
            get_provider_for_connector,
        )

        provider = get_provider_for_connector("spotify")
        if not provider:
            return "https://developer.spotify.com/dashboard"
        creds = get_client_credentials(provider)
        if not creds:
            return "https://developer.spotify.com/dashboard"
        client_id, _ = creds
        params = {
            "client_id": client_id,
            "redirect_uri": cli_redirect_uri(provider),
            "response_type": "code",
            "scope": " ".join(provider.scopes),
        }
        return f"{provider.auth_endpoint}?{urlencode(params)}"

    def handle_callback(self, code: str) -> None:
        """Exchange an authorization code from the CLI redirect and save tokens."""
        from alp.connectors.oauth import exchange_code_and_save

        exchange_code_and_save(
            self.connector_id, code, extra_paths=(str(self._token_path),)
        )

    def _api_get(self, endpoint: str, params: dict[str, str]) -> dict[str, Any]:
        """Call the API with the stored token; refresh once after a 401."""
        return call_with_token_refresh(
            lambda token: _spotify_api_get(token, endpoint, params=params),
            credentials_path=str(self._token_path),
            display_name=self.display_name,
            refresh_fn=_spotify_refresh_token,
        )

    def sync(
        self, *, since: datetime | None = None, cursor: str | None = None
    ) -> Iterator[Document]:
        # ``timestamp()`` reads a naive ``since`` as local time and converts an
        # aware one exactly, so both give the right epoch.
        after_ms = int((since or datetime.now() - timedelta(days=1)).timestamp() * 1000)

        data = self._api_get(
            "me/player/recently-played",
            params={"limit": "50", "after": str(after_ms)},
        )

        for item in data.get("items") or []:
            track = item.get("track") if isinstance(item, dict) else None
            if not isinstance(track, dict):
                continue  # A removed track comes back as null.
            played_at = item.get("played_at", "")
            artists = _artists(track)

            yield Document(
                doc_id=f"spotify-{track.get('id', '')}-{played_at}",
                source="spotify",
                doc_type="recently_played",
                content=json.dumps(item),
                title=f"{track.get('name', 'Unknown')} — {artists}",
                author=artists,
                timestamp=_played_at(played_at) or datetime.now(UTC),
                url=(track.get("external_urls") or {}).get("spotify", ""),
                metadata={
                    "track_name": track.get("name", ""),
                    "album": (track.get("album") or {}).get("name", ""),
                    "duration_ms": track.get("duration_ms", 0),
                },
            )

        self._status.state = "idle"
        self._status.last_sync = datetime.now(UTC)

    def sync_status(self) -> SyncStatus:
        return self._status

    # ------------------------------------------------------------------
    # Agent tools (user-read-recently-played allows only this read)
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[BaseTool]:
        return [
            ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name="spotify_recently_played",
                description=(
                    "List the tracks the user played most recently on Spotify, "
                    "newest first: when, track, artists, album, length and link. "
                    "Spotify keeps only the last 50 plays."
                ),
                handler=self._tool_recently_played,
                parameters={
                    "type": "object",
                    "properties": {
                        "limit": {
                            "type": "integer",
                            "description": "Maximum tracks (default 20, at most 50).",
                        },
                        "before": {
                            "type": "string",
                            "description": (
                                "Only plays before this ISO 8601 time, to page "
                                "back from the oldest play of a previous call."
                            ),
                        },
                    },
                    "additionalProperties": False,
                },
            )
        ]

    def _tool_recently_played(self, **params: Any) -> dict[str, Any]:
        limit = bounded_int(params, "limit", default=20, low=1, high=50)
        query = {"limit": str(limit)}
        before = optional_str(params, "before", max_len=60)
        if before is not None:
            try:
                moment = datetime.fromisoformat(before.replace("Z", "+00:00"))
            except ValueError:
                raise ConnectorToolError(
                    "'before' must be an ISO 8601 time like 2026-04-01T08:30:00Z."
                ) from None
            # A time without a zone is the user's local time.
            query["before"] = str(int(to_utc(moment).timestamp() * 1000))
        data = self._api_get("me/player/recently-played", params=query)
        plays = []
        for item in data.get("items") or []:
            track = item.get("track") if isinstance(item, dict) else None
            if not isinstance(track, dict):
                continue
            played = _played_at(item.get("played_at"))
            plays.append(
                {
                    "played_at": played.isoformat() if played else None,
                    "track": track.get("name", ""),
                    "artists": _artists(track),
                    "album": (track.get("album") or {}).get("name", ""),
                    "duration_ms": track.get("duration_ms"),
                    "url": (track.get("external_urls") or {}).get("spotify"),
                }
            )
        return {"plays": plays}
