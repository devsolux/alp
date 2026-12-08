"""Weather connector — current conditions and forecast via OpenWeatherMap API.

Uses an API key stored in the connector config dir.
All API calls are in module-level functions for easy mocking in tests.
While connected it gives agents ``weather_current`` and ``weather_forecast``,
which default to the location saved with the connector.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from alp.connectors._stubs import BaseConnector, Document, SyncStatus
from alp.core.paths import get_config_dir
from alp.core.registry import ConnectorRegistry

if TYPE_CHECKING:
    from alp.tools._stubs import BaseTool

logger = logging.getLogger(__name__)

_CURRENT_WEATHER_URL = "https://api.openweathermap.org/data/2.5/weather"
_FORECAST_URL = "https://api.openweathermap.org/data/2.5/forecast"
_STATUS_DETAILS = {
    400: "the request was invalid",
    401: "authentication failed",
    404: "the location was not found",
    429: "the provider rate limit was exceeded",
}


class _WeatherRequestLogFilter(logging.Filter):
    """Keep OpenWeatherMap query credentials out of HTTPX request logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                arg.copy_set_param("appid", "[REDACTED]")
                if isinstance(arg, httpx.URL)
                and arg.host == "api.openweathermap.org"
                and "appid" in arg.params
                else arg
                for arg in record.args
            )
        return True


# HTTPX logs successful requests at INFO, including the URL query. Sanitize
# only this provider's credential parameter; preserve other request logging.
# Connector discovery can reload this module, so install the filter only once.
_httpx_logger = logging.getLogger("httpx")
_filter_name = "alp.weather.credentials"
if not any(getattr(f, "name", None) == _filter_name for f in _httpx_logger.filters):
    _httpx_logger.addFilter(_WeatherRequestLogFilter(_filter_name))


class WeatherAPIError(RuntimeError):
    """A credential-safe error returned by the OpenWeatherMap API."""


def _weather_api_get(url: str, params: dict[str, str]) -> dict[str, Any]:
    """Call an OpenWeatherMap API endpoint without leaking query credentials."""
    try:
        resp = httpx.get(url, params=params, timeout=30.0)
        resp.raise_for_status()
        payload = resp.json()
    except httpx.HTTPStatusError as exc:
        # The exception string contains the full request URL, including appid.
        # Never surface provider-controlled text: it could echo a query value.
        status = exc.response.status_code
        detail = _STATUS_DETAILS.get(status, "the request failed")
        raise WeatherAPIError(
            f"OpenWeatherMap returned HTTP {status}: {detail}"
        ) from None
    except httpx.RequestError:
        # RequestError also formats the request URL, so do not interpolate it.
        raise WeatherAPIError("OpenWeatherMap could not be reached") from None
    except (TypeError, ValueError):
        raise WeatherAPIError(
            "OpenWeatherMap returned an invalid JSON response"
        ) from None

    if not isinstance(payload, dict):
        raise WeatherAPIError("OpenWeatherMap returned an invalid response")
    return payload


def fetch_weather(
    *,
    api_key: str,
    location: str,
    units: str,
    language: str,
    include_forecast: bool = False,
    forecast_count: int = 8,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Fetch weather for a caller-provided location from fixed API endpoints."""
    common_params = {
        "q": location,
        "appid": api_key,
        "units": units,
        "lang": language,
    }
    current = _weather_api_get(_CURRENT_WEATHER_URL, params=common_params)
    forecast = None
    if include_forecast:
        forecast = _weather_api_get(
            _FORECAST_URL,
            params={**common_params, "cnt": str(forecast_count)},
        )
    return current, forecast


@ConnectorRegistry.register("weather")
class WeatherConnector(BaseConnector):
    """Fetch current weather and short-term forecast from OpenWeatherMap."""

    connector_id = "weather"
    display_name = "Weather"
    auth_type = "token"

    def __init__(self, *, token_path: str | None = None) -> None:
        self._token_path = (
            Path(token_path)
            if token_path is not None
            else get_config_dir() / "connectors" / "weather.json"
        )
        self._status = SyncStatus()

    def _load_config(self) -> dict[str, str]:
        """Load API key and location from disk."""
        data = json.loads(self._token_path.read_text(encoding="utf-8"))
        return data

    def stored_location(self) -> str:
        """Return the saved location, or ``""`` when unavailable."""
        try:
            value = self._load_config().get("location", "")
        except (AttributeError, json.JSONDecodeError, OSError, TypeError):
            return ""
        return value.strip() if isinstance(value, str) else ""

    def stored_api_key(self) -> str | None:
        """Return the stored connector key, or ``None`` when unavailable."""
        try:
            value = self._load_config().get("api_key", "")
        except (AttributeError, json.JSONDecodeError, OSError, TypeError):
            return None
        if not isinstance(value, str):
            return None
        return value.strip() or None

    def configure(self, *, api_key: str, location: str) -> None:
        """Validate and persist the API key and required location."""
        api_key = api_key.strip()
        location = location.strip()
        if not api_key:
            raise ValueError("An OpenWeather API key is required")
        if not location:
            raise ValueError("A weather location is required")
        fetch_weather(
            api_key=api_key,
            location=location,
            units="imperial",
            language="en",
        )
        from alp.security.file_utils import secure_write_json

        secure_write_json(
            self._token_path,
            {"api_key": api_key, "location": location},
        )

    def is_connected(self) -> bool:
        if not self._token_path.exists():
            return False
        try:
            data = json.loads(self._token_path.read_text(encoding="utf-8"))
            return bool(data.get("api_key"))
        except (AttributeError, json.JSONDecodeError, OSError, TypeError):
            return False

    def disconnect(self) -> None:
        if self._token_path.exists():
            self._token_path.unlink()

    def sync(
        self, *, since: datetime | None = None, cursor: str | None = None
    ) -> Iterator[Document]:
        """Yield Documents for current weather and forecast."""
        config = self._load_config()
        api_key = config["api_key"]
        location = config.get("location", "San Francisco,CA")

        # Current weather
        current, forecast = fetch_weather(
            api_key=api_key,
            location=location,
            units="imperial",
            language="en",
            include_forecast=True,
            forecast_count=4,
        )
        main = current.get("main", {})
        weather_desc = ", ".join(
            w.get("description", "") for w in current.get("weather", [])
        )
        content = (
            f"Temperature: {main.get('temp')}°F, "
            f"Conditions: {weather_desc}, "
            f"Humidity: {main.get('humidity')}%, "
            f"Wind: {current.get('wind', {}).get('speed')} mph"
        )
        yield Document(
            doc_id=f"weather-current-{location}",
            source="weather",
            doc_type="current",
            content=content,
            title=f"Current Weather — {location}",
            timestamp=datetime.now(UTC),
            metadata={
                "location": location,
                "temp": main.get("temp"),
                "conditions": weather_desc,
                "humidity": main.get("humidity"),
                "wind_speed": current.get("wind", {}).get("speed"),
            },
        )

        # Forecast (next ~12 hours, 4 x 3-hour intervals)
        summaries = []
        for entry in (forecast or {}).get("list", []):
            dt_txt = entry.get("dt_txt", "")
            temp = entry.get("main", {}).get("temp")
            desc = ", ".join(w.get("description", "") for w in entry.get("weather", []))
            summaries.append(f"{dt_txt}: {temp}°F, {desc}")
        forecast_content = "Forecast:\n" + "\n".join(summaries)

        yield Document(
            doc_id=f"weather-forecast-{location}",
            source="weather",
            doc_type="forecast",
            content=forecast_content,
            title=f"Weather Forecast — {location}",
            timestamp=datetime.now(UTC),
            metadata={"location": location},
        )

        self._status.state = "idle"
        self._status.last_sync = datetime.now(UTC)

    def sync_status(self) -> SyncStatus:
        return self._status

    # ------------------------------------------------------------------
    # Agent tools
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[BaseTool]:
        """Current conditions and forecast; nothing is fetched here."""
        # Imported here: alp.tools loads every tool module, and the weather
        # tool imports this module.
        from alp.connectors.agent_tools import ConnectorTool

        common: dict[str, Any] = {
            "location": {
                "type": "string",
                "description": (
                    "City, region or 'city,country-code', such as 'Vienna,AT'. "
                    "Defaults to the location saved with the Weather source."
                ),
            },
            "units": {
                "type": "string",
                "enum": ["metric", "imperial"],
                "description": "Defaults to [tools.weather].units (metric).",
            },
            "language": {
                "type": "string",
                "description": "OpenWeatherMap language code such as 'en' or 'de'.",
            },
        }
        forecast = {
            **common,
            "hours": {
                "type": "integer",
                "description": "Forecast horizon in hours, 3 to 120 (default 24).",
            },
        }
        return [
            ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name="weather_current",
                description=(
                    "Current weather (temperature, feels-like, conditions, "
                    "humidity, wind, rain) from OpenWeatherMap."
                ),
                handler=self._tool_current,
                parameters={
                    "type": "object",
                    "properties": common,
                    "additionalProperties": False,
                },
                timeout_seconds=40.0,
            ),
            ConnectorTool(
                connector_id=self.connector_id,
                connector_name=self.display_name,
                name="weather_forecast",
                description=(
                    "Current weather plus the 3-hour forecast intervals for the "
                    "next hours, from OpenWeatherMap."
                ),
                handler=self._tool_forecast,
                parameters={
                    "type": "object",
                    "properties": forecast,
                    "additionalProperties": False,
                },
                timeout_seconds=70.0,
            ),
        ]

    def _tool_current(self, **params: Any) -> str:
        return self._tool_weather(params, include_forecast=False)

    def _tool_forecast(self, **params: Any) -> str:
        return self._tool_weather(params, include_forecast=True)

    def _tool_weather(
        self, params: Mapping[str, Any], *, include_forecast: bool
    ) -> str:
        """Run the ``get_weather`` tool with this connector's key and location."""
        from types import SimpleNamespace

        from alp.connectors.agent_tools import ConnectorToolError, bounded_int
        from alp.tools.weather import WeatherTool

        api_key = self.stored_api_key()
        if api_key is None:
            raise ConnectorToolError(
                "The Weather source has no OpenWeather API key. Connect it again."
            )
        location = self.stored_location()
        units, language = "metric", "en"
        try:
            from alp.core.config import load_config

            settings = load_config().tools.weather
            location = location or str(settings.default_location or "")
            units = str(settings.units or units)
            language = str(settings.lang or language)
        except Exception:
            logger.debug("Weather settings unavailable; using defaults", exc_info=True)
        tool = WeatherTool(
            api_key=api_key,
            connector=self,
            config=SimpleNamespace(
                provider="openweathermap",
                default_location=location,
                units=units,
                lang=language,
            ),
        )
        arguments = {
            key: params[key]
            for key in ("location", "units", "language")
            if params.get(key) not in (None, "")
        }
        if include_forecast:
            arguments["include_forecast"] = True
            arguments["forecast_hours"] = bounded_int(
                params, "hours", default=24, low=3, high=120
            )
        result = tool.execute(**arguments)
        if not result.success:
            raise ConnectorToolError(str(result.content))
        return str(result.content)


__all__ = ["WeatherAPIError", "WeatherConnector", "fetch_weather"]
