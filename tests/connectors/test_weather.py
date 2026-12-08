"""Tests for WeatherConnector — OpenWeatherMap API."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry


def test_weather_registered():
    """WeatherConnector is discoverable via ConnectorRegistry."""
    from alp.connectors.weather import WeatherConnector

    ConnectorRegistry.register_value("weather", WeatherConnector)
    assert ConnectorRegistry.contains("weather")
    cls = ConnectorRegistry.get("weather")
    assert cls.connector_id == "weather"
    assert cls.display_name == "Weather"
    assert cls.auth_type == "token"


_CURRENT_RESPONSE = {
    "main": {"temp": 62.5, "humidity": 55},
    "weather": [{"description": "clear sky"}],
    "wind": {"speed": 8.2},
}

_FORECAST_RESPONSE = {
    "list": [
        {
            "dt_txt": "2026-04-02 12:00:00",
            "main": {"temp": 64.0},
            "weather": [{"description": "few clouds"}],
        },
        {
            "dt_txt": "2026-04-02 15:00:00",
            "main": {"temp": 66.0},
            "weather": [{"description": "scattered clouds"}],
        },
    ],
}


@pytest.fixture()
def connector(tmp_path):
    """WeatherConnector with fake config file."""
    from alp.connectors.weather import WeatherConnector

    config_path = tmp_path / "weather.json"
    config_path.write_text(
        '{"api_key": "fake-key", "location": "San Francisco,CA"}',
        encoding="utf-8",
    )
    return WeatherConnector(token_path=str(config_path))


def test_is_connected(connector):
    assert connector.is_connected() is True


def test_is_connected_no_file(tmp_path):
    from alp.connectors.weather import WeatherConnector

    c = WeatherConnector(token_path=str(tmp_path / "missing.json"))
    assert c.is_connected() is False


def test_sync_yields_two_documents(connector):
    """Sync returns one current weather and one forecast Document."""
    with patch(
        "alp.connectors.weather._weather_api_get",
        side_effect=[_CURRENT_RESPONSE, _FORECAST_RESPONSE],
    ):
        docs = list(connector.sync())

    assert len(docs) == 2
    assert all(isinstance(d, Document) for d in docs)

    current = docs[0]
    assert current.source == "weather"
    assert current.doc_type == "current"
    assert "62.5" in current.content
    assert "clear sky" in current.content
    assert "55" in current.content

    forecast = docs[1]
    assert forecast.doc_type == "forecast"
    assert "64.0" in forecast.content


def test_disconnect(connector):
    connector.disconnect()
    assert connector.is_connected() is False


def test_sync_timestamps_are_aware(connector):
    """Regression: documents and ``last_sync`` used naive local time."""
    with patch(
        "alp.connectors.weather._weather_api_get",
        side_effect=[_CURRENT_RESPONSE, _FORECAST_RESPONSE],
    ):
        docs = list(connector.sync())
    assert all(doc.timestamp.tzinfo is not None for doc in docs)
    assert connector.sync_status().last_sync.tzinfo is not None


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


@pytest.fixture()
def weather_settings(monkeypatch):
    """Pin [tools.weather] so the developer's config cannot leak in."""
    from types import SimpleNamespace

    settings = SimpleNamespace(default_location="", units="metric", lang="en")
    monkeypatch.setattr(
        "alp.core.config.load_config",
        lambda: SimpleNamespace(tools=SimpleNamespace(weather=settings)),
    )
    return settings


def _weather_tools(connector) -> dict:
    return {tool.spec.name: tool for tool in connector.agent_tools()}


def test_agent_tools_are_read_only_and_fetch_nothing(connector):
    with patch(
        "alp.connectors.weather._weather_api_get",
        side_effect=AssertionError("no network"),
    ):
        tools = _weather_tools(connector)
    assert {name: tool.spec.metadata["writes"] for name, tool in tools.items()} == {
        "weather_current": False,
        "weather_forecast": False,
    }


def test_current_defaults_to_the_saved_location(connector, weather_settings):
    import json

    with patch(
        "alp.connectors.weather._weather_api_get", return_value=_CURRENT_RESPONSE
    ) as api_get:
        result = _weather_tools(connector)["weather_current"].execute()

    assert result.success, result.content
    params = api_get.call_args.kwargs["params"]
    assert params["q"] == "San Francisco,CA"
    assert (params["units"], params["lang"]) == ("metric", "en")
    assert api_get.call_count == 1
    payload = json.loads(result.content)
    assert payload["current"]["temperature"] == 62.5
    assert "fake-key" not in result.content


def test_forecast_takes_a_location_units_and_hours(connector, weather_settings):
    import json

    with patch(
        "alp.connectors.weather._weather_api_get",
        side_effect=[_CURRENT_RESPONSE, _FORECAST_RESPONSE],
    ) as api_get:
        result = _weather_tools(connector)["weather_forecast"].execute(
            location="Vienna,AT", units="imperial", hours=6
        )

    assert result.success, result.content
    current_call, forecast_call = api_get.call_args_list
    assert current_call.kwargs["params"]["q"] == "Vienna,AT"
    assert forecast_call.kwargs["params"]["cnt"] == "2"
    assert forecast_call.kwargs["params"]["units"] == "imperial"
    assert len(json.loads(result.content)["forecast"]) == 2


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"units": "kelvin"}, "Units must be 'metric' or 'imperial'"),
        ({"location": "x" * 201}, "at most 200 characters"),
        ({"hours": "soon"}, "'hours' must be an integer"),
    ],
)
def test_tool_rejects_bad_arguments_without_a_request(
    connector, weather_settings, params, message
):
    with patch("alp.connectors.weather._weather_api_get") as api_get:
        result = _weather_tools(connector)["weather_forecast"].execute(**params)
    assert result.success is False
    assert message in result.content
    api_get.assert_not_called()


def test_tool_reports_provider_errors_without_the_key(connector, weather_settings):
    from alp.connectors.weather import WeatherAPIError

    with patch(
        "alp.connectors.weather._weather_api_get",
        side_effect=WeatherAPIError(
            "OpenWeatherMap returned HTTP 429: the provider rate limit was exceeded"
        ),
    ):
        result = _weather_tools(connector)["weather_current"].execute()
    assert result.success is False
    assert "HTTP 429" in result.content
    assert "fake-key" not in result.content


def test_tool_without_a_saved_key_asks_to_reconnect(tmp_path, weather_settings):
    from alp.connectors.weather import WeatherConnector

    config_path = tmp_path / "weather.json"
    config_path.write_text('{"api_key": "  ", "location": "Paris"}', encoding="utf-8")
    tools = _weather_tools(WeatherConnector(token_path=str(config_path)))
    with patch("alp.connectors.weather._weather_api_get") as api_get:
        result = tools["weather_current"].execute()
    assert result.success is False
    assert "Connect it again" in result.content
    api_get.assert_not_called()
