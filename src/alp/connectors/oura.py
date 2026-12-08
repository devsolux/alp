"""Oura Ring connector — sleep, readiness, and activity via REST API v2.

Uses a Personal Access Token (PAT) stored in the connector config dir.
All API calls are in module-level functions for easy mocking in tests.
Agents get a read tool for the daily summaries of a date range.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.connectors.agent_tools import (
    ConnectorTool,
    ConnectorToolError,
    optional_str,
)
from alp.connectors.oauth import ReconnectRequiredError
from alp.core.config import DEFAULT_CONFIG_DIR
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

_OURA_API_BASE = "https://api.ouraring.com/v2/usercollection"
_DEFAULT_TOKEN_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "oura.json")
_DATA_TYPES = ("sleep", "daily_readiness", "daily_activity")
# A guard against a ``next_token`` that never ends.
_MAX_PAGES = 50
# The longest range one tool call reads.
_MAX_TOOL_DAYS = 92


def _oura_api_get(
    token: str, endpoint: str, params: dict[str, str] | None = None
) -> dict[str, Any]:
    """Call an Oura API v2 endpoint."""
    resp = httpx.get(
        f"{_OURA_API_BASE}/{endpoint}",
        headers={"Authorization": f"Bearer {token}"},
        params=params or {},
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


def _sleep_seconds(item: dict[str, Any]) -> float:
    value = item.get("total_sleep_duration")
    return float(value) if isinstance(value, int | float) else 0.0


def _compact(item: dict[str, Any]) -> dict[str, Any]:
    """Drop an item's time series (5-minute samples) for a tool result.

    Sleep and activity items carry long sample lists and encoded strings that
    would crowd out the scores and totals an agent needs.
    """
    out: dict[str, Any] = {}
    for key, value in item.items():
        if isinstance(value, dict) and isinstance(value.get("items"), list):
            continue
        if isinstance(value, str) and len(value) > 120:
            continue
        if isinstance(value, list) and len(value) > 20:
            continue
        out[key] = value
    return out


def _date_param(params: Mapping[str, Any], key: str) -> date | None:
    value = optional_str(params, key, max_len=40)
    if value is None:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        raise ConnectorToolError(f"'{key}' must be a date like 2026-01-31.") from None


@ConnectorRegistry.register("oura")
class OuraConnector(BaseConnector):
    """Sync sleep, readiness, and activity data from Oura Ring."""

    connector_id = "oura"
    display_name = "Oura Ring"
    auth_type = "token"

    def __init__(self, *, token_path: str = _DEFAULT_TOKEN_PATH) -> None:
        self._token_path = Path(token_path)
        self._status = SyncStatus()

    def _load_token(self) -> str:
        """Load the Oura PAT from disk."""
        data = json.loads(self._token_path.read_text(encoding="utf-8"))
        return data["token"]

    def set_token(self, token: str) -> None:
        """Validate and persist an Oura personal access token."""
        token = token.strip()
        if not token:
            raise ValueError("An Oura personal access token is required")
        _oura_api_get(token, "personal_info")
        from alp.security.file_utils import secure_write_json

        secure_write_json(self._token_path, {"token": token})

    def is_connected(self) -> bool:
        try:
            return bool(self._load_token())
        except (OSError, KeyError, json.JSONDecodeError):
            return False

    def disconnect(self) -> None:
        if self._token_path.exists():
            self._token_path.unlink()

    def _api_get(
        self, token: str, endpoint: str, params: dict[str, str]
    ) -> dict[str, Any]:
        """Call the API; a refused token asks the user to reconnect.

        A personal access token cannot be refreshed, so a 401 means the user
        must paste a new one. 403, 429 and 5xx propagate with their status.
        """
        try:
            return _oura_api_get(token, endpoint, params=params)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 401:
                raise
            raise ReconnectRequiredError(
                self.display_name,
                "Oura refused the personal access token: it has expired or was "
                "revoked.",
            ) from None

    def _items(
        self, token: str, data_type: str, start: date, end: date
    ) -> Iterator[dict[str, Any]]:
        """Yield every item of *data_type* from *start* to *end*, page by page.

        ``end_date`` is sent as the day after *end*, so *end* is included
        whether the API reads the bound as inclusive or exclusive.
        """
        params = {
            "start_date": start.isoformat(),
            "end_date": (end + timedelta(days=1)).isoformat(),
        }
        next_token: str | None = None
        for _ in range(_MAX_PAGES):
            page_params = {
                **params,
                **({"next_token": next_token} if next_token else {}),
            }
            data = self._api_get(token, data_type, page_params)
            for item in data.get("data") or []:
                if isinstance(item, dict):
                    yield item
            token_value = data.get("next_token")
            next_token = token_value if isinstance(token_value, str) else None
            if not next_token:
                return

    def sync(
        self, *, since: datetime | None = None, cursor: str | None = None
    ) -> Iterator[Document]:
        """Yield Documents for sleep, readiness, and activity.

        Oura's days are the user's local days, so ``since`` (naive local or
        aware) is turned into a local date.
        """
        token = self._load_token()
        today = datetime.now().astimezone().date()
        start = (
            to_utc(since).astimezone().date()
            if since is not None
            else today - timedelta(days=7)
        )

        for data_type in _DATA_TYPES:
            items = list(self._items(token, data_type, start, today))
            if data_type == "sleep":
                yield from self._sleep_documents(items, start)
                continue
            for item in items:
                yield self._document(data_type, item, item.get("day") or str(start))

        self._status.state = "idle"
        self._status.last_sync = datetime.now(UTC)

    def _sleep_documents(
        self, items: list[dict[str, Any]], start: date
    ) -> Iterator[Document]:
        """One document per sleep period.

        A day can have several periods (a night and a nap). The longest keeps
        the ``oura-sleep-<day>`` id; the others add their own id, so the
        pipeline no longer drops all but the first of a day.
        """
        by_day: dict[str, list[dict[str, Any]]] = {}
        for item in items:
            by_day.setdefault(str(item.get("day") or start), []).append(item)
        for day, periods in by_day.items():
            periods.sort(key=_sleep_seconds, reverse=True)
            yield self._document("sleep", periods[0], day)
            for index, period in enumerate(periods[1:], start=1):
                suffix = str(period.get("id") or index)
                yield self._document("sleep", period, day, suffix=suffix)

    @staticmethod
    def _document(
        data_type: str, item: dict[str, Any], day: str, *, suffix: str = ""
    ) -> Document:
        try:
            # The day's local midnight, in UTC.
            timestamp = to_utc(datetime.fromisoformat(day))
        except ValueError:
            timestamp = datetime.now(UTC)
        return Document(
            doc_id=f"oura-{data_type}-{day}" + (f"-{suffix}" if suffix else ""),
            source="oura",
            doc_type=data_type,
            content=json.dumps(item),
            title=f"Oura {data_type.replace('_', ' ').title()} — {day}",
            timestamp=timestamp,
            metadata={"data_type": data_type, "day": day},
        )

    def sync_status(self) -> SyncStatus:
        return self._status

    # ------------------------------------------------------------------
    # Agent tools (read only: a personal access token cannot write)
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[BaseTool]:
        return [
            ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name="oura_daily_summaries",
                description=(
                    "Read Oura Ring summaries for a date range: sleep periods "
                    "(durations, efficiency, heart rate, HRV), daily readiness "
                    "(score, temperature deviation, contributors) and daily "
                    "activity (score, steps, calories). Time series are left out."
                ),
                handler=self._tool_daily_summaries,
                parameters={
                    "type": "object",
                    "properties": {
                        "data_type": {
                            "type": "string",
                            "enum": ["all", *_DATA_TYPES],
                            "description": "Which summaries (default all).",
                        },
                        "start_date": {
                            "type": "string",
                            "description": "First day, YYYY-MM-DD (default 6 days "
                            "before end_date).",
                        },
                        "end_date": {
                            "type": "string",
                            "description": "Last day, YYYY-MM-DD (default today).",
                        },
                    },
                    "additionalProperties": False,
                },
            )
        ]

    def _tool_daily_summaries(self, **params: Any) -> dict[str, Any]:
        data_type = params.get("data_type") or "all"
        if data_type != "all" and data_type not in _DATA_TYPES:
            raise ConnectorToolError(
                f"'data_type' must be one of: all, {', '.join(_DATA_TYPES)}."
            )
        end = _date_param(params, "end_date") or datetime.now().astimezone().date()
        start = _date_param(params, "start_date") or end - timedelta(days=6)
        if start > end:
            raise ConnectorToolError("'start_date' is after 'end_date'.")
        if (end - start).days >= _MAX_TOOL_DAYS:
            raise ConnectorToolError(
                f"Ask for at most {_MAX_TOOL_DAYS} days at a time."
            )
        try:
            token = self._load_token()
        except (OSError, KeyError, json.JSONDecodeError):
            raise ConnectorToolError("Oura Ring is not connected.") from None
        types = _DATA_TYPES if data_type == "all" else (data_type,)
        result: dict[str, Any] = {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        }
        for kind in types:
            result[kind] = [
                _compact(item)
                for item in self._items(token, kind, start, end)
                # The end bound is sent a day late; keep the range asked for.
                if start.isoformat() <= str(item.get("day", "")) <= end.isoformat()
            ]
        return result
