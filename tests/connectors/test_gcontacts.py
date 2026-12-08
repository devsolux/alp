"""Tests for GContactsConnector: Google Contacts through the People API v1.

Contacts stay on the REST endpoint ``people/me/connections`` because Google's
People MCP server can only search contacts. ``_gcontacts_api_list`` is
patched; no network access is needed.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

import alp.connectors.gcontacts as gcontacts_mod
from alp.connectors.gcontacts import GContactsConnector
from alp.connectors.google_mcp import clear_agent_tool_cache
from alp.connectors.oauth import GOOGLE_ALL_SCOPES, ReconnectRequiredError, save_tokens
from alp.core.registry import ConnectorRegistry
from tests.connectors.google_mcp_fake import FakeGoogleMcp, mcp_tool

_ALICE = {
    "resourceName": "people/c1",
    "names": [{"displayName": "Alice Smith"}],
    "emailAddresses": [{"value": "alice@co.com"}],
    "phoneNumbers": [{"value": "+1-555-0100"}],
    "organizations": [{"name": "Acme Corp", "title": "VP Engineering"}],
}
_BOB = {
    "resourceName": "people/c2",
    "names": [{"displayName": "Bob Jones"}],
    "emailAddresses": [{"value": "bob@co.com"}],
}


def _status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request(
        "GET", "https://people.googleapis.com/v1/people/me/connections"
    )
    return httpx.HTTPStatusError(
        f"HTTP {status}",
        request=request,
        response=httpx.Response(status, request=request),
    )


@pytest.fixture(autouse=True)
def _no_shared_google_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "alp.connectors.oauth._SHARED_GOOGLE_CREDENTIALS_PATH",
        str(tmp_path / "google_shared.json"),
    )


@pytest.fixture()
def creds(tmp_path: Path) -> str:
    path = tmp_path / "gcontacts.json"
    path.write_text(
        json.dumps(
            {
                "access_token": "ya29.old",
                "refresh_token": "1//refresh",
                "client_id": "cid.apps.googleusercontent.com",
                "client_secret": "secret",
            }
        ),
        encoding="utf-8",
    )
    return str(path)


def test_registry_and_identity() -> None:
    ConnectorRegistry.register_value("gcontacts", GContactsConnector)
    assert ConnectorRegistry.get("gcontacts") is GContactsConnector
    connector = GContactsConnector()
    assert connector.connector_id == "gcontacts"
    assert connector.display_name == "Google Contacts"
    assert connector.auth_type == "oauth"


def test_agent_tools_are_the_people_servers_tools(
    creds: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sync stays on REST; agents get the People MCP server's tools."""
    clear_agent_tool_cache()
    fake = FakeGoogleMcp(
        {"search_contacts": {"people": [{"displayName": "Alice Smith"}]}},
        tools=[
            mcp_tool("get_user_profile", read_only=True),
            mcp_tool("search_contacts", read_only=True),
            mcp_tool("search_directory_people", read_only=True),
        ],
    )
    opened: list[str] = []

    def factory(path: str) -> FakeGoogleMcp:
        opened.append(path)
        return fake

    monkeypatch.setattr(gcontacts_mod, "_people_mcp", factory)

    tools = {
        t.spec.name: t for t in GContactsConnector(credentials_path=creds).agent_tools()
    }

    assert {name: t.writes for name, t in tools.items()} == {
        "gpeople_get_user_profile": False,
        "gpeople_search_contacts": False,
        "gpeople_search_directory_people": False,
    }
    result = tools["gpeople_search_contacts"].execute(query="alice")
    assert json.loads(result.content) == {"people": [{"displayName": "Alice Smith"}]}
    assert opened == [creds, creds]
    clear_agent_tool_cache()


def test_people_session_uses_the_people_mcp_server(creds: str) -> None:
    session = gcontacts_mod._people_mcp(creds)
    assert session.server.url == "https://people.googleapis.com/mcp/v1"


def test_connection_state_and_disconnect(tmp_path: Path) -> None:
    path = tmp_path / "gcontacts.json"
    connector = GContactsConnector(credentials_path=str(path))
    assert connector.is_connected() is False
    assert connector.auth_url() == "https://console.cloud.google.com/apis/credentials"
    path.write_text(json.dumps({"access_token": "ya29.token"}))
    assert connector.is_connected() is True
    connector.disconnect()
    assert not path.exists()
    assert connector.is_connected() is False


def test_auth_url_requests_all_shared_google_scopes(tmp_path: Path) -> None:
    path = str(tmp_path / "gcontacts.json")
    save_tokens(path, {"client_id": "cid.apps.googleusercontent.com"})

    query = parse_qs(
        urlsplit(GContactsConnector(credentials_path=path).auth_url()).query
    )

    assert query["scope"][0].split(" ") == GOOGLE_ALL_SCOPES


def test_sync_yields_contacts(creds: str, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str | None]] = []

    def fake_list(token: str, *, page_token: str | None = None) -> dict:
        calls.append((token, page_token))
        return {"connections": [_ALICE, _BOB, {"names": []}]}

    monkeypatch.setattr(gcontacts_mod, "_gcontacts_api_list", fake_list)

    docs = list(GContactsConnector(credentials_path=creds).sync())

    assert [d.doc_id for d in docs] == ["gcontacts:people/c1", "gcontacts:people/c2"]
    alice, bob = docs
    assert alice.source == "gcontacts"
    assert alice.source_id == "people/c1"
    assert alice.doc_type == "contact"
    assert alice.title == "Alice Smith"
    assert alice.author == "alice@co.com"
    assert alice.timestamp.tzinfo is not None
    assert alice.content.splitlines() == [
        "Name: Alice Smith",
        "Email: alice@co.com",
        "Phone: +1-555-0100",
        "Organization: Acme Corp",
        "Title: VP Engineering",
    ]
    assert bob.title == "Bob Jones"
    assert calls == [("ya29.old", None)]


def test_sync_pages_and_reports_the_cursor_after_each_page(
    creds: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = {
        "p1": {"connections": [_ALICE], "nextPageToken": "p2"},
        "p2": {"connections": [_BOB]},
    }
    seen: list[str | None] = []

    def fake_list(token: str, *, page_token: str | None = None) -> dict:
        seen.append(page_token)
        return pages[page_token or "p1"]

    monkeypatch.setattr(gcontacts_mod, "_gcontacts_api_list", fake_list)
    connector = GContactsConnector(credentials_path=creds)
    cursors = []

    for _doc in connector.sync(cursor="p1"):
        cursors.append(connector.sync_status().cursor)

    assert seen == ["p1", "p2"]
    assert cursors == [None, "p2"]
    assert connector.sync_status().cursor is None


def test_a_401_renews_the_token_once(
    creds: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tokens: list[str] = []

    def fake_list(token: str, *, page_token: str | None = None) -> dict:
        tokens.append(token)
        if token == "ya29.old":
            raise _status_error(401)
        return {"connections": [_ALICE]}

    refreshes: list[tuple[str, str, str]] = []

    def fake_refresh(client_id: str, client_secret: str, refresh_token: str) -> dict:
        refreshes.append((client_id, client_secret, refresh_token))
        return {"access_token": "ya29.new", "expires_in": 3599}

    monkeypatch.setattr(gcontacts_mod, "_gcontacts_api_list", fake_list)
    monkeypatch.setattr(gcontacts_mod, "refresh_google_token", fake_refresh)

    docs = list(GContactsConnector(credentials_path=creds).sync())

    assert [d.source_id for d in docs] == ["people/c1"]
    assert tokens == ["ya29.old", "ya29.new"]
    assert refreshes == [("cid.apps.googleusercontent.com", "secret", "1//refresh")]
    assert json.loads(Path(creds).read_text())["access_token"] == "ya29.new"


@pytest.mark.parametrize("status", [403, 429])
def test_other_http_errors_propagate(
    creds: str, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    def fake_list(token: str, *, page_token: str | None = None) -> dict:
        raise _status_error(status)

    monkeypatch.setattr(gcontacts_mod, "_gcontacts_api_list", fake_list)

    with pytest.raises(httpx.HTTPStatusError) as excinfo:
        list(GContactsConnector(credentials_path=creds).sync())
    assert excinfo.value.response.status_code == status


def test_sync_without_a_token_asks_to_reconnect(tmp_path: Path) -> None:
    connector = GContactsConnector(credentials_path=str(tmp_path / "gcontacts.json"))

    with pytest.raises(ReconnectRequiredError, match="No Google Contacts access token"):
        list(connector.sync())
