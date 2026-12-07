"""Tests for OutlookConnector: Microsoft Graph OAuth and inbox delta sync."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

# Imported at collection, before the autouse registry clear, so the
# decorator's registration does not collide with register_value below.
from alp.connectors.outlook import OutlookConnector
from alp.core.registry import ConnectorRegistry

_DELTA_URL = "https://graph.microsoft.com/v1.0/me/mailFolders/inbox/messages/delta"
_NEXT_LINK = f"{_DELTA_URL}?$skiptoken=page-2"
_DELTA_LINK = f"{_DELTA_URL}?$deltatoken=round-1"
_DELTA_LINK_2 = f"{_DELTA_URL}?$deltatoken=round-2"


def _message(n: int, **overrides: Any) -> dict[str, Any]:
    """A delta entry with the fields the connector selects (Graph's shape)."""
    message: dict[str, Any] = {
        "id": f"AAMkAG-{n}",
        "internetMessageId": f"<msg-{n}@example.com>",
        "conversationId": f"conv-{n}",
        "subject": f"Subject {n}",
        "from": {"emailAddress": {"name": "Ana Example", "address": "Ana@Example.com"}},
        "toRecipients": [
            {"emailAddress": {"name": "Me", "address": "me@example.com"}},
        ],
        "ccRecipients": [
            {"emailAddress": {"name": "", "address": "team@example.com"}},
        ],
        "receivedDateTime": f"2026-12-0{n}T09:30:00Z",
        "body": {"contentType": "text", "content": f"Body of message {n}\n"},
        "webLink": f"https://outlook.office365.com/owa/?ItemID=AAMkAG-{n}",
    }
    message.update(overrides)
    return message


def _write_tokens(tmp_path: Path, **overrides: str) -> Path:
    path = tmp_path / "outlook.json"
    tokens = {
        "access_token": "access-1",
        "refresh_token": "refresh-1",
        "client_id": "app-client-id",
        "client_secret": "app-secret",
    }
    tokens.update(overrides)
    path.write_text(json.dumps(tokens), encoding="utf-8")
    return path


def _status_error(status: int, body: dict[str, Any] | None = None) -> Exception:
    request = httpx.Request("GET", _DELTA_URL)
    response = httpx.Response(status, request=request, json=body or {})
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


class _FakeGraph:
    """Stands in for ``_graph_get``: serves pages by URL and records calls."""

    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages = pages
        self.calls: list[tuple[str, str, dict[str, str] | None]] = []

    def __call__(
        self, token: str, url: str, params: dict[str, str] | None = None
    ) -> dict[str, Any]:
        self.calls.append((token, url, params))
        result = self.pages[url]
        if callable(result):
            result = result(token)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture()
def connector(tmp_path: Path) -> OutlookConnector:
    return OutlookConnector(credentials_path=str(_write_tokens(tmp_path)))


# ---------------------------------------------------------------------------
# Identity and provider
# ---------------------------------------------------------------------------


def test_outlook_registered() -> None:
    ConnectorRegistry.register_value("outlook", OutlookConnector)
    cls = ConnectorRegistry.get("outlook")
    assert cls.connector_id == "outlook"
    assert cls.display_name == "Outlook / Microsoft 365"
    assert cls.auth_type == "oauth"
    assert cls.indexed_sources == ("outlook",)


def test_outlook_knowledge_sources_and_tool_names() -> None:
    conn = OutlookConnector(credentials_path="/nonexistent/outlook.json")
    assert conn.knowledge_sources() == ("outlook",)
    assert [tool.name for tool in conn.mcp_tools()] == [
        "outlook_search_emails",
        "outlook_list_unread",
    ]


def test_microsoft_provider_covers_outlook() -> None:
    from alp.connectors.oauth import cli_redirect_uri, get_provider_for_connector

    provider = get_provider_for_connector("outlook")
    assert provider is not None
    assert provider.name == "microsoft"
    assert provider.auth_endpoint == (
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
    )
    assert provider.token_endpoint == (
        "https://login.microsoftonline.com/common/oauth2/v2.0/token"
    )
    assert provider.scopes == [
        "offline_access",
        "https://graph.microsoft.com/Mail.Read",
    ]
    assert provider.token_auth == "body"
    assert provider.credential_files == ("outlook.json",)
    # Microsoft's portal refuses http://127.0.0.1 redirect URIs.
    assert cli_redirect_uri(provider) == "http://localhost:8789/callback"


@pytest.mark.parametrize(
    "contents",
    [
        '{"client_id": "id", "client_secret": "secret"}',
        '{"email": "me@outlook.com", "password": "app-pass", "validated": true}',
        '{"access_token": "  "}',
        "not-json",
    ],
    ids=["registration-only", "old-imap-file", "blank-token", "malformed"],
)
def test_is_connected_needs_an_access_token(tmp_path: Path, contents: str) -> None:
    path = tmp_path / "outlook.json"
    path.write_text(contents, encoding="utf-8")
    assert OutlookConnector(credentials_path=str(path)).is_connected() is False


def test_is_connected_and_disconnect(connector: OutlookConnector) -> None:
    assert connector.is_connected() is True
    connector.disconnect()
    assert connector.is_connected() is False
    connector.disconnect()  # idempotent


def test_microsoft_sign_in_uses_pkce() -> None:
    from alp.connectors.oauth import OAUTH_PROVIDERS

    assert OAUTH_PROVIDERS["microsoft"].pkce is True


# ---------------------------------------------------------------------------
# Connect: the CLI consent flow; pasted codes are refused
# ---------------------------------------------------------------------------


def _assert_pkce(query: dict[str, list[str]], verifier: str) -> None:
    """The consent URL carries the S256 challenge of the verifier sent later."""
    from alp.connectors.oauth import pkce_challenge

    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"] == [pkce_challenge(verifier)]
    # RFC 7636 section 4.1: 43 to 128 unreserved characters.
    assert 43 <= len(verifier) <= 128
    assert set(verifier) <= set(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
    )


def _token_response(**overrides: Any) -> httpx.Response:
    body = {
        "token_type": "Bearer",
        "scope": "https://graph.microsoft.com/Mail.Read",
        "expires_in": 3599,
        "access_token": "access-1",
        "refresh_token": "refresh-1",
    }
    body.update(overrides)
    return httpx.Response(200, json=body, request=httpx.Request("POST", "https://x"))


def test_cli_connect_runs_the_consent_flow_and_saves_tokens(
    tmp_path: Path, monkeypatch
) -> None:
    from alp.connectors import oauth as oauth_mod

    monkeypatch.setattr(oauth_mod, "_CONNECTORS_DIR", tmp_path)
    opened: list[str] = []
    monkeypatch.setattr(oauth_mod, "open_browser", opened.append)
    waited: list[dict[str, Any]] = []

    def fake_wait(**kwargs: Any) -> str:
        waited.append(kwargs)
        return "auth-code"

    monkeypatch.setattr(oauth_mod, "_wait_for_callback_code", fake_wait)

    with patch("httpx.post", return_value=_token_response()) as post:
        oauth_mod.run_connector_oauth("outlook", "app-client-id", "app-secret")

    parts = urlsplit(opened[0])
    query = parse_qs(parts.query)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == (
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
    )
    assert query["client_id"] == ["app-client-id"]
    assert query["response_type"] == ["code"]
    assert query["scope"] == ["offline_access https://graph.microsoft.com/Mail.Read"]
    assert query["response_mode"] == ["query"]
    assert query["prompt"] == ["select_account"]
    assert query["redirect_uri"] == ["http://localhost:8789/callback"]
    assert "app-secret" not in opened[0]
    assert waited == [{"host": "localhost", "port": 8789, "path": "/callback"}]

    assert post.call_args.args[0] == (
        "https://login.microsoftonline.com/common/oauth2/v2.0/token"
    )
    data = post.call_args.kwargs["data"]
    verifier = data.pop("code_verifier")
    assert data == {
        "code": "auth-code",
        "redirect_uri": "http://localhost:8789/callback",
        "grant_type": "authorization_code",
        "client_id": "app-client-id",
        "client_secret": "app-secret",
    }
    _assert_pkce(query, verifier)
    # The verifier never leaves this process except in the token request.
    assert verifier not in opened[0]

    saved = json.loads((tmp_path / "outlook.json").read_text(encoding="utf-8"))
    assert saved["access_token"] == "access-1"
    assert saved["refresh_token"] == "refresh-1"
    assert saved["client_id"] == "app-client-id"
    assert saved["client_secret"] == "app-secret"
    assert OutlookConnector(
        credentials_path=str(tmp_path / "outlook.json")
    ).is_connected()


def test_each_cli_sign_in_gets_a_fresh_verifier(tmp_path: Path, monkeypatch) -> None:
    from alp.connectors import oauth as oauth_mod

    monkeypatch.setattr(oauth_mod, "_CONNECTORS_DIR", tmp_path)
    opened: list[str] = []
    monkeypatch.setattr(oauth_mod, "open_browser", opened.append)
    monkeypatch.setattr(oauth_mod, "_wait_for_callback_code", lambda **_: "code")

    with patch("httpx.post", return_value=_token_response()) as post:
        oauth_mod.run_connector_oauth("outlook", "app-client-id", "app-secret")
        oauth_mod.run_connector_oauth("outlook", "app-client-id", "app-secret")

    verifiers = [call.kwargs["data"]["code_verifier"] for call in post.call_args_list]
    challenges = [parse_qs(urlsplit(url).query)["code_challenge"][0] for url in opened]
    assert len(set(verifiers)) == 2
    assert len(set(challenges)) == 2


def test_a_pasted_code_or_consent_url_is_refused(tmp_path: Path, monkeypatch) -> None:
    """Only the flow that opened the consent page holds its PKCE verifier."""
    from alp.connectors import oauth as oauth_mod

    conn_dir = tmp_path / "connectors"
    monkeypatch.setattr(oauth_mod, "_CONNECTORS_DIR", conn_dir)
    monkeypatch.setattr(
        oauth_mod,
        "get_client_credentials",
        lambda provider: ("app-client-id", "app-secret"),
    )
    custom = tmp_path / "custom" / "outlook.json"
    conn = OutlookConnector(credentials_path=str(custom))

    with patch("httpx.post") as post:
        with pytest.raises(ValueError, match="PKCE") as refused:
            conn.handle_callback("auth-code")
        with pytest.raises(ValueError, match="PKCE"):
            oauth_mod.exchange_code_and_save("outlook", "auth-code")
        with pytest.raises(NotImplementedError, match="alp connect outlook"):
            conn.auth_url()

    assert "alp connect outlook" in str(refused.value)
    assert "Data Sources" in str(refused.value)
    post.assert_not_called()
    assert not custom.exists()
    assert not (conn_dir / "outlook.json").exists()


# ---------------------------------------------------------------------------
# Delta sync
# ---------------------------------------------------------------------------


def test_first_sync_walks_the_delta_round_and_reports_the_delta_link(
    connector: OutlookConnector,
) -> None:
    graph = _FakeGraph(
        {
            _DELTA_URL: {"value": [_message(1)], "@odata.nextLink": _NEXT_LINK},
            _NEXT_LINK: {"value": [_message(2)], "@odata.deltaLink": _DELTA_LINK},
        }
    )
    cursors: list[str | None] = []
    with patch("alp.connectors.outlook._graph_get", graph):
        docs = []
        for doc in connector.sync():
            # A page's link is reported only after its documents are yielded.
            cursors.append(connector.sync_status().cursor)
            docs.append(doc)

    assert cursors == [None, _NEXT_LINK]
    assert connector.sync_status().cursor == _DELTA_LINK
    assert connector.sync_status().items_synced == 2

    token, url, params = graph.calls[0]
    assert (token, url) == ("access-1", _DELTA_URL)
    assert params is not None
    assert params["$orderby"] == "receivedDateTime desc"
    assert "body" in params["$select"].split(",")
    assert "$filter" not in params
    # The next link already carries the query.
    assert graph.calls[1] == ("access-1", _NEXT_LINK, None)

    doc = docs[0]
    assert doc.doc_id == "outlook:<msg-1@example.com>"
    assert doc.source == "outlook"
    assert doc.source_id == "<msg-1@example.com>"
    assert doc.doc_type == "email"
    assert doc.title == "Subject 1"
    assert doc.content == "Body of message 1"
    assert doc.author == "Ana Example <Ana@Example.com>"
    assert doc.participants == [
        "ana@example.com",
        "me@example.com",
        "team@example.com",
    ]
    assert doc.participants_raw == [
        "Ana Example <Ana@Example.com>",
        "Me <me@example.com>",
        "team@example.com",
    ]
    assert doc.timestamp == datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
    assert doc.thread_id == "conv-1"
    assert doc.channel == "inbox"
    assert doc.url == "https://outlook.office365.com/owa/?ItemID=AAMkAG-1"
    assert doc.metadata == {"graph_id": "AAMkAG-1"}


def test_sync_from_a_delta_link_asks_only_for_changes(
    connector: OutlookConnector,
) -> None:
    graph = _FakeGraph(
        {_DELTA_LINK: {"value": [_message(3)], "@odata.deltaLink": _DELTA_LINK_2}}
    )
    with patch("alp.connectors.outlook._graph_get", graph):
        docs = list(
            connector.sync(since=datetime(2026, 12, 1, tzinfo=UTC), cursor=_DELTA_LINK)
        )

    assert [d.doc_id for d in docs] == ["outlook:<msg-3@example.com>"]
    # The cursor replaces ``since``: no new filtered round.
    assert graph.calls == [("access-1", _DELTA_LINK, None)]
    assert connector.sync_status().cursor == _DELTA_LINK_2


@pytest.mark.parametrize(
    "since",
    [
        datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
        datetime(2026, 12, 1, 8, 0, tzinfo=UTC).astimezone().replace(tzinfo=None),
    ],
    ids=["aware", "naive-local"],
)
def test_since_without_cursor_filters_the_first_round(
    connector: OutlookConnector, since: datetime
) -> None:
    graph = _FakeGraph({_DELTA_URL: {"value": [], "@odata.deltaLink": _DELTA_LINK}})
    with patch("alp.connectors.outlook._graph_get", graph):
        assert list(connector.sync(since=since)) == []

    params = graph.calls[0][2]
    assert params is not None
    assert params["$filter"] == "receivedDateTime ge 2026-12-01T08:00:00Z"
    assert connector.sync_status().cursor == _DELTA_LINK


def test_removed_and_bodyless_entries_are_skipped_and_html_is_stripped(
    connector: OutlookConnector,
) -> None:
    html = _message(
        4,
        body={
            "contentType": "html",
            "content": "<html><head><style>p{}</style></head>"
            "<body><p>Hello</p><p>World &amp; more</p></body></html>",
        },
    )
    no_message_id = _message(5, internetMessageId=None)
    page = {
        "value": [
            {"@removed": {"reason": "deleted"}, "id": "AAMkAG-gone"},
            {"id": "AAMkAG-partial", "isRead": True},
            html,
            no_message_id,
        ],
        "@odata.deltaLink": _DELTA_LINK,
    }
    with patch("alp.connectors.outlook._graph_get", _FakeGraph({_DELTA_URL: page})):
        docs = list(connector.sync())

    assert [d.doc_id for d in docs] == [
        "outlook:<msg-4@example.com>",
        "outlook:AAMkAG-5",
    ]
    assert docs[0].content == "Hello\nWorld & more"
    assert "<" not in docs[0].content


@pytest.mark.parametrize(
    "error",
    [
        _status_error(410),
        _status_error(400, {"error": {"code": "syncStateNotFound"}}),
    ],
    ids=["410-gone", "sync-state-not-found"],
)
def test_expired_delta_link_starts_a_new_round(
    connector: OutlookConnector, error: Exception
) -> None:
    graph = _FakeGraph(
        {
            _DELTA_LINK: error,
            _DELTA_URL: {"value": [_message(1)], "@odata.deltaLink": _DELTA_LINK_2},
        }
    )
    with patch("alp.connectors.outlook._graph_get", graph):
        docs = list(connector.sync(cursor=_DELTA_LINK))

    assert len(docs) == 1
    assert [call[1] for call in graph.calls] == [_DELTA_LINK, _DELTA_URL]
    assert connector.sync_status().cursor == _DELTA_LINK_2


def test_other_errors_on_a_delta_link_are_raised(connector: OutlookConnector) -> None:
    graph = _FakeGraph(
        {_DELTA_LINK: _status_error(400, {"error": {"code": "BadRequest"}})}
    )
    with (
        patch("alp.connectors.outlook._graph_get", graph),
        pytest.raises(httpx.HTTPStatusError),
    ):
        list(connector.sync(cursor=_DELTA_LINK))
    assert connector.sync_status().state == "error"


def test_a_cursor_outside_graph_never_receives_the_token(
    connector: OutlookConnector,
) -> None:
    graph = _FakeGraph({_DELTA_URL: {"value": [], "@odata.deltaLink": _DELTA_LINK}})
    with patch("alp.connectors.outlook._graph_get", graph):
        list(connector.sync(cursor="https://attacker.example/v1.0/steal"))

    assert [call[1] for call in graph.calls] == [_DELTA_URL]


@pytest.mark.parametrize(
    "link",
    [
        "https://attacker.example/v1.0/me/messages?$skiptoken=x",
        "http://graph.microsoft.com/v1.0/me/messages?$skiptoken=x",
        "https://user@graph.microsoft.com/v1.0/me/messages",
        "https://graph.microsoft.com:8443/v1.0/me/messages",
        "https://graph.microsoft.com/beta/me/messages",
    ],
)
def test_a_paging_link_outside_graph_stops_the_sync(
    connector: OutlookConnector, link: str
) -> None:
    graph = _FakeGraph({_DELTA_URL: {"value": [], "@odata.nextLink": link}})
    with (
        patch("alp.connectors.outlook._graph_get", graph),
        pytest.raises(RuntimeError, match="outside graph.microsoft.com"),
    ):
        list(connector.sync())
    assert len(graph.calls) == 1


def test_a_repeated_next_link_stops_the_sync(connector: OutlookConnector) -> None:
    graph = _FakeGraph(
        {
            _DELTA_URL: {"value": [], "@odata.nextLink": _NEXT_LINK},
            _NEXT_LINK: {"value": [], "@odata.nextLink": _NEXT_LINK},
        }
    )
    with (
        patch("alp.connectors.outlook._graph_get", graph),
        pytest.raises(RuntimeError, match="same page twice"),
    ):
        list(connector.sync())


# ---------------------------------------------------------------------------
# Token refresh
# ---------------------------------------------------------------------------


def test_401_refreshes_once_persists_the_new_tokens_and_retries(
    tmp_path: Path,
) -> None:
    path = _write_tokens(tmp_path, access_token="expired")
    conn = OutlookConnector(credentials_path=str(path))
    page = {"value": [_message(1)], "@odata.deltaLink": _DELTA_LINK}
    graph = _FakeGraph(
        {_DELTA_URL: lambda token: _status_error(401) if token == "expired" else page}
    )
    refreshes: list[tuple[str, str, str]] = []

    def fake_refresh(client_id: str, client_secret: str, refresh_token: str):
        refreshes.append((client_id, client_secret, refresh_token))
        return {
            "access_token": "access-2",
            "refresh_token": "refresh-2",
            "expires_in": 3599,
            "token_type": "Bearer",
        }

    with (
        patch("alp.connectors.outlook._graph_get", graph),
        patch("alp.connectors.outlook._graph_refresh_token", fake_refresh),
    ):
        docs = list(conn.sync())

    assert len(docs) == 1
    assert refreshes == [("app-client-id", "app-secret", "refresh-1")]
    assert [call[0] for call in graph.calls] == ["expired", "access-2"]
    saved = json.loads(path.read_text(encoding="utf-8"))
    # Microsoft rotates refresh tokens: the new one replaces the old.
    assert saved["access_token"] == "access-2"
    assert saved["refresh_token"] == "refresh-2"
    assert saved["client_secret"] == "app-secret"


def test_refused_refresh_asks_to_reconnect(tmp_path: Path) -> None:
    from alp.connectors.oauth import ReconnectRequiredError

    path = _write_tokens(tmp_path, access_token="expired")
    conn = OutlookConnector(credentials_path=str(path))
    graph = _FakeGraph({_DELTA_URL: _status_error(401)})
    request = httpx.Request(
        "POST", "https://login.microsoftonline.com/common/oauth2/v2.0/token"
    )
    refused = httpx.Response(400, request=request, json={"error": "invalid_grant"})

    with (
        patch("alp.connectors.outlook._graph_get", graph),
        patch("httpx.post", return_value=refused),
        pytest.raises(ReconnectRequiredError) as excinfo,
    ):
        list(conn.sync())

    message = str(excinfo.value)
    assert "Disconnect Outlook / Microsoft 365 and connect it again." in message
    assert "refresh-1" not in message
    # The refused credentials are kept for the user to replace.
    assert json.loads(path.read_text(encoding="utf-8"))["refresh_token"] == (
        "refresh-1"
    )


def test_401_without_refresh_token_asks_to_reconnect(tmp_path: Path) -> None:
    from alp.connectors.oauth import ReconnectRequiredError

    path = _write_tokens(tmp_path, refresh_token="")
    conn = OutlookConnector(credentials_path=str(path))
    with (
        patch(
            "alp.connectors.outlook._graph_get",
            _FakeGraph({_DELTA_URL: _status_error(401)}),
        ),
        pytest.raises(ReconnectRequiredError),
    ):
        list(conn.sync())


@pytest.mark.parametrize("status", [403, 429, 503])
def test_other_statuses_raise_without_refresh(
    connector: OutlookConnector, status: int
) -> None:
    with (
        patch(
            "alp.connectors.outlook._graph_get",
            _FakeGraph({_DELTA_URL: _status_error(status)}),
        ),
        patch("alp.connectors.outlook._graph_refresh_token") as refresh,
        pytest.raises(httpx.HTTPStatusError) as excinfo,
    ):
        list(connector.sync())
    assert excinfo.value.response.status_code == status
    refresh.assert_not_called()


def test_sync_without_credentials_raises_instead_of_empty(tmp_path: Path) -> None:
    from alp.connectors.oauth import ReconnectRequiredError

    conn = OutlookConnector(credentials_path=str(tmp_path / "missing.json"))
    with pytest.raises(ReconnectRequiredError):
        list(conn.sync())


def test_refresh_helper_posts_the_refresh_grant() -> None:
    from alp.connectors.outlook import _graph_refresh_token

    with patch(
        "httpx.post", return_value=_token_response(access_token="access-2")
    ) as post:
        tokens = _graph_refresh_token("app-client-id", "app-secret", "refresh-1")

    assert tokens["access_token"] == "access-2"
    assert post.call_args.args[0] == (
        "https://login.microsoftonline.com/common/oauth2/v2.0/token"
    )
    assert post.call_args.kwargs["data"] == {
        "client_id": "app-client-id",
        "client_secret": "app-secret",
        "refresh_token": "refresh-1",
        "grant_type": "refresh_token",
        "scope": "offline_access https://graph.microsoft.com/Mail.Read",
    }
    assert post.call_args.kwargs["timeout"] == 30.0


def test_graph_get_sends_the_token_and_preferences() -> None:
    from alp.connectors.outlook import _graph_get

    response = httpx.Response(
        200, json={"value": []}, request=httpx.Request("GET", _DELTA_URL)
    )
    with patch("httpx.get", return_value=response) as get:
        assert _graph_get("access-1", _DELTA_URL, {"$top": "1"}) == {"value": []}

    headers = get.call_args.kwargs["headers"]
    assert ("Authorization", "Bearer access-1") in headers
    assert ("Prefer", 'outlook.body-content-type="text"') in headers
    assert ("Prefer", "odata.maxpagesize=50") in headers
    assert get.call_args.kwargs["timeout"] == 30.0


# ---------------------------------------------------------------------------
# SyncEngine keeps the delta link between syncs
# ---------------------------------------------------------------------------


def test_sync_engine_stores_the_delta_link_and_resumes_from_it(
    connector: OutlookConnector, tmp_path: Path
) -> None:
    from alp.connectors.pipeline import IngestionPipeline
    from alp.connectors.store import KnowledgeStore
    from alp.connectors.sync_engine import SyncEngine

    store = KnowledgeStore(db_path=str(tmp_path / "knowledge.db"))
    engine = SyncEngine(IngestionPipeline(store), state_db=str(tmp_path / "s.db"))
    graph = _FakeGraph(
        {
            _DELTA_URL: {"value": [_message(1)], "@odata.nextLink": _NEXT_LINK},
            _NEXT_LINK: {"value": [_message(2)], "@odata.deltaLink": _DELTA_LINK},
            _DELTA_LINK: {"value": [_message(3)], "@odata.deltaLink": _DELTA_LINK_2},
        }
    )
    try:
        with patch("alp.connectors.outlook._graph_get", graph):
            assert engine.sync(connector) == 2
            checkpoint = engine.get_checkpoint("outlook")
            assert checkpoint is not None
            assert checkpoint["cursor"] == _DELTA_LINK

            assert engine.sync(connector) == 1
        assert [call[1] for call in graph.calls] == [
            _DELTA_URL,
            _NEXT_LINK,
            _DELTA_LINK,
        ]
        checkpoint = engine.get_checkpoint("outlook")
        assert checkpoint is not None
        assert checkpoint["cursor"] == _DELTA_LINK_2
        assert store.count() >= 3
    finally:
        engine.close()
        store.close()
