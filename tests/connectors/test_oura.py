"""Tests for OuraConnector — Oura Ring REST API v2."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import patch

import pytest

from alp.connectors._stubs import Document
from alp.core.registry import ConnectorRegistry


def test_oura_registered():
    """OuraConnector is discoverable via ConnectorRegistry."""
    from alp.connectors.oura import OuraConnector

    ConnectorRegistry.register_value("oura", OuraConnector)
    assert ConnectorRegistry.contains("oura")
    cls = ConnectorRegistry.get("oura")
    assert cls.connector_id == "oura"
    assert cls.display_name == "Oura Ring"
    assert cls.auth_type == "token"


_SLEEP_RESPONSE = {
    "data": [
        {
            "day": "2026-04-01",
            "score": 85,
            "total_sleep_duration": 28800,
            "rem_sleep_duration": 5400,
            "deep_sleep_duration": 7200,
        }
    ]
}

_READINESS_RESPONSE = {
    "data": [
        {
            "day": "2026-04-01",
            "score": 78,
            "temperature_deviation": 0.1,
        }
    ]
}

_ACTIVITY_RESPONSE = {
    "data": [
        {
            "day": "2026-04-01",
            "score": 92,
            "steps": 8500,
            "active_calories": 450,
        }
    ]
}


@pytest.fixture()
def connector(tmp_path):
    """OuraConnector with fake token file."""
    from alp.connectors.oura import OuraConnector

    token_path = tmp_path / "oura.json"
    token_path.write_text('{"token": "fake-pat"}', encoding="utf-8")
    return OuraConnector(token_path=str(token_path))


def test_is_connected(connector):
    assert connector.is_connected() is True


def test_sync_yields_documents(connector):
    """Sync returns Documents for sleep, readiness, and activity."""
    with (
        patch(
            "alp.connectors.oura._oura_api_get",
            side_effect=[_SLEEP_RESPONSE, _READINESS_RESPONSE, _ACTIVITY_RESPONSE],
        ),
    ):
        docs = list(connector.sync(since=datetime(2026, 4, 1)))

    assert len(docs) == 3
    assert all(isinstance(d, Document) for d in docs)
    assert docs[0].source == "oura"
    assert docs[0].doc_type == "sleep"
    assert docs[1].doc_type == "daily_readiness"
    assert docs[2].doc_type == "daily_activity"
    assert "85" in docs[0].content  # sleep score


def test_disconnect(connector):
    connector.disconnect()
    assert connector.is_connected() is False


# ---------------------------------------------------------------------------
# Sync: pagination, since, several sleep periods, errors
# ---------------------------------------------------------------------------


def _status_error(status: int):
    import httpx

    request = httpx.Request("GET", "https://api.ouraring.com/v2/usercollection/sleep")
    return httpx.HTTPStatusError(
        f"HTTP {status}", request=request, response=httpx.Response(status)
    )


def _by_endpoint(responses: dict):
    """Answer each endpoint from a list of pages, recording the calls."""
    calls: list[tuple[str, dict]] = []

    def api_get(token, endpoint, params=None):
        calls.append((endpoint, dict(params or {})))
        pages = responses.get(endpoint, [{"data": []}])
        return pages.pop(0) if len(pages) > 1 else pages[0]

    return api_get, calls


def test_sync_follows_next_token(connector):
    """Regression: only the first page of each collection was read."""
    api_get, calls = _by_endpoint(
        {
            "daily_activity": [
                {"data": [{"day": "2026-04-01", "steps": 1}], "next_token": "p2"},
                {"data": [{"day": "2026-04-02", "steps": 2}], "next_token": None},
            ]
        }
    )
    with patch("alp.connectors.oura._oura_api_get", side_effect=api_get):
        docs = list(connector.sync(since=datetime(2026, 4, 1)))

    assert [d.doc_id for d in docs] == [
        "oura-daily_activity-2026-04-01",
        "oura-daily_activity-2026-04-02",
    ]
    activity = [params for endpoint, params in calls if endpoint == "daily_activity"]
    assert "next_token" not in activity[0]
    assert activity[1]["next_token"] == "p2"
    assert activity[1]["start_date"] == "2026-04-01"


def test_sync_keeps_every_sleep_period_of_a_day(connector):
    """Regression: a nap and the night on one day shared ``oura-sleep-<day>``,
    so the pipeline kept whichever came first and dropped the other."""
    api_get, _ = _by_endpoint(
        {
            "sleep": [
                {
                    "data": [
                        {
                            "id": "nap-1",
                            "day": "2026-04-01",
                            "total_sleep_duration": 1800,
                        },
                        {
                            "id": "night",
                            "day": "2026-04-01",
                            "total_sleep_duration": 27000,
                        },
                    ]
                }
            ]
        }
    )
    with patch("alp.connectors.oura._oura_api_get", side_effect=api_get):
        docs = list(connector.sync(since=datetime(2026, 4, 1)))

    assert [d.doc_id for d in docs] == [
        "oura-sleep-2026-04-01",
        "oura-sleep-2026-04-01-nap-1",
    ]
    # The longest period keeps the day's id (and is what the digest shows).
    assert '"night"' in docs[0].content


@pytest.mark.parametrize("aware", [True, False], ids=["aware", "naive-local"])
def test_since_becomes_a_local_date_and_today_is_included(connector, aware):
    from datetime import UTC, timedelta

    since = datetime(2026, 4, 1, 12, 0, tzinfo=UTC)
    if not aware:
        since = since.astimezone().replace(tzinfo=None)
    api_get, calls = _by_endpoint({})
    with patch("alp.connectors.oura._oura_api_get", side_effect=api_get):
        list(connector.sync(since=since))

    expected_start = since.astimezone().date().isoformat()
    tomorrow = (datetime.now().astimezone().date() + timedelta(days=1)).isoformat()
    assert {params["start_date"] for _, params in calls} == {expected_start}
    assert {params["end_date"] for _, params in calls} == {tomorrow}


def test_documents_are_dated_in_utc(connector):
    with (
        patch(
            "alp.connectors.oura._oura_api_get",
            side_effect=[_SLEEP_RESPONSE, _READINESS_RESPONSE, _ACTIVITY_RESPONSE],
        ),
    ):
        docs = list(connector.sync(since=datetime(2026, 4, 1)))
    from datetime import timedelta

    assert all(doc.timestamp.utcoffset() == timedelta(0) for doc in docs)
    # The day's local midnight.
    assert docs[0].timestamp == datetime(2026, 4, 1).astimezone()


def test_refused_token_asks_to_reconnect(connector):
    from alp.connectors.oauth import ReconnectRequiredError

    with (
        patch("alp.connectors.oura._oura_api_get", side_effect=_status_error(401)),
        pytest.raises(ReconnectRequiredError) as raised,
    ):
        list(connector.sync())
    assert str(raised.value).endswith("Disconnect Oura Ring and connect it again.")
    assert "fake-pat" not in str(raised.value)


@pytest.mark.parametrize("status", [403, 429])
def test_403_and_429_raise_with_their_status(connector, status):
    import httpx

    with (
        patch("alp.connectors.oura._oura_api_get", side_effect=_status_error(status)),
        pytest.raises(httpx.HTTPStatusError, match=str(status)),
    ):
        list(connector.sync())


# ---------------------------------------------------------------------------
# Agent tool
# ---------------------------------------------------------------------------


def _oura_tool(connector):
    (tool,) = connector.agent_tools()
    return tool


def test_agent_tool_is_read_only_and_fetches_nothing(connector):
    with patch("alp.connectors.oura._oura_api_get", side_effect=AssertionError):
        tool = _oura_tool(connector)
    assert tool.spec.name == "oura_daily_summaries"
    assert tool.spec.metadata["writes"] is False


def test_daily_summaries_for_a_range_without_time_series(connector):
    import json

    sleep_item = {
        "id": "s1",
        "day": "2026-04-02",
        "score": 81,
        "average_hrv": 48,
        "heart_rate": {"interval": 300, "items": [60] * 100},
        "sleep_phase_5_min": "4" * 300,
    }
    api_get, calls = _by_endpoint(
        {
            "sleep": [{"data": [sleep_item, {"day": "2026-04-04", "score": 1}]}],
            "daily_readiness": [{"data": [{"day": "2026-04-03", "score": 77}]}],
        }
    )
    with patch("alp.connectors.oura._oura_api_get", side_effect=api_get):
        result = _oura_tool(connector).execute(
            start_date="2026-04-01", end_date="2026-04-03"
        )

    assert result.success, result.content
    payload = json.loads(result.content)
    assert payload["sleep"] == [
        {"id": "s1", "day": "2026-04-02", "score": 81, "average_hrv": 48}
    ]
    assert payload["daily_readiness"] == [{"day": "2026-04-03", "score": 77}]
    assert payload["daily_activity"] == []
    assert {params["end_date"] for _, params in calls} == {"2026-04-04"}
    assert [endpoint for endpoint, _ in calls] == [
        "sleep",
        "daily_readiness",
        "daily_activity",
    ]


def test_daily_summaries_one_type(connector):
    import json

    api_get, calls = _by_endpoint({})
    with patch("alp.connectors.oura._oura_api_get", side_effect=api_get):
        result = _oura_tool(connector).execute(
            data_type="daily_activity", end_date="2026-04-10"
        )
    payload = json.loads(result.content)
    assert payload["start_date"] == "2026-04-04"
    assert [endpoint for endpoint, _ in calls] == ["daily_activity"]


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"data_type": "heartrate"}, "'data_type' must be one of"),
        ({"start_date": "April"}, "'start_date' must be a date"),
        ({"start_date": "2026-04-05", "end_date": "2026-04-01"}, "is after"),
        ({"start_date": "2025-01-01", "end_date": "2026-01-01"}, "at most 92 days"),
    ],
)
def test_daily_summaries_reject_bad_arguments(connector, params, message):
    with patch("alp.connectors.oura._oura_api_get") as api_get:
        result = _oura_tool(connector).execute(**params)
    assert result.success is False
    assert message in result.content
    api_get.assert_not_called()


def test_daily_summaries_refused_token_asks_to_reconnect(connector):
    with patch("alp.connectors.oura._oura_api_get", side_effect=_status_error(401)):
        result = _oura_tool(connector).execute()
    assert result.success is False
    assert "Disconnect Oura Ring and connect it again." in result.content
