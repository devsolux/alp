"""Tests for GoogleMcpSession: the Google connectors' MCP client.

A stateless fake of a Google Workspace MCP endpoint answers through
``httpx.MockTransport``; nothing leaves the machine.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

import alp.connectors.google_mcp as google_mcp
from alp.connectors.google_mcp import (
    GOOGLE_MCP_SERVERS,
    GoogleMcpSession,
    GoogleMcpToolError,
    agent_result,
    google_agent_tools,
    tool_payload,
)
from alp.connectors.oauth import ReconnectRequiredError, SetupRequiredError
from tests.connectors.google_mcp_fake import FakeGoogleMcp, mcp_tool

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
    """Answers ``server/discover``, ``tools/list`` and ``tools/call`` as an
    MCP 2026-07-28 server would (no handshake, no session).

    *tools* answers ``tools/list`` (with *list_status* for the HTTP status of
    each answer, used one per request, then 200).
    """

    def __init__(
        self,
        handler: ToolHandler,
        *,
        tools: list[dict[str, Any]] | None = None,
        list_status: list[int] | None = None,
    ) -> None:
        self._handler = handler
        self._tools = tools or []
        self._list_status = list(list_status or [])
        self.requests: list[tuple[str, str | None, httpx.URL]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        method = body.get("method", "")
        auth = request.headers.get("authorization")
        self.requests.append((method, auth, request.url))
        if "id" not in body:
            return httpx.Response(202)
        if method == "server/discover":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "resultType": "complete",
                        "supportedVersions": ["2026-07-28"],
                        "capabilities": {"tools": {}},
                        "ttlMs": 0,
                        "cacheScope": "private",
                        "_meta": {
                            "io.modelcontextprotocol/serverInfo": {
                                "name": "StatelessServer",
                                "version": "ESF",
                            }
                        },
                    },
                },
            )
        if method == "tools/list":
            status = self._list_status.pop(0) if self._list_status else 200
            if status != 200:
                return httpx.Response(status, json={"error": "refused"})
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "resultType": "complete",
                        "tools": self._tools,
                        "ttlMs": 0,
                        "cacheScope": "private",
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
        return sum(1 for method, _, _ in self.requests if method == "server/discover")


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
        "docs": "https://docsmcp.googleapis.com/mcp/v1self",
        "sheets": "https://sheetsmcp.googleapis.com/mcp/v1self",
        "slides": "https://slidesmcp.googleapis.com/mcp/v1self",
        "calendar": "https://calendarmcp.googleapis.com/mcp/v1self",
        "chat": "https://chatmcp.googleapis.com/mcp/v1self",
        "tasks": "https://tasksmcp.googleapis.com/mcp/v1self",
        # People serves MCP from the People API, at /mcp/v1 only.
        "people": "https://people.googleapis.com/mcp/v1",
    }
    for server in GOOGLE_MCP_SERVERS.values():
        assert server.url.startswith(f"https://{server.mcp_api}/")


def test_every_server_has_its_own_tool_prefix() -> None:
    assert {key: s.tool_prefix for key, s in GOOGLE_MCP_SERVERS.items()} == {
        "gmail": "gmail",
        "drive": "gdrive",
        "docs": "gdocs",
        "sheets": "gsheets",
        "slides": "gslides",
        "calendar": "gcalendar",
        "chat": "gchat",
        "tasks": "gtasks",
        "people": "gpeople",
    }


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
        ("docs", ["docsmcp.googleapis.com", "docs.googleapis.com"], None),
        ("sheets", ["sheetsmcp.googleapis.com", "sheets.googleapis.com"], None),
        ("slides", ["slidesmcp.googleapis.com", "slides.googleapis.com"], None),
        ("chat", ["chatmcp.googleapis.com", "chat.googleapis.com"], None),
        ("people", ["Google People API (people.googleapis.com)"], "MCP API"),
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


# ---------------------------------------------------------------------------
# list_tools
# ---------------------------------------------------------------------------


def test_list_tools_returns_validated_specs(tmp_path: Path) -> None:
    server = FakeGoogleMcpServer(
        lambda *_: pytest.fail("no call expected"),
        tools=[
            mcp_tool("search_threads", read_only=True),
            {"name": "bad_schema", "inputSchema": {"type": "array"}},
        ],
    )
    creds = _credentials(tmp_path, access_token="ya29.current")
    with _session(server, creds) as session:
        specs = session.list_tools()

    assert [spec.name for spec in specs] == ["search_threads"]
    assert specs[0].metadata["annotations"] == {"readOnlyHint": True}
    assert [m for m, _, _ in server.requests if m == "tools/list"] == ["tools/list"]


def test_list_tools_renews_the_token_after_a_401(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        google_mcp,
        "refresh_google_token",
        lambda *_: {"access_token": "ya29.fresh", "expires_in": 3599},
    )
    server = FakeGoogleMcpServer(
        lambda *_: pytest.fail("no call expected"),
        tools=[mcp_tool("list_events", read_only=True)],
        list_status=[401],
    )
    creds = _credentials(
        tmp_path,
        access_token="ya29.stale",
        refresh_token="1//refresh",
        client_id="cid",
        client_secret="secret",
    )
    with _session(server, creds, product="calendar") as session:
        specs = session.list_tools()

    assert [spec.name for spec in specs] == ["list_events"]
    listed_with = [auth for m, auth, _ in server.requests if m == "tools/list"]
    assert listed_with == ["Bearer ya29.stale", "Bearer ya29.fresh"]


# ---------------------------------------------------------------------------
# Agent tools (google_agent_tools)
# ---------------------------------------------------------------------------

_GMAIL_TOOLS = [
    mcp_tool(
        "search_threads",
        read_only=True,
        description="Search Gmail threads.",
        properties={"query": {"type": "string"}},
    ),
    mcp_tool("create_draft", read_only=False),
    # No annotation: the name decides.
    mcp_tool("get_message"),
    mcp_tool("trash_message"),
    # Never offered: they message other people or need a scope ALP lacks.
    mcp_tool("send_message", read_only=False),
    mcp_tool("reply", read_only=False),
    mcp_tool("forward", read_only=False),
    mcp_tool("share_file", read_only=False),
    mcp_tool("create_filter", read_only=False),
    # Not a usable connector tool name.
    mcp_tool("x" * 70, read_only=True),
]


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Clock]:
    fake = _Clock()
    monkeypatch.setattr(google_mcp, "_clock", fake)
    google_mcp.clear_agent_tool_cache()
    yield fake
    google_mcp.clear_agent_tool_cache()


def _gmail_tools(fake: FakeGoogleMcp, path: str = "/creds/gmail.json") -> list:
    return google_agent_tools(
        "gmail",
        credentials_path=path,
        connector_id="gmail",
        connector_name="Gmail",
        session_factory=lambda _path: fake,
    )


def test_drive_never_offers_request_access(clock: _Clock) -> None:
    # request_access emails the file's owner: a message to another person.
    fake = FakeGoogleMcp(
        tools=[
            mcp_tool("search_files", read_only=True),
            mcp_tool("request_access", read_only=False),
        ]
    )
    tools = google_agent_tools(
        "drive",
        credentials_path="/creds/gdrive.json",
        connector_id="gdrive",
        connector_name="Google Drive",
        session_factory=lambda _path: fake,
    )
    assert [tool.spec.name for tool in tools] == ["gdrive_search_files"]


def test_agent_tools_are_named_flagged_and_filtered(clock: _Clock) -> None:
    fake = FakeGoogleMcp(tools=_GMAIL_TOOLS)

    tools = {tool.spec.name: tool for tool in _gmail_tools(fake)}

    assert sorted(tools) == [
        "gmail_create_draft",
        "gmail_get_message",
        "gmail_search_threads",
        "gmail_trash_message",
    ]
    assert {name: tool.writes for name, tool in tools.items()} == {
        "gmail_create_draft": True,
        "gmail_get_message": False,
        "gmail_search_threads": False,
        "gmail_trash_message": True,
    }
    search = tools["gmail_search_threads"].spec
    assert search.description == "[Gmail] Search Gmail threads."
    assert search.parameters["properties"] == {"query": {"type": "string"}}
    assert search.category == "connector"
    assert search.metadata["connector_id"] == "gmail"
    assert search.metadata["readOnlyHint"] is True
    assert tools["gmail_trash_message"].spec.metadata["destructiveHint"] is True


def test_agent_tool_names_follow_the_connector_tool_alphabet(clock: _Clock) -> None:
    fake = FakeGoogleMcp(
        tools=[mcp_tool("List-Events", read_only=True), mcp_tool("list_events")]
    )
    tools = google_agent_tools(
        "calendar",
        credentials_path="/creds/gcalendar.json",
        connector_id="gcalendar",
        connector_name="Google Calendar",
        session_factory=lambda _path: fake,
    )
    # Both normalize to one name; the first wins.
    assert [tool.spec.name for tool in tools] == ["gcalendar_list_events"]


def test_tool_list_is_cached_for_five_minutes(clock: _Clock) -> None:
    fake = FakeGoogleMcp(tools=_GMAIL_TOOLS)

    first = _gmail_tools(fake)
    clock.now += 299
    second = _gmail_tools(fake)
    assert fake.list_calls == 1
    assert [t.spec.name for t in first] == [t.spec.name for t in second]

    clock.now += 2
    _gmail_tools(fake)
    assert fake.list_calls == 2


def test_tool_lists_are_cached_per_credentials_file(clock: _Clock) -> None:
    fake = FakeGoogleMcp(tools=_GMAIL_TOOLS)
    _gmail_tools(fake, "/a/gmail.json")
    _gmail_tools(fake, "/b/gmail.json")
    assert fake.list_calls == 2


def test_failed_listing_returns_nothing_and_backs_off(
    clock: _Clock, caplog: pytest.LogCaptureFixture
) -> None:
    failing = FakeGoogleMcp(
        tools=ReconnectRequiredError("Gmail", "No Gmail access token is stored.")
    )
    with caplog.at_level("WARNING", logger="alp.connectors.google_mcp"):
        assert _gmail_tools(failing) == []
    assert "Could not list the Gmail MCP tools" in caplog.text

    working = FakeGoogleMcp(tools=_GMAIL_TOOLS)
    clock.now += 59
    assert _gmail_tools(working) == []
    assert working.list_calls == 0

    clock.now += 2
    assert len(_gmail_tools(working)) == 4
    assert working.list_calls == 1


def test_failed_refresh_keeps_the_last_good_list(clock: _Clock) -> None:
    _gmail_tools(FakeGoogleMcp(tools=_GMAIL_TOOLS))
    clock.now += 301

    failing = FakeGoogleMcp(tools=RuntimeError("connection reset"))
    assert len(_gmail_tools(failing)) == 4
    clock.now += 30
    assert len(_gmail_tools(failing)) == 4
    assert failing.list_calls == 1


def test_listing_failure_logs_no_token(
    tmp_path: Path, clock: _Clock, caplog: pytest.LogCaptureFixture
) -> None:
    server = FakeGoogleMcpServer(lambda *_: pytest.fail("no call"), list_status=[500])
    creds = _credentials(tmp_path, access_token="ya29.secret-token")

    with caplog.at_level("DEBUG"):
        tools = google_agent_tools(
            "drive",
            credentials_path=creds,
            connector_id="gdrive",
            connector_name="Google Drive",
            session_factory=lambda path: _session(server, path, product="drive"),
        )

    assert tools == []
    assert "Google Drive" in caplog.text
    assert "ya29" not in caplog.text


def test_agent_tool_call_returns_the_payload(clock: _Clock) -> None:
    fake = FakeGoogleMcp(
        {"search_threads": {"threads": [{"id": "t1"}], "nextPageToken": "p2"}},
        tools=_GMAIL_TOOLS,
    )
    tool = next(t for t in _gmail_tools(fake) if t.spec.name == "gmail_search_threads")

    result = tool.execute(query="from:alice", pageToken=None)

    assert result.success is True
    assert json.loads(result.content) == {
        "threads": [{"id": "t1"}],
        "nextPageToken": "p2",
    }
    assert result.metadata == {"connector_id": "gmail", "writes": False}
    # The upstream name is called; a null argument is left out.
    assert fake.calls == [("search_threads", {"query": "from:alice"}, True)]
    assert fake.closed is True


def test_write_tools_are_never_retried_after_a_429(clock: _Clock) -> None:
    fake = FakeGoogleMcp({"trash_message": {}}, tools=_GMAIL_TOOLS)
    tool = next(t for t in _gmail_tools(fake) if t.spec.name == "gmail_trash_message")

    result = tool.execute(messageId="m1")

    assert result.success is True
    assert result.content == "{}"
    assert fake.calls == [("trash_message", {"messageId": "m1"}, False)]


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ({"content": [{"type": "text", "text": '{"a": 1}'}]}, '{"a": 1}'),
        (
            {"content": [{"type": "text", "text": "# Notes\n\nPlain."}]},
            "# Notes\n\nPlain.",
        ),
        (
            {"content": [{"type": "image", "data": "AAAA", "mimeType": "image/png"}]},
            "[image content not shown]",
        ),
        ({"content": []}, "Done."),
    ],
)
def test_agent_tool_results_without_structured_content(
    clock: _Clock, result: dict, expected: str
) -> None:
    fake = FakeGoogleMcp({"get_message": result}, tools=_GMAIL_TOOLS)
    tool = next(t for t in _gmail_tools(fake) if t.spec.name == "gmail_get_message")
    assert tool.execute(messageId="m1").content == expected


def test_agent_tool_error_reaches_the_model(clock: _Clock) -> None:
    fake = FakeGoogleMcp(
        {
            "get_message": {
                "content": [{"type": "text", "text": "Message not found.\x1b[0m"}],
                "isError": True,
            }
        },
        tools=_GMAIL_TOOLS,
    )
    tool = next(t for t in _gmail_tools(fake) if t.spec.name == "gmail_get_message")

    result = tool.execute(messageId="missing")

    assert result.success is False
    assert result.content == "Gmail refused get_message: Message not found. [0m"


def test_agent_tool_protocol_error_reaches_the_model(clock: _Clock) -> None:
    fake = FakeGoogleMcp(
        {"get_message": GoogleMcpToolError("Gmail", "get_message", "Invalid params")},
        tools=_GMAIL_TOOLS,
    )
    tool = next(t for t in _gmail_tools(fake) if t.spec.name == "gmail_get_message")

    result = tool.execute(messageId=1)

    assert result.success is False
    assert result.content == "Gmail MCP tool get_message failed: Invalid params"


def test_agent_tool_reconnect_error_is_shown_as_written(clock: _Clock) -> None:
    fake = FakeGoogleMcp(
        {"get_message": ReconnectRequiredError("Gmail", "Google refused.")},
        tools=_GMAIL_TOOLS,
    )
    tool = next(t for t in _gmail_tools(fake) if t.spec.name == "gmail_get_message")

    result = tool.execute(messageId="m1")

    assert result.success is False
    assert "Disconnect Gmail and connect it again." in result.content


def test_agent_tool_call_renews_the_token_after_a_401(
    tmp_path: Path, clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end through GoogleMcpSession and the HTTP transport."""
    monkeypatch.setattr(
        google_mcp,
        "refresh_google_token",
        lambda *_: {"access_token": "ya29.fresh", "expires_in": 3599},
    )

    def handler(tool, arguments, auth):
        if auth == "Bearer ya29.stale":
            return _refused(401, "Request had invalid authentication credentials.")
        return _ok({"tasks": [{"id": "t1", "title": "Ship it"}]})

    server = FakeGoogleMcpServer(
        handler, tools=[mcp_tool("list_tasks", read_only=True)]
    )
    creds = _credentials(
        tmp_path,
        access_token="ya29.stale",
        refresh_token="1//refresh",
        client_id="cid",
        client_secret="secret",
    )
    tools = google_agent_tools(
        "tasks",
        credentials_path=creds,
        connector_id="google_tasks",
        connector_name="Google Tasks",
        session_factory=lambda path: _session(server, path, product="tasks"),
    )
    # This fake answers tools/list whatever the token; only the call refuses it.
    assert [t.spec.name for t in tools] == ["gtasks_list_tasks"]

    result = tools[0].execute()

    assert result.success is True
    assert json.loads(result.content) == {"tasks": [{"id": "t1", "title": "Ship it"}]}
    assert server.calls() == ["Bearer ya29.stale", "Bearer ya29.fresh"]
    assert json.loads(Path(creds).read_text())["access_token"] == "ya29.fresh"


def test_agent_result_prefers_structured_content() -> None:
    assert agent_result(
        "Gmail",
        "get_thread",
        {"structuredContent": {"id": "t1"}, "content": [{"type": "text", "text": "x"}]},
    ) == {"id": "t1"}


def test_google_connectors_register_when_alp_mcp_is_imported_first() -> None:
    # Regression: importing alp.mcp first (as `alp add` and the CLI do) loaded
    # alp.tools, every connector and this module while alp.mcp.client was
    # half-initialized. The ImportError was swallowed, so no Google connector
    # registered for the whole process.
    import subprocess
    import sys

    code = (
        "import sys, alp.mcp, alp.connectors\n"
        "from alp.core.registry import ConnectorRegistry\n"
        "wanted = {'gmail', 'gdrive', 'gcalendar', 'gchat', 'gdocs'}\n"
        "sys.exit(0 if wanted <= set(ConnectorRegistry.keys()) else 1)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr
