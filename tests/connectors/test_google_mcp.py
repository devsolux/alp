"""Tests for GoogleMcpSession: the Google connectors' MCP client.

A stateless fake of a Google Workspace MCP endpoint answers through
``httpx.MockTransport``; nothing leaves the machine.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

import alp.connectors.google_mcp as google_mcp
from alp.connectors.google_mcp import (
    GOOGLE_MCP_SERVERS,
    GoogleMcpSession,
    GoogleMcpToolError,
    tool_payload,
)
from alp.connectors.oauth import ReconnectRequiredError, SetupRequiredError

ToolHandler = Callable[[str, dict[str, Any], str | None], tuple[int, dict[str, Any]]]


def _ok(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return 200, {
        "content": [{"type": "text", "text": json.dumps(payload)}],
        "structuredContent": payload,
        "isError": False,
    }


def _refused(status: int, text: str) -> tuple[int, dict[str, Any]]:
    return status, {"content": [{"type": "text", "text": text}], "isError": True}


class FakeGoogleMcpServer:
    """Answers ``initialize``, notifications and ``tools/call`` like Google's
    stateless servers (no ``Mcp-Session-Id``)."""

    def __init__(self, handler: ToolHandler) -> None:
        self._handler = handler
        self.requests: list[tuple[str, str | None, httpx.URL]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        method = body.get("method", "")
        auth = request.headers.get("authorization")
        self.requests.append((method, auth, request.url))
        if "id" not in body:
            return httpx.Response(202)
        if method == "initialize":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "protocolVersion": body["params"]["protocolVersion"],
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "StatelessServer", "version": "ESF"},
                    },
                },
            )
        assert method == "tools/call"
        params = body["params"]
        status, result = self._handler(params["name"], params["arguments"], auth)
        return httpx.Response(
            status, json={"jsonrpc": "2.0", "id": body["id"], "result": result}
        )

    def calls(self) -> list[str | None]:
        """The Authorization header of every tools/call."""
        return [auth for method, auth, _ in self.requests if method == "tools/call"]

    def handshakes(self) -> int:
        return sum(1 for method, _, _ in self.requests if method == "initialize")


def _credentials(tmp_path: Path, **tokens: Any) -> str:
    path = tmp_path / "google.json"
    path.write_text(json.dumps(tokens), encoding="utf-8")
    return str(path)


def _session(
    server: FakeGoogleMcpServer,
    credentials_path: str,
    *,
    product: str = "gmail",
    sleeps: list[float] | None = None,
) -> GoogleMcpSession:
    return GoogleMcpSession(
        product,
        credentials_path=credentials_path,
        display_name="Gmail",
        http_transport=httpx.MockTransport(server),
        sleep=(sleeps.append if sleeps is not None else lambda _delay: None),
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


def test_servers_use_the_self_mode_endpoints() -> None:
    """ALP's client offers no form elicitation, so every connector uses
    Google's /mcp/v1self endpoint (Google's guidance for such clients)."""
    assert {key: server.url for key, server in GOOGLE_MCP_SERVERS.items()} == {
        "gmail": "https://gmailmcp.googleapis.com/mcp/v1self",
        "drive": "https://drivemcp.googleapis.com/mcp/v1self",
        "calendar": "https://calendarmcp.googleapis.com/mcp/v1self",
        "tasks": "https://tasksmcp.googleapis.com/mcp/v1self",
    }
    for server in GOOGLE_MCP_SERVERS.values():
        assert server.url.startswith(f"https://{server.mcp_api}/")


def test_unknown_server_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Unknown Google MCP server"):
        GoogleMcpSession("keep", credentials_path=str(tmp_path), display_name="Keep")


# ---------------------------------------------------------------------------
# Calls
# ---------------------------------------------------------------------------


def test_call_returns_structured_content_and_reuses_the_connection(
    tmp_path: Path,
) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def handler(tool, arguments, auth):
        seen.append((tool, arguments))
        return _ok({"threads": [{"id": "t1"}], "nextPageToken": "p2"})

    server = FakeGoogleMcpServer(handler)
    creds = _credentials(tmp_path, access_token="ya29.current")
    with _session(server, creds) as session:
        first = session.call("search_threads", {"pageSize": 50})
        second = session.call("search_threads", {"pageToken": "p2"})

    assert first == {"threads": [{"id": "t1"}], "nextPageToken": "p2"}
    assert second == first
    assert seen == [
        ("search_threads", {"pageSize": 50}),
        ("search_threads", {"pageToken": "p2"}),
    ]
    assert server.handshakes() == 1
    assert server.calls() == ["Bearer ya29.current", "Bearer ya29.current"]
    assert {str(url) for _, _, url in server.requests} == {
        "https://gmailmcp.googleapis.com/mcp/v1self"
    }


def test_missing_token_asks_to_reconnect_without_a_request(tmp_path: Path) -> None:
    server = FakeGoogleMcpServer(lambda *_: pytest.fail("no request expected"))
    creds = _credentials(tmp_path, client_id="cid", client_secret="secret")
    with pytest.raises(ReconnectRequiredError, match="No Gmail access token"):
        _session(server, creds).call("search_threads")
    assert server.requests == []


def test_401_renews_the_token_once_and_repeats_the_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refreshes: list[tuple[str, str, str]] = []

    def fake_refresh(client_id: str, client_secret: str, refresh_token: str):
        refreshes.append((client_id, client_secret, refresh_token))
        return {"access_token": "ya29.fresh", "expires_in": 3599}

    monkeypatch.setattr(google_mcp, "refresh_google_token", fake_refresh)

    def handler(tool, arguments, auth):
        if auth == "Bearer ya29.stale":
            return _refused(401, "Request had invalid authentication credentials.")
        return _ok({"messageId": "m1"})

    server = FakeGoogleMcpServer(handler)
    creds = _credentials(
        tmp_path,
        access_token="ya29.stale",
        refresh_token="1//refresh",
        client_id="cid",
        client_secret="secret",
    )
    with _session(server, creds) as session:
        result = session.call("trash_message", {"messageId": "m1"}, read_only=False)

    assert result == {"messageId": "m1"}
    assert refreshes == [("cid", "secret", "1//refresh")]
    assert server.calls() == ["Bearer ya29.stale", "Bearer ya29.fresh"]
    stored = json.loads(Path(creds).read_text(encoding="utf-8"))
    assert stored["access_token"] == "ya29.fresh"
    assert stored["refresh_token"] == "1//refresh"


def test_401_after_renewing_points_at_the_ai_agent_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Google refuses tokens from an OAuth client without "Use this client for
    an AI-powered agent" with a generic invalid-token 401."""
    monkeypatch.setattr(
        google_mcp,
        "refresh_google_token",
        lambda *_: {"access_token": "ya29.fresh", "expires_in": 3599},
    )
    server = FakeGoogleMcpServer(lambda *_: _refused(401, "invalid token"))
    creds = _credentials(
        tmp_path,
        access_token="ya29.stale",
        refresh_token="1//refresh",
        client_id="cid",
        client_secret="secret",
    )
    with pytest.raises(ReconnectRequiredError) as exc_info:
        _session(server, creds).call("search_threads")

    message = str(exc_info.value)
    assert "gmailmcp.googleapis.com" in message
    assert "Use this client for an AI-powered agent" in message
    assert message.endswith("Disconnect Gmail and connect it again.")
    assert "ya29" not in message
    assert len(server.calls()) == 2


def test_401_without_refresh_token_asks_to_reconnect(tmp_path: Path) -> None:
    server = FakeGoogleMcpServer(lambda *_: _refused(401, "invalid token"))
    creds = _credentials(tmp_path, access_token="ya29.stale")
    with pytest.raises(ReconnectRequiredError, match="no refresh token"):
        _session(server, creds).call("search_threads")


def test_refused_refresh_asks_to_reconnect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*_: str):
        request = httpx.Request("POST", "https://oauth2.googleapis.com/token")
        response = httpx.Response(400, request=request, json={"error": "invalid_grant"})
        raise httpx.HTTPStatusError("400", request=request, response=response)

    monkeypatch.setattr(google_mcp, "refresh_google_token", refused)
    server = FakeGoogleMcpServer(lambda *_: _refused(401, "invalid token"))
    creds = _credentials(
        tmp_path,
        access_token="ya29.stale",
        refresh_token="1//revoked",
        client_id="cid",
        client_secret="secret",
    )
    with pytest.raises(ReconnectRequiredError, match="refused the stored refresh"):
        _session(server, creds).call("search_threads")


@pytest.mark.parametrize(
    ("product", "expected", "absent"),
    [
        ("gmail", ["gmailmcp.googleapis.com", "gmail.googleapis.com"], None),
        ("drive", ["drivemcp.googleapis.com", "drive.googleapis.com"], None),
        (
            "calendar",
            ["calendarmcp.googleapis.com", "calendar-json.googleapis.com"],
            None,
        ),
        ("tasks", ["tasksmcp.googleapis.com"], "tasks.googleapis.com"),
    ],
)
def test_403_says_which_apis_to_enable(
    tmp_path: Path, product: str, expected: list[str], absent: str | None
) -> None:
    server = FakeGoogleMcpServer(lambda *_: _refused(403, "permission denied"))
    creds = _credentials(tmp_path, access_token="ya29.current")
    with pytest.raises(SetupRequiredError) as exc_info:
        _session(server, creds, product=product).call("any_tool")

    message = str(exc_info.value)
    assert "HTTP 403" in message
    for api in expected:
        assert api in message
    if absent:
        assert absent not in message


def test_429_on_a_read_waits_and_retries(tmp_path: Path) -> None:
    answers = iter([(429, {}), (429, {}), _ok({"files": []})])
    server = FakeGoogleMcpServer(lambda *_: next(answers))
    sleeps: list[float] = []
    creds = _credentials(tmp_path, access_token="ya29.current")

    result = _session(server, creds, sleeps=sleeps).call("search_files")

    assert result == {"files": []}
    assert len(sleeps) == 2
    assert 2.0 <= sleeps[0] < 3.0
    assert 4.0 <= sleeps[1] < 5.0


def test_429_on_a_write_is_not_repeated(tmp_path: Path) -> None:
    server = FakeGoogleMcpServer(lambda *_: (429, {}))
    sleeps: list[float] = []
    creds = _credentials(tmp_path, access_token="ya29.current")

    with pytest.raises(RuntimeError, match="HTTP 429"):
        _session(server, creds, sleeps=sleeps).call(
            "trash_message", {"messageId": "m1"}, read_only=False
        )

    assert sleeps == []
    assert len(server.calls()) == 1


def test_429_gives_up_after_five_retries(tmp_path: Path) -> None:
    server = FakeGoogleMcpServer(lambda *_: (429, {}))
    sleeps: list[float] = []
    creds = _credentials(tmp_path, access_token="ya29.current")

    with pytest.raises(RuntimeError, match="rate limiting ALP"):
        _session(server, creds, sleeps=sleeps).call("search_files")

    assert len(sleeps) == 5
    assert max(sleeps) <= 60.0
    assert len(server.calls()) == 6


def test_tool_error_raises_with_a_short_printable_excerpt(tmp_path: Path) -> None:
    long_detail = "Thread not found.\x1b[31m " + "x" * 1000
    server = FakeGoogleMcpServer(lambda *_: _refused(200, long_detail))
    creds = _credentials(tmp_path, access_token="ya29.current")

    with pytest.raises(GoogleMcpToolError) as exc_info:
        _session(server, creds).call("get_thread", {"threadId": "t1"})

    error = exc_info.value
    assert error.tool == "get_thread"
    assert error.product == "Gmail"
    assert error.detail.startswith("Thread not found.")
    assert "\x1b" not in str(error)
    assert len(error.detail) <= 300


def test_json_rpc_error_becomes_a_tool_error(tmp_path: Path) -> None:
    class RpcErrorServer(FakeGoogleMcpServer):
        def __call__(self, request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            if body.get("method") == "tools/call":
                return httpx.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "error": {"code": -32602, "message": "Invalid params"},
                    },
                )
            return super().__call__(request)

    server = RpcErrorServer(lambda *_: pytest.fail("not reached"))
    creds = _credentials(tmp_path, access_token="ya29.current")
    with pytest.raises(GoogleMcpToolError, match="Invalid params"):
        _session(server, creds).call("list_events", {"pageSize": 9999})


# ---------------------------------------------------------------------------
# tool_payload
# ---------------------------------------------------------------------------


def test_payload_falls_back_to_json_text() -> None:
    result = {"content": [{"type": "text", "text": '{"tasks": []}'}]}
    assert tool_payload("Google Tasks", "list_tasks", result) == {"tasks": []}


def test_payload_of_a_tool_without_output_is_empty() -> None:
    assert tool_payload("Gmail", "trash_message", {"structuredContent": {}}) == {}
    assert tool_payload("Gmail", "trash_message", {"content": []}) == {}


@pytest.mark.parametrize("text", ["not json", "[1, 2]"])
def test_payload_must_be_a_json_object(text: str) -> None:
    with pytest.raises(GoogleMcpToolError, match="JSON"):
        tool_payload(
            "Gmail", "get_thread", {"content": [{"type": "text", "text": text}]}
        )


# ---------------------------------------------------------------------------
# refresh_google_token
# ---------------------------------------------------------------------------


def test_refresh_google_token_posts_the_refresh_grant(respx_mock) -> None:
    from urllib.parse import parse_qs

    from alp.connectors.google_auth import refresh_google_token

    route = respx_mock.post("https://oauth2.googleapis.com/token").respond(
        200, json={"access_token": "ya29.fresh", "expires_in": 3599}
    )

    assert refresh_google_token("cid", "secret", "1//refresh") == {
        "access_token": "ya29.fresh",
        "expires_in": 3599,
    }
    form = parse_qs(route.calls[0].request.content.decode())
    assert form == {
        "client_id": ["cid"],
        "client_secret": ["secret"],
        "refresh_token": ["1//refresh"],
        "grant_type": ["refresh_token"],
    }


def test_refresh_google_token_raises_on_invalid_grant(respx_mock) -> None:
    from alp.connectors.google_auth import refresh_google_token

    respx_mock.post("https://oauth2.googleapis.com/token").respond(
        400, json={"error": "invalid_grant"}
    )
    with pytest.raises(httpx.HTTPStatusError):
        refresh_google_token("cid", "secret", "1//revoked")
