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


def test_outlook_knowledge_sources_and_agent_tools() -> None:
    """Mail.ReadWrite: read tools, and write tools that never send."""
    conn = OutlookConnector(credentials_path="/nonexistent/outlook.json")
    assert conn.knowledge_sources() == ("outlook",)
    with (
        patch("alp.connectors.outlook._graph_get") as graph_get,
        patch("alp.connectors.outlook._graph_request") as graph_request,
    ):
        tools = conn.agent_tools()
    assert [(t.spec.name, t.writes) for t in tools] == [
        ("outlook_search_messages", False),
        ("outlook_list_messages", False),
        ("outlook_read_message", False),
        ("outlook_list_folders", False),
        ("outlook_create_draft", True),
        ("outlook_mark_read", True),
        ("outlook_move_message", True),
        ("outlook_flag_message", True),
    ]
    # Listing the tools makes no network call.
    graph_get.assert_not_called()
    graph_request.assert_not_called()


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
        "https://graph.microsoft.com/Mail.ReadWrite",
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
        "scope": "https://graph.microsoft.com/Mail.ReadWrite",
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
    assert query["scope"] == [
        "offline_access https://graph.microsoft.com/Mail.ReadWrite"
    ]
    assert query["response_mode"] == ["query"]
    assert query["prompt"] == ["select_account"]
    assert query["redirect_uri"] == ["http://localhost:8789/callback"]
    assert "app-secret" not in opened[0]
    # The callback server waits for the state this consent URL carries.
    (state,) = query["state"]
    assert len(state) >= 32
    assert waited == [
        {"state": state, "host": "localhost", "port": 8789, "path": "/callback"}
    ]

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
    assert "Connectors page" in str(refused.value)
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
        "scope": "offline_access https://graph.microsoft.com/Mail.ReadWrite",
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


# ---------------------------------------------------------------------------
# Agent tools
# ---------------------------------------------------------------------------

_MESSAGES_URL = "https://graph.microsoft.com/v1.0/me/messages"


def _tool(conn: OutlookConnector, name: str):
    return next(t for t in conn.agent_tools() if t.spec.name == name)


def _summary(n: int, **overrides: Any) -> dict[str, Any]:
    message = {
        key: value
        for key, value in _message(n).items()
        if key in ("id", "subject", "from", "toRecipients", "receivedDateTime")
    }
    message.update(
        isRead=False,
        bodyPreview=f"Preview {n}",
        conversationId=f"conv-{n}",
        webLink=f"https://outlook.office365.com/owa/?ItemID=AAMkAG-{n}",
    )
    message.update(overrides)
    return message


def test_search_tool_quotes_the_query(connector: OutlookConnector) -> None:
    graph = _FakeGraph({_MESSAGES_URL: {"value": [_summary(1)]}})
    with patch("alp.connectors.outlook._graph_get", graph):
        result = _tool(connector, "outlook_search_messages").execute(
            query='invoice "Q4" from:ana', limit=5
        )

    assert result.success, result.content
    _token, _url, params = graph.calls[0]
    assert params == {
        "$search": '"invoice Q4 from:ana"',
        "$top": "5",
        "$select": (
            "id,subject,from,toRecipients,receivedDateTime,isRead,bodyPreview,"
            "conversationId,webLink"
        ),
    }
    (message,) = json.loads(result.content)["messages"]
    assert message == {
        "id": "AAMkAG-1",
        "subject": "Subject 1",
        "from": "Ana Example <Ana@Example.com>",
        "to": ["Me <me@example.com>"],
        "received": "2026-12-01T09:30:00Z",
        "is_read": False,
        "preview": "Preview 1",
        "conversation_id": "conv-1",
        "url": "https://outlook.office365.com/owa/?ItemID=AAMkAG-1",
    }


def test_search_tool_needs_words(connector: OutlookConnector) -> None:
    with patch("alp.connectors.outlook._graph_get") as graph:
        result = _tool(connector, "outlook_search_messages").execute(query='""')
    assert not result.success
    graph.assert_not_called()


def test_list_tool_unread_only(connector: OutlookConnector) -> None:
    url = "https://graph.microsoft.com/v1.0/me/mailFolders/inbox/messages"
    graph = _FakeGraph({url: {"value": [_summary(1), _summary(2)]}})
    with patch("alp.connectors.outlook._graph_get", graph):
        result = _tool(connector, "outlook_list_messages").execute(unread_only=True)

    assert result.success, result.content
    _token, _url, params = graph.calls[0]
    assert params is not None
    assert params["$orderby"] == "receivedDateTime desc"
    # Graph requires the $orderby property in $filter, before the others.
    assert params["$filter"] == (
        "receivedDateTime ge 1900-01-01T00:00:00Z and isRead eq false"
    )
    assert params["$top"] == "10"
    data = json.loads(result.content)
    assert data["folder"] == "inbox"
    assert [m["id"] for m in data["messages"]] == ["AAMkAG-1", "AAMkAG-2"]


def test_list_tool_rejects_other_folders(connector: OutlookConnector) -> None:
    with patch("alp.connectors.outlook._graph_get") as graph:
        result = _tool(connector, "outlook_list_messages").execute(folder="../me")
    assert not result.success
    assert "inbox" in result.content
    graph.assert_not_called()


def test_read_tool_returns_the_text_body(connector: OutlookConnector) -> None:
    message = _message(
        1,
        isRead=True,
        body={"contentType": "html", "content": "<p>Hi <b>there</b></p>"},
    )
    graph = _FakeGraph({f"{_MESSAGES_URL}/AAMkAG%2F1%3D": message})
    with patch("alp.connectors.outlook._graph_get", graph):
        result = _tool(connector, "outlook_read_message").execute(
            message_id="AAMkAG/1="
        )

    assert result.success, result.content
    assert result.content.startswith(
        "Subject: Subject 1\nFrom: Ana Example <Ana@Example.com>\n"
        "To: Me <me@example.com>\nCc: team@example.com\n"
        "Received: 2026-12-01T09:30:00Z\n"
    )
    assert result.content.endswith("\n\nHi there")


@pytest.mark.parametrize("message_id", ["", "a b", "x" * 600, "../../users"])
def test_read_tool_rejects_bad_ids(connector: OutlookConnector, message_id) -> None:
    with patch("alp.connectors.outlook._graph_get") as graph:
        result = _tool(connector, "outlook_read_message").execute(message_id=message_id)
    assert not result.success
    graph.assert_not_called()


def test_tool_reports_graph_errors(connector: OutlookConnector) -> None:
    error = _status_error(
        403,
        {"error": {"code": "ErrorAccessDenied", "message": "Access is denied."}},
    )
    graph = _FakeGraph({_MESSAGES_URL: error})
    with patch("alp.connectors.outlook._graph_get", graph):
        result = _tool(connector, "outlook_search_messages").execute(query="x")

    assert not result.success
    assert "HTTP 403 (ErrorAccessDenied): Access is denied." in result.content


def test_tool_refreshes_an_expired_token(tmp_path: Path) -> None:
    path = _write_tokens(tmp_path, access_token="expired")
    conn = OutlookConnector(credentials_path=str(path))
    graph = _FakeGraph(
        {
            _MESSAGES_URL: lambda token: (
                _status_error(401) if token == "expired" else {"value": []}
            )
        }
    )

    def fake_refresh(_cid: str, _secret: str, _refresh: str) -> dict[str, Any]:
        return {"access_token": "access-2", "refresh_token": "refresh-2"}

    with (
        patch("alp.connectors.outlook._graph_get", graph),
        patch("alp.connectors.outlook._graph_refresh_token", fake_refresh),
    ):
        result = _tool(conn, "outlook_search_messages").execute(query="x")

    assert result.success, result.content
    assert [call[0] for call in graph.calls] == ["expired", "access-2"]


def test_tool_without_credentials_asks_to_reconnect(tmp_path: Path) -> None:
    conn = OutlookConnector(credentials_path=str(tmp_path / "missing.json"))
    result = _tool(conn, "outlook_list_messages").execute()
    assert not result.success
    assert "connect it again" in result.content


def test_list_folders_tool(connector: OutlookConnector) -> None:
    url = "https://graph.microsoft.com/v1.0/me/mailFolders"
    folder = {
        "id": "AAMkAGFolder-Projects",
        "displayName": "Projects",
        "childFolderCount": 1,
        "unreadItemCount": 3,
        "totalItemCount": 40,
    }
    graph = _FakeGraph(
        {url: {"value": [folder]}, f"{url}/AAMkAGFolder-Projects/childFolders": {}}
    )
    with patch("alp.connectors.outlook._graph_get", graph):
        result = _tool(connector, "outlook_list_folders").execute()
        child = _tool(connector, "outlook_list_folders").execute(
            parent_id="AAMkAGFolder-Projects"
        )

    assert result.success, result.content
    assert json.loads(result.content) == {
        "folders": [
            {
                "id": "AAMkAGFolder-Projects",
                "name": "Projects",
                "unread": 3,
                "total": 40,
                "subfolders": 1,
            }
        ]
    }
    assert child.success, child.content
    assert json.loads(child.content) == {"folders": []}
    assert graph.calls[0][2] == {
        "$top": "100",
        "$select": "id,displayName,childFolderCount,unreadItemCount,totalItemCount",
    }


# ---------------------------------------------------------------------------
# Write tools: drafts, read state, move, flag (never send)
# ---------------------------------------------------------------------------


class _FakeWrite:
    """Stands in for ``_graph_request``: records calls, answers by URL."""

    def __init__(self, answers: dict[str, Any] | None = None) -> None:
        self.answers = answers or {}
        self.calls: list[tuple[str, str, str, Any]] = []

    def __call__(
        self, token: str, method: str, url: str, body: Any = None
    ) -> dict[str, Any]:
        self.calls.append((token, method, url, body))
        result = self.answers.get(url, {})
        if callable(result):
            result = result(token)
        if isinstance(result, Exception):
            raise result
        return result


_DRAFT = {
    "id": "AAMkAGDraft-1",
    "subject": "Lunch",
    "webLink": "https://outlook.office365.com/owa/?ItemID=AAMkAGDraft-1",
}


def _no_send(fake: _FakeWrite) -> None:
    for _token, _method, url, _body in fake.calls:
        assert not url.endswith(("/send", "/forward", "/reply", "/replyAll"))


def test_create_draft_saves_a_new_draft(connector: OutlookConnector) -> None:
    fake = _FakeWrite({_MESSAGES_URL: _DRAFT})
    with patch("alp.connectors.outlook._graph_request", fake):
        result = _tool(connector, "outlook_create_draft").execute(
            subject="Lunch",
            body="Friday at noon?",
            to=["Ana Example <ana@example.com>", "bo@example.org"],
            cc="team@example.com; Cy <cy@example.net>",
        )

    assert result.success, result.content
    assert fake.calls == [
        (
            "access-1",
            "POST",
            _MESSAGES_URL,
            {
                "subject": "Lunch",
                "body": {"contentType": "Text", "content": "Friday at noon?"},
                "toRecipients": [
                    {
                        "emailAddress": {
                            "address": "ana@example.com",
                            "name": "Ana Example",
                        }
                    },
                    {"emailAddress": {"address": "bo@example.org"}},
                ],
                "ccRecipients": [
                    {"emailAddress": {"address": "team@example.com"}},
                    {"emailAddress": {"address": "cy@example.net", "name": "Cy"}},
                ],
            },
        )
    ]
    data = json.loads(result.content)
    assert data["draft_id"] == "AAMkAGDraft-1"
    assert data["url"] == _DRAFT["webLink"]
    assert "not sent" in data["status"]
    assert result.metadata["writes"] is True
    _no_send(fake)


@pytest.mark.parametrize(
    ("reply_all", "action"), [(False, "createReply"), (True, "createReplyAll")]
)
def test_create_draft_replies_with_a_comment(
    connector: OutlookConnector, reply_all: bool, action: str
) -> None:
    url = f"{_MESSAGES_URL}/AAMkAG%2F1%3D/{action}"
    fake = _FakeWrite({url: _DRAFT})
    with patch("alp.connectors.outlook._graph_request", fake):
        result = _tool(connector, "outlook_create_draft").execute(
            message_id="AAMkAG/1=", body="Works for me.", reply_all=reply_all
        )

    assert result.success, result.content
    assert fake.calls == [("access-1", "POST", url, {"comment": "Works for me."})]
    assert "not sent" in json.loads(result.content)["status"]
    _no_send(fake)


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"body": "   "},
        {"body": 5},
        {"body": "x" * 100_001},
        {"to": ["not-an-address"]},
        {"to": "a@b"},
        {"to": [5]},
        {"to": [f"user{n}@example.com" for n in range(51)]},
        {"reply_all": True, "body": "hi"},
        {"message_id": "AAMkAG-1", "subject": "Re: x"},
        {"message_id": "AAMkAG-1", "to": ["ana@example.com"]},
        {"message_id": "../../users", "body": "hi"},
    ],
)
def test_create_draft_rejects_bad_arguments(
    connector: OutlookConnector, params: dict[str, Any]
) -> None:
    with patch("alp.connectors.outlook._graph_request") as request:
        result = _tool(connector, "outlook_create_draft").execute(**params)
    assert not result.success
    request.assert_not_called()


@pytest.mark.parametrize("is_read", [True, False])
def test_mark_read_patches_is_read(connector: OutlookConnector, is_read: bool) -> None:
    fake = _FakeWrite()
    with patch("alp.connectors.outlook._graph_request", fake):
        result = _tool(connector, "outlook_mark_read").execute(
            message_id="AAMkAG-1", is_read=is_read
        )

    assert result.success, result.content
    assert fake.calls == [
        ("access-1", "PATCH", f"{_MESSAGES_URL}/AAMkAG-1", {"isRead": is_read})
    ]
    assert json.loads(result.content) == {"message_id": "AAMkAG-1", "is_read": is_read}


@pytest.mark.parametrize("is_read", [None, "true", 1])
def test_mark_read_needs_a_boolean(connector: OutlookConnector, is_read) -> None:
    with patch("alp.connectors.outlook._graph_request") as request:
        result = _tool(connector, "outlook_mark_read").execute(
            message_id="AAMkAG-1", is_read=is_read
        )
    assert not result.success
    request.assert_not_called()


@pytest.mark.parametrize(
    ("destination", "sent"),
    [
        ("archive", "archive"),
        ("DeletedItems", "deleteditems"),
        ("inbox", "inbox"),
        ("junkemail", "junkemail"),
        ("AAMkAGFolder-Projects", "AAMkAGFolder-Projects"),
    ],
)
def test_move_message_returns_the_new_id(
    connector: OutlookConnector, destination: str, sent: str
) -> None:
    url = f"{_MESSAGES_URL}/AAMkAG-1/move"
    fake = _FakeWrite({url: {"id": "AAMkAG-1-moved"}})
    with patch("alp.connectors.outlook._graph_request", fake):
        result = _tool(connector, "outlook_move_message").execute(
            message_id="AAMkAG-1", destination=destination
        )

    assert result.success, result.content
    assert fake.calls == [("access-1", "POST", url, {"destinationId": sent})]
    assert json.loads(result.content)["message_id"] == "AAMkAG-1-moved"


@pytest.mark.parametrize(
    "destination",
    ["", "drafts", "sentitems", "archiv", "../../me", "a b c d e f g h i"],
)
def test_move_message_rejects_other_destinations(
    connector: OutlookConnector, destination: str
) -> None:
    with patch("alp.connectors.outlook._graph_request") as request:
        result = _tool(connector, "outlook_move_message").execute(
            message_id="AAMkAG-1", destination=destination
        )
    assert not result.success
    request.assert_not_called()


@pytest.mark.parametrize("status", ["flagged", "notFlagged"])
def test_flag_message_patches_the_flag(
    connector: OutlookConnector, status: str
) -> None:
    fake = _FakeWrite()
    with patch("alp.connectors.outlook._graph_request", fake):
        result = _tool(connector, "outlook_flag_message").execute(
            message_id="AAMkAG-1", status=status
        )

    assert result.success, result.content
    assert fake.calls == [
        (
            "access-1",
            "PATCH",
            f"{_MESSAGES_URL}/AAMkAG-1",
            {"flag": {"flagStatus": status}},
        )
    ]


@pytest.mark.parametrize("status", ["complete", "FLAGGED", ""])
def test_flag_message_rejects_other_statuses(
    connector: OutlookConnector, status: str
) -> None:
    with patch("alp.connectors.outlook._graph_request") as request:
        result = _tool(connector, "outlook_flag_message").execute(
            message_id="AAMkAG-1", status=status
        )
    assert not result.success
    request.assert_not_called()


def test_write_without_the_new_permission_asks_to_reconnect(
    connector: OutlookConnector,
) -> None:
    """A token granted Mail.Read only gets 403 ErrorAccessDenied on a change."""
    error = _status_error(
        403,
        {"error": {"code": "ErrorAccessDenied", "message": "Access is denied."}},
    )
    fake = _FakeWrite({f"{_MESSAGES_URL}/AAMkAG-1": error})
    with patch("alp.connectors.outlook._graph_request", fake):
        result = _tool(connector, "outlook_mark_read").execute(
            message_id="AAMkAG-1", is_read=True
        )

    assert not result.success
    assert "Mail.ReadWrite" in result.content
    assert "disconnect Outlook and connect it again" in result.content


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (
            403,
            {"error": {"code": "ErrorItemNotFound", "message": "Gone."}},
            "HTTP 403 (ErrorItemNotFound): Gone.",
        ),
        (
            404,
            {"error": {"code": "ErrorItemNotFound", "message": "Not found."}},
            "HTTP 404 (ErrorItemNotFound): Not found.",
        ),
        (429, {}, "Try again in a minute."),
    ],
)
def test_write_reports_other_graph_errors(
    connector: OutlookConnector, status: int, body: dict[str, Any], expected: str
) -> None:
    fake = _FakeWrite({f"{_MESSAGES_URL}/AAMkAG-1": _status_error(status, body)})
    with patch("alp.connectors.outlook._graph_request", fake):
        result = _tool(connector, "outlook_flag_message").execute(
            message_id="AAMkAG-1", status="flagged"
        )

    assert not result.success
    assert expected in result.content
    assert "connect it again" not in result.content


def test_write_refreshes_an_expired_token(tmp_path: Path) -> None:
    path = _write_tokens(tmp_path, access_token="expired")
    conn = OutlookConnector(credentials_path=str(path))
    fake = _FakeWrite(
        {
            f"{_MESSAGES_URL}/AAMkAG-1": lambda token: (
                _status_error(401) if token == "expired" else {}
            )
        }
    )

    def fake_refresh(_cid: str, _secret: str, _refresh: str) -> dict[str, Any]:
        return {"access_token": "access-2", "refresh_token": "refresh-2"}

    with (
        patch("alp.connectors.outlook._graph_request", fake),
        patch("alp.connectors.outlook._graph_refresh_token", fake_refresh),
    ):
        result = _tool(conn, "outlook_mark_read").execute(
            message_id="AAMkAG-1", is_read=False
        )

    assert result.success, result.content
    assert [call[0] for call in fake.calls] == ["expired", "access-2"]


def test_graph_request_sends_json_and_handles_no_content() -> None:
    from alp.connectors.outlook import _graph_request

    url = f"{_MESSAGES_URL}/AAMkAG-1"
    no_content = httpx.Response(204, request=httpx.Request("PATCH", url))
    with patch("httpx.request", return_value=no_content) as request:
        assert _graph_request("access-1", "PATCH", url, {"isRead": True}) == {}

    assert request.call_args.args == ("PATCH", url)
    assert request.call_args.kwargs["json"] == {"isRead": True}
    assert request.call_args.kwargs["headers"] == {"Authorization": "Bearer access-1"}
    assert request.call_args.kwargs["timeout"] == 30.0

    created = httpx.Response(
        201, json=_DRAFT, request=httpx.Request("POST", _MESSAGES_URL)
    )
    with patch("httpx.request", return_value=created):
        assert _graph_request("access-1", "POST", _MESSAGES_URL, {}) == _DRAFT


def test_no_tool_sends_or_forwards_mail() -> None:
    import inspect

    from alp.connectors import outlook

    source = inspect.getsource(outlook)
    for action in ('/send"', "/send'", "/forward", "createForward", "sendMail"):
        assert action not in source
