"""Tests for StravaConnector — Strava REST API v3."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

# Imported at collection, before the autouse registry clear, so the
# decorator's registration does not collide with register_value below.
from alp.connectors.strava import StravaConnector
from alp.core.registry import ConnectorRegistry


def test_strava_registered():
    ConnectorRegistry.register_value("strava", StravaConnector)
    assert ConnectorRegistry.contains("strava")
    cls = ConnectorRegistry.get("strava")
    assert cls.connector_id == "strava"
    assert cls.display_name == "Strava"
    assert cls.auth_type == "oauth"


_ACTIVITIES_RESPONSE = [
    {
        "id": 12345,
        "name": "Morning Run",
        "type": "Run",
        "sport_type": "Run",
        "start_date": "2026-04-01T05:30:00Z",
        "start_date_local": "2026-04-01T07:30:00Z",
        "distance": 5200.0,
        "moving_time": 1560,
        "elapsed_time": 1620,
        "total_elevation_gain": 45.0,
        "average_heartrate": 155.0,
    },
    {
        "id": 12346,
        "name": "Evening Ride",
        "type": "Ride",
        "sport_type": "Ride",
        "start_date": "2026-04-01T16:00:00Z",
        "start_date_local": "2026-04-01T18:00:00Z",
        "distance": 15000.0,
        "moving_time": 2700,
        "elapsed_time": 2900,
        "total_elevation_gain": 120.0,
    },
]


@pytest.fixture()
def connector(tmp_path):
    from alp.connectors.strava import StravaConnector

    token_path = tmp_path / "strava.json"
    token_path.write_text(
        '{"access_token": "fake-token", "refresh_token": "fake-refresh"}',
        encoding="utf-8",
    )
    return StravaConnector(token_path=str(token_path))


def test_sync_yields_activities(connector):
    with patch(
        "alp.connectors.strava._strava_api_get",
        return_value=_ACTIVITIES_RESPONSE,
    ):
        docs = list(connector.sync(since=datetime(2026, 4, 1)))

    assert len(docs) == 2
    assert docs[0].source == "strava"
    assert docs[0].doc_type == "run"
    assert docs[0].title == "Morning Run"
    assert docs[1].doc_type == "ride"
    assert docs[0].metadata["distance_m"] == 5200.0


@pytest.mark.parametrize(
    "contents",
    [
        '{"client_id": "id", "client_secret": "secret"}',
        '{"access_token": "   "}',
        "not-json",
    ],
)
def test_client_registration_file_is_not_connected(
    tmp_path: Path,
    contents: str,
) -> None:
    from alp.connectors.strava import StravaConnector

    token_path = tmp_path / "strava.json"
    token_path.write_text(contents, encoding="utf-8")

    assert StravaConnector(token_path=str(token_path)).is_connected() is False


# ---------------------------------------------------------------------------
# since handling, token refresh and error statuses
# ---------------------------------------------------------------------------


def _status_error(status: int) -> Exception:
    import httpx

    request = httpx.Request("GET", "https://www.strava.com/api/v3/athlete/activities")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


def _full_tokens(tmp_path: Path) -> Path:
    import json

    token_path = tmp_path / "strava.json"
    token_path.write_text(
        json.dumps(
            {
                "access_token": "expired-access",
                "refresh_token": "refresh-1",
                "client_id": "12345",
                "client_secret": "client-secret",
            }
        ),
        encoding="utf-8",
    )
    return token_path


@pytest.mark.parametrize(
    "since",
    [
        datetime(2026, 4, 1, 12, 0, tzinfo=UTC),
        datetime(2026, 4, 1, 12, 0, tzinfo=UTC).astimezone().replace(tzinfo=None),
    ],
    ids=["aware", "naive-local"],
)
def test_sync_after_param_from_naive_and_aware_since(connector, since) -> None:
    with patch("alp.connectors.strava._strava_api_get", return_value=[]) as api_get:
        assert list(connector.sync(since=since)) == []

    params = api_get.call_args.kwargs["params"]
    expected = int(datetime(2026, 4, 1, 12, 0, tzinfo=UTC).timestamp())
    assert params == {"after": str(expected), "per_page": "200", "page": "1"}


def test_sync_timestamps_use_the_utc_start_date(connector) -> None:
    """Regression: ``start_date_local`` carries a ``Z`` but is the athlete's
    wall-clock time, so every activity was shifted by their UTC offset."""
    with patch(
        "alp.connectors.strava._strava_api_get",
        return_value=_ACTIVITIES_RESPONSE,
    ):
        docs = list(connector.sync(since=datetime(2026, 4, 1, tzinfo=UTC)))

    assert docs[0].timestamp == datetime(2026, 4, 1, 5, 30, tzinfo=UTC)
    assert docs[1].timestamp == datetime(2026, 4, 1, 16, 0, tzinfo=UTC)


def test_sync_reads_every_page(connector) -> None:
    """Regression: only the first 50 activities after ``since`` were read."""
    from alp.connectors.strava import _PAGE_SIZE

    def activity(n: int) -> dict:
        return {"id": n, "name": f"Run {n}", "type": "Run", "start_date": "x"}

    pages = {
        "1": [activity(n) for n in range(_PAGE_SIZE)],
        "2": [activity(n) for n in range(_PAGE_SIZE, _PAGE_SIZE + 3)],
    }

    def api_get(_token, _endpoint, params):
        return pages.get(params["page"], [])

    with patch("alp.connectors.strava._strava_api_get", side_effect=api_get) as api:
        docs = list(connector.sync(since=datetime(2026, 4, 1, tzinfo=UTC)))

    assert len(docs) == _PAGE_SIZE + 3
    assert len({doc.doc_id for doc in docs}) == _PAGE_SIZE + 3
    # The short second page ends the sync without asking for a third.
    assert [c.kwargs["params"]["page"] for c in api.call_args_list] == ["1", "2"]
    # A missing or malformed start date falls back to an aware timestamp.
    assert docs[0].timestamp.tzinfo is not None


def test_401_refreshes_once_persists_tokens_and_retries(tmp_path: Path) -> None:
    import json
    import stat

    from alp.connectors.strava import StravaConnector

    token_path = _full_tokens(tmp_path)
    seen_tokens: list[str] = []

    def api_get(token, endpoint, params=None):
        seen_tokens.append(token)
        if token == "expired-access":
            raise _status_error(401)
        return _ACTIVITIES_RESPONSE

    refresh_response = {
        "token_type": "Bearer",
        "access_token": "fresh-access",
        "expires_at": 1_900_000_000,
        "expires_in": 21600,
        "refresh_token": "refresh-2",
    }
    with (
        patch("alp.connectors.strava._strava_api_get", side_effect=api_get),
        patch(
            "alp.connectors.strava._strava_refresh_token",
            return_value=refresh_response,
        ) as refresh,
    ):
        docs = list(StravaConnector(token_path=str(token_path)).sync())

    assert len(docs) == 2
    assert seen_tokens == ["expired-access", "fresh-access"]
    refresh.assert_called_once_with("12345", "client-secret", "refresh-1")
    stored = json.loads(token_path.read_text(encoding="utf-8"))
    assert stored["access_token"] == "fresh-access"
    # Strava invalidates the old refresh token, so the new one must be kept.
    assert stored["refresh_token"] == "refresh-2"
    assert stored["expires_at"] == 1_900_000_000
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600


def test_401_without_refresh_token_asks_to_reconnect(connector) -> None:
    """The fixture stores no client credentials, so refresh is impossible."""
    from alp.connectors.oauth import ReconnectRequiredError

    with (
        patch("alp.connectors.strava._strava_api_get", side_effect=_status_error(401)),
        patch(
            "alp.connectors.strava._strava_refresh_token",
            side_effect=AssertionError("cannot refresh without client credentials"),
        ),
        pytest.raises(ReconnectRequiredError) as info,
    ):
        list(connector.sync())

    assert str(info.value).endswith("Disconnect Strava and connect it again.")
    assert "fake-token" not in str(info.value)


def test_rejected_refresh_token_asks_to_reconnect(tmp_path: Path) -> None:
    from alp.connectors.oauth import ReconnectRequiredError
    from alp.connectors.strava import StravaConnector

    token_path = _full_tokens(tmp_path)
    before = token_path.read_text(encoding="utf-8")
    with (
        patch("alp.connectors.strava._strava_api_get", side_effect=_status_error(401)),
        patch(
            "alp.connectors.strava._strava_refresh_token",
            side_effect=_status_error(400),
        ),
        pytest.raises(ReconnectRequiredError, match="refused the stored refresh"),
    ):
        list(StravaConnector(token_path=str(token_path)).sync())

    assert token_path.read_text(encoding="utf-8") == before


@pytest.mark.parametrize("status", [403, 429])
def test_403_and_429_raise_without_refresh(tmp_path: Path, status: int) -> None:
    import httpx

    from alp.connectors.strava import StravaConnector

    token_path = _full_tokens(tmp_path)
    with (
        patch(
            "alp.connectors.strava._strava_api_get", side_effect=_status_error(status)
        ),
        patch(
            "alp.connectors.strava._strava_refresh_token",
            side_effect=AssertionError("only a 401 refreshes"),
        ),
        pytest.raises(httpx.HTTPStatusError) as info,
    ):
        list(StravaConnector(token_path=str(token_path)).sync())

    # The status stays in the message for the router's error translation.
    assert str(status) in str(info.value)


def test_sync_without_credentials_raises_instead_of_empty(tmp_path: Path) -> None:
    from alp.connectors.oauth import ReconnectRequiredError
    from alp.connectors.strava import StravaConnector

    conn = StravaConnector(token_path=str(tmp_path / "missing.json"))
    with pytest.raises(ReconnectRequiredError, match="No Strava access token"):
        list(conn.sync())


def test_refresh_helper_posts_refresh_grant() -> None:
    from unittest.mock import MagicMock

    from alp.connectors.strava import _strava_refresh_token

    response = MagicMock()
    response.json.return_value = {"access_token": "a", "refresh_token": "r"}
    with patch("alp.connectors.strava.httpx.post", return_value=response) as post:
        assert _strava_refresh_token("cid", "secret", "refresh") == {
            "access_token": "a",
            "refresh_token": "r",
        }

    assert post.call_args.args == ("https://www.strava.com/oauth/token",)
    assert post.call_args.kwargs["data"] == {
        "client_id": "cid",
        "client_secret": "secret",
        "refresh_token": "refresh",
        "grant_type": "refresh_token",
    }
    assert post.call_args.kwargs["timeout"] == 30.0
    response.raise_for_status.assert_called_once()


def test_handle_callback_exchanges_code_into_token_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import alp.connectors.oauth as oauth_mod
    from alp.connectors.strava import StravaConnector

    conn_dir = tmp_path / "connectors"
    monkeypatch.setattr(oauth_mod, "_CONNECTORS_DIR", conn_dir)
    oauth_mod.save_client_credentials(oauth_mod.OAUTH_PROVIDERS["strava"], "c", "s")
    custom = tmp_path / "elsewhere" / "strava.json"

    with patch(
        "alp.connectors.oauth._exchange_token",
        return_value={"access_token": "access", "refresh_token": "refresh"},
    ) as exchange:
        StravaConnector(token_path=str(custom)).handle_callback("code-123")

    exchange.assert_called_once()
    assert exchange.call_args.args[1:] == (
        "code-123",
        "c",
        "s",
        "http://127.0.0.1:8789/callback",
    )
    assert StravaConnector(token_path=str(custom)).is_connected()
    assert StravaConnector(token_path=str(conn_dir / "strava.json")).is_connected()


def test_sync_documents_link_to_the_activity(connector) -> None:
    with patch(
        "alp.connectors.strava._strava_api_get", return_value=_ACTIVITIES_RESPONSE
    ):
        docs = list(connector.sync(since=datetime(2026, 4, 1, tzinfo=UTC)))
    assert docs[0].url == "https://www.strava.com/activities/12345"


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------


def _strava_tools(connector) -> dict:
    return {tool.spec.name: tool for tool in connector.agent_tools()}


def _strava_json(result) -> dict:
    import json

    assert result.success, result.content
    return json.loads(result.content)


def test_agent_tools_are_read_only_and_fetch_nothing(connector) -> None:
    with patch("alp.connectors.strava._strava_api_get", side_effect=AssertionError):
        tools = _strava_tools(connector)
    assert {name: tool.spec.metadata["writes"] for name, tool in tools.items()} == {
        "strava_recent_activities": False,
        "strava_get_activity": False,
    }


def test_recent_activities_newest_first_without_nested_data(connector) -> None:
    activities = [
        {**_ACTIVITIES_RESPONSE[0], "map": {"summary_polyline": "abc"}},
        _ACTIVITIES_RESPONSE[1],
    ]
    with patch(
        "alp.connectors.strava._strava_api_get", return_value=activities
    ) as api_get:
        result = _strava_json(
            _strava_tools(connector)["strava_recent_activities"].execute(
                days=3, limit=1
            )
        )

    (call,) = api_get.call_args_list
    assert call.args[1] == "athlete/activities"
    params = call.kwargs["params"]
    assert (params["per_page"], params["page"]) == ("200", "1")
    after = int(params["after"])
    expected = (datetime.now(UTC) - timedelta(days=3)).timestamp()
    assert abs(after - expected) < 60
    assert result["total"] == 2
    (latest,) = result["activities"]
    assert latest["name"] == "Evening Ride"
    assert latest["url"] == "https://www.strava.com/activities/12346"
    assert "map" not in str(latest)


def test_recent_activities_refreshes_an_expired_token(tmp_path: Path) -> None:
    from alp.connectors.strava import StravaConnector

    token_path = _full_tokens(tmp_path)

    def api_get(token, endpoint, params=None):
        if token == "expired-access":
            raise _status_error(401)
        return _ACTIVITIES_RESPONSE

    with (
        patch("alp.connectors.strava._strava_api_get", side_effect=api_get),
        patch(
            "alp.connectors.strava._strava_refresh_token",
            return_value={"access_token": "fresh", "refresh_token": "r2"},
        ),
    ):
        tools = _strava_tools(StravaConnector(token_path=str(token_path)))
        result = _strava_json(tools["strava_recent_activities"].execute())
    assert result["total"] == 2


def test_get_activity_keeps_laps_and_splits(connector) -> None:
    detail = {
        **_ACTIVITIES_RESPONSE[0],
        "description": "Easy run",
        "calories": 420.0,
        "embed_token": "should-not-leak",
        "segment_efforts": [{"id": 1, "segment": {"id": 2}}],
        "laps": [{"lap_index": 1, "distance": 1000.0, "athlete": {"id": 9}}],
        "splits_metric": [{"split": 1, "moving_time": 300}],
    }
    with patch("alp.connectors.strava._strava_api_get", return_value=detail) as api_get:
        result = _strava_json(
            _strava_tools(connector)["strava_get_activity"].execute(id="12345")
        )

    assert api_get.call_args.args[1] == "activities/12345"
    assert result["description"] == "Easy run"
    assert result["laps"] == [{"lap_index": 1, "distance": 1000.0}]
    assert result["splits_metric"] == [{"split": 1, "moving_time": 300}]
    assert "segment_efforts" not in result
    assert "should-not-leak" not in str(result)


@pytest.mark.parametrize("value", [None, 0, -5, True, "run", 2**63])
def test_get_activity_validates_the_id(connector, value) -> None:
    with patch("alp.connectors.strava._strava_api_get") as api_get:
        result = _strava_tools(connector)["strava_get_activity"].execute(id=value)
    assert result.success is False
    assert "'id' must be a positive integer" in result.content
    api_get.assert_not_called()


@pytest.mark.parametrize(
    ("status", "message"),
    [(404, "Strava has no activity 7"), (429, "429"), (403, "403")],
)
def test_get_activity_reports_http_errors(connector, status, message) -> None:
    with patch(
        "alp.connectors.strava._strava_api_get", side_effect=_status_error(status)
    ):
        result = _strava_tools(connector)["strava_get_activity"].execute(id=7)
    assert result.success is False
    assert message in result.content
    assert "fake-token" not in result.content
