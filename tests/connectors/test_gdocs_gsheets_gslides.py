"""Tests for the tools-only Google connectors: Google Docs, Sheets and Slides.

They give agents one Workspace MCP server's tools and sync nothing (Google
Drive indexes the files' text). The MCP session is replaced with
FakeGoogleMcp; no network access is needed.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from alp.connectors.google_mcp import GoogleToolsConnector, clear_agent_tool_cache
from alp.connectors.oauth import GOOGLE_ALL_SCOPES, OAUTH_PROVIDERS
from alp.core.registry import ConnectorRegistry
from tests.connectors.google_mcp_fake import FakeGoogleMcp, mcp_tool

# connector id, module, class, display name, factory, MCP endpoint, tools
_CONNECTORS = [
    (
        "gdocs",
        "alp.connectors.gdocs",
        "GDocsConnector",
        "Google Docs",
        "_docs_mcp",
        "https://docsmcp.googleapis.com/mcp/v1self",
        {"read_doc": True, "update_doc": False},
    ),
    (
        "gsheets",
        "alp.connectors.gsheets",
        "GSheetsConnector",
        "Google Sheets",
        "_sheets_mcp",
        "https://sheetsmcp.googleapis.com/mcp/v1self",
        {
            "get_spreadsheet": True,
            "get_values": True,
            "update_values": False,
            "append_values": False,
        },
    ),
    (
        "gslides",
        "alp.connectors.gslides",
        "GSlidesConnector",
        "Google Slides",
        "_slides_mcp",
        "https://slidesmcp.googleapis.com/mcp/v1self",
        {"read_presentation": True, "update_presentation": False},
    ),
]
_IDS = [row[0] for row in _CONNECTORS]


@pytest.fixture(params=_CONNECTORS, ids=_IDS)
def case(request: pytest.FixtureRequest):
    connector_id, module, class_name, name, factory, url, tools = request.param
    mod = importlib.import_module(module)
    return {
        "id": connector_id,
        "module": mod,
        "cls": getattr(mod, class_name),
        "name": name,
        "factory": factory,
        "url": url,
        "tools": tools,
    }


@pytest.fixture()
def creds(tmp_path: Path, case) -> str:
    path = tmp_path / f"{case['id']}.json"
    path.write_text(json.dumps({"access_token": "ya29.token"}), encoding="utf-8")
    return str(path)


@pytest.fixture(autouse=True)
def _fresh_tool_cache():
    clear_agent_tool_cache()
    yield
    clear_agent_tool_cache()


def _install(monkeypatch: pytest.MonkeyPatch, case, fake: FakeGoogleMcp) -> list[str]:
    opened: list[str] = []

    def factory(path: str) -> FakeGoogleMcp:
        opened.append(path)
        return fake

    monkeypatch.setattr(case["module"], case["factory"], factory)
    return opened


def test_identity_and_registry(case) -> None:
    cls = case["cls"]
    ConnectorRegistry.register_value(case["id"], cls)
    assert ConnectorRegistry.get(case["id"]) is cls
    connector = cls()
    assert isinstance(connector, GoogleToolsConnector)
    assert connector.connector_id == case["id"]
    assert connector.display_name == case["name"]
    assert connector.auth_type == "oauth"
    assert connector.syncs is False


def test_the_google_sign_in_covers_it(case) -> None:
    provider = OAUTH_PROVIDERS["google"]
    assert case["id"] in provider.connector_ids
    assert f"{case['id']}.json" in provider.credential_files


def test_session_uses_the_self_endpoint(case, creds: str) -> None:
    session = getattr(case["module"], case["factory"])(creds)
    assert session.server.url == case["url"]


def test_connection_state_and_disconnect(case, tmp_path: Path) -> None:
    path = tmp_path / f"{case['id']}.json"
    connector = case["cls"](credentials_path=str(path))
    assert connector.is_connected() is False
    path.write_text(json.dumps({"client_id": "cid", "client_secret": "s"}))
    assert connector.is_connected() is False
    path.write_text(json.dumps({"access_token": "ya29.token"}))
    assert connector.is_connected() is True
    connector.disconnect()
    assert not path.exists()
    assert connector.is_connected() is False
    connector.disconnect()  # idempotent


def test_auth_url_asks_for_every_google_scope(case, tmp_path: Path) -> None:
    from urllib.parse import parse_qs, urlsplit

    path = tmp_path / f"{case['id']}.json"
    connector = case["cls"](credentials_path=str(path))
    assert connector.auth_url() == "https://console.cloud.google.com/apis/credentials"
    path.write_text(json.dumps({"client_id": "cid.apps.googleusercontent.com"}))
    query = parse_qs(urlsplit(connector.auth_url()).query)
    assert query["scope"] == [" ".join(GOOGLE_ALL_SCOPES)]


def test_handle_callback_rejects_a_client_pair(case, tmp_path: Path) -> None:
    path = tmp_path / f"{case['id']}.json"
    connector = case["cls"](credentials_path=str(path))
    with (
        patch("httpx.post", side_effect=AssertionError("no network call")),
        pytest.raises(ValueError, match="authorization code"),
    ):
        connector.handle_callback("cid.apps.googleusercontent.com:secret")
    assert not path.exists()


def test_sync_yields_nothing_and_calls_nothing(
    case, creds: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = _install(monkeypatch, case, FakeGoogleMcp())
    connector = case["cls"](credentials_path=creds)
    assert list(connector.sync()) == []
    assert list(connector.sync(since=None, cursor="anything")) == []
    assert opened == []
    status = connector.sync_status()
    assert status.items_synced == 0
    assert status.cursor is None


def test_agent_tools_are_the_servers_tools(
    case, creds: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools_listed = [
        mcp_tool(name, read_only=read_only) for name, read_only in case["tools"].items()
    ]
    first = next(iter(case["tools"]))
    fake = FakeGoogleMcp({first: {"ok": True}}, tools=tools_listed)
    opened = _install(monkeypatch, case, fake)

    tools = {t.spec.name: t for t in case["cls"](credentials_path=creds).agent_tools()}

    assert {name: t.writes for name, t in tools.items()} == {
        f"{case['id']}_{name}": not read_only
        for name, read_only in case["tools"].items()
    }
    assert all(t.connector_id == case["id"] for t in tools.values())
    assert all(
        t.spec.description.startswith(f"[{case['name']}] ") for t in tools.values()
    )
    result = tools[f"{case['id']}_{first}"].execute(documentId="abc")
    assert result.success is True
    assert json.loads(result.content) == {"ok": True}
    assert fake.calls == [(first, {"documentId": "abc"}, True)]
    assert opened == [creds, creds]


def test_agent_tools_need_a_stored_token(
    case, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeGoogleMcp(tools=[mcp_tool("read_doc", read_only=True)])
    _install(monkeypatch, case, fake)
    connector = case["cls"](credentials_path=str(tmp_path / f"{case['id']}.json"))
    assert connector.agent_tools() == []
    assert fake.list_calls == 0


def test_a_listing_failure_gives_no_tools(
    case, creds: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, case, FakeGoogleMcp(tools=RuntimeError("boom")))
    assert case["cls"](credentials_path=creds).agent_tools() == []
