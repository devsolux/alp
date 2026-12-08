"""Strava connector — recent activities via REST API v3.

Uses OAuth2 tokens stored locally. Strava access tokens expire after six hours:
a 401 refreshes the token once with the stored refresh token and retries.
Agents get read tools for recent activities and one activity's details; the
``activity:read_all`` scope grants no writes.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from alp.connectors._stubs import BaseConnector, Document, SyncStatus
from alp.connectors.agent_tools import ConnectorTool, ConnectorToolError, bounded_int
from alp.connectors.oauth import call_with_token_refresh, stored_token
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

_STRAVA_API_BASE = "https://www.strava.com/api/v3"
_STRAVA_TOKEN_URL = "https://www.strava.com/oauth/token"
_STRAVA_ACTIVITY_URL = "https://www.strava.com/activities/{}"
_DEFAULT_TOKEN_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "strava.json")


# Strava's largest page size for list endpoints.
_PAGE_SIZE = 200
# A guard against a server that ignores ``page``: 100,000 activities.
_MAX_PAGES = 500
# Pages one tool call reads: 1,000 activities.
_TOOL_MAX_PAGES = 5
# Lists of a detailed activity a tool result keeps, each cut to 50 entries.
_DETAIL_LISTS = ("laps", "splits_metric")


def _scalars(record: dict[str, Any]) -> dict[str, Any]:
    """The plain fields of *record*: no nested objects, lists or tokens.

    Drops the map polyline, the athlete and gear objects and long strings,
    which would crowd an agent's context without helping it.
    """
    return {
        key: value
        for key, value in record.items()
        if not isinstance(value, dict | list)
        and "token" not in key
        and not (isinstance(value, str) and len(value) > 2000)
    }


def _activity_summary(activity: dict[str, Any]) -> dict[str, Any]:
    summary = _scalars(activity)
    if isinstance(activity.get("id"), int):
        summary["url"] = _STRAVA_ACTIVITY_URL.format(activity["id"])
    return summary


def _activity_start(activity: dict[str, Any]) -> datetime:
    """Return when *activity* started, as an aware UTC datetime.

    ``start_date`` is UTC. ``start_date_local`` is the wall-clock time where
    the activity happened, but Strava sends it with a ``Z`` suffix, so reading
    it would shift every activity by the athlete's UTC offset.
    """
    try:
        return datetime.fromisoformat(activity["start_date"]).astimezone(UTC)
    except (KeyError, TypeError, ValueError):
        return datetime.now(UTC)


def _strava_api_get(
    token: str, endpoint: str, params: dict[str, Any] | None = None
) -> Any:
    """Call a Strava API v3 endpoint."""
    resp = httpx.get(
        f"{_STRAVA_API_BASE}/{endpoint}",
        headers={"Authorization": f"Bearer {token}"},
        params=params or {},
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


def _strava_refresh_token(
    client_id: str, client_secret: str, refresh_token: str
) -> dict[str, Any]:
    """Refresh an expired Strava OAuth2 token.

    Strava answers with a new access token and a refresh token that replaces
    the old one, which stops working at once.
    """
    resp = httpx.post(
        _STRAVA_TOKEN_URL,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


@ConnectorRegistry.register("strava")
class StravaConnector(BaseConnector):
    """Sync recent activities from Strava."""

    connector_id = "strava"
    display_name = "Strava"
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
        """Return Strava OAuth authorization URL."""
        from urllib.parse import urlencode

        from alp.connectors.oauth import (
            cli_redirect_uri,
            get_client_credentials,
            get_provider_for_connector,
        )

        provider = get_provider_for_connector("strava")
        if not provider:
            return "https://www.strava.com/settings/api"
        creds = get_client_credentials(provider)
        if not creds:
            return "https://www.strava.com/settings/api"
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

    def _api_get(self, endpoint: str, params: dict[str, str]) -> Any:
        """Call the API with the stored token; refresh once after a 401."""
        return call_with_token_refresh(
            lambda token: _strava_api_get(token, endpoint, params=params),
            credentials_path=str(self._token_path),
            display_name=self.display_name,
            refresh_fn=_strava_refresh_token,
        )

    def sync(
        self, *, since: datetime | None = None, cursor: str | None = None
    ) -> Iterator[Document]:
        # ``timestamp()`` reads a naive ``since`` as local time and converts an
        # aware one exactly, so both give the right epoch.
        after_epoch = int((since or datetime.now() - timedelta(days=7)).timestamp())

        # The list is paginated: read pages until one comes back short.
        for page in range(1, _MAX_PAGES + 1):
            activities = self._api_get(
                "athlete/activities",
                params={
                    "after": str(after_epoch),
                    "per_page": str(_PAGE_SIZE),
                    "page": str(page),
                },
            )
            if not isinstance(activities, list):
                break
            for act in activities:
                yield Document(
                    doc_id=f"strava-{act['id']}",
                    source="strava",
                    doc_type=act.get("type", "Activity").lower(),
                    content=json.dumps(act),
                    title=act.get("name", "Untitled Activity"),
                    timestamp=_activity_start(act),
                    url=_STRAVA_ACTIVITY_URL.format(act["id"]),
                    metadata={
                        "distance_m": act.get("distance", 0),
                        "moving_time_s": act.get("moving_time", 0),
                        "sport_type": act.get("sport_type", ""),
                    },
                )
            if len(activities) < _PAGE_SIZE:
                break

        self._status.state = "idle"
        self._status.last_sync = datetime.now(UTC)

    def sync_status(self) -> SyncStatus:
        return self._status

    # ------------------------------------------------------------------
    # Agent tools (read only: activity:read_all grants no writes)
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[BaseTool]:
        return [
            ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name="strava_recent_activities",
                description=(
                    "List the athlete's Strava activities of the last days, newest "
                    "first: id, name, sport type, start time, distance (m), moving "
                    "and elapsed time (s), elevation gain, speeds and heart rate."
                ),
                handler=self._tool_recent_activities,
                parameters={
                    "type": "object",
                    "properties": {
                        "days": {
                            "type": "integer",
                            "description": "How many days back (default 7, at "
                            "most 365).",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum activities (default 20, at "
                            "most 100).",
                        },
                    },
                    "additionalProperties": False,
                },
            ),
            ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name="strava_get_activity",
                description=(
                    "Read one Strava activity in detail: its description, "
                    "calories, device, laps and per-kilometre splits."
                ),
                handler=self._tool_get_activity,
                parameters={
                    "type": "object",
                    "properties": {
                        "id": {
                            "type": "integer",
                            "description": "Activity id from strava_recent_activities.",
                        }
                    },
                    "required": ["id"],
                    "additionalProperties": False,
                },
            ),
        ]

    def _tool_recent_activities(self, **params: Any) -> dict[str, Any]:
        days = bounded_int(params, "days", default=7, low=1, high=365)
        limit = bounded_int(params, "limit", default=20, low=1, high=100)
        after = int((datetime.now(UTC) - timedelta(days=days)).timestamp())
        activities: list[dict[str, Any]] = []
        for page in range(1, _TOOL_MAX_PAGES + 1):
            batch = self._api_get(
                "athlete/activities",
                params={
                    "after": str(after),
                    "per_page": str(_PAGE_SIZE),
                    "page": str(page),
                },
            )
            if not isinstance(batch, list):
                break
            activities += [a for a in batch if isinstance(a, dict)]
            if len(batch) < _PAGE_SIZE:
                break
        # Sorted here: the order Strava lists them in depends on the query.
        activities.sort(key=_activity_start, reverse=True)
        return {
            "days": days,
            "total": len(activities),
            "activities": [_activity_summary(a) for a in activities[:limit]],
        }

    def _tool_get_activity(self, **params: Any) -> dict[str, Any]:
        activity_id = params.get("id")
        if isinstance(activity_id, str) and activity_id.strip().isdecimal():
            activity_id = int(activity_id.strip())
        if (
            isinstance(activity_id, bool)
            or not isinstance(activity_id, int)
            or not 1 <= activity_id < 2**63
        ):
            raise ConnectorToolError("'id' must be a positive integer activity id.")
        try:
            activity = self._api_get(f"activities/{activity_id}", params={})
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                raise ConnectorToolError(
                    f"Strava has no activity {activity_id} for this athlete."
                ) from None
            raise
        if not isinstance(activity, dict):
            raise ConnectorToolError("Strava returned no activity.")
        detail = _activity_summary(activity)
        for key in _DETAIL_LISTS:
            entries = activity.get(key)
            if isinstance(entries, list):
                detail[key] = [_scalars(e) for e in entries[:50] if isinstance(e, dict)]
        return detail
