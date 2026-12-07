"""StreamableHTTPTransport against an in-memory HTTP server (httpx.MockTransport)."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from alp.mcp.client import MCPClient
from alp.mcp.protocol import MCPAuthError, MCPRequest, MCPTransportError
from alp.mcp.transport import StreamableHTTPTransport

URL = "https://mcp.example.test/mcp"

Handler = Callable[[httpx.Request], httpx.Response]


def _transport(handler: Handler, **kwargs) -> StreamableHTTPTransport:
    return StreamableHTTPTransport(
        URL, http_transport=httpx.MockTransport(handler), **kwargs
    )


def _json(body: object, *, status: int = 200, headers: dict | None = None):
    return httpx.Response(status, json=body, headers=headers or {})


def _sse(*messages: object, keep_open: bool = False, headers: dict | None = None):
    events = "".join(f"event: message\ndata: {json.dumps(m)}\n\n" for m in messages)

    def stream():
        yield events.encode()
        if keep_open:
            # A server may keep the stream open after the response; the
            # transport must stop reading once its answer arrived.
            raise AssertionError("transport read past the response event")

    return httpx.Response(
        200,
        headers={"content-type": "text/event-stream", **(headers or {})},
        content=stream(),
    )


def _result(request: httpx.Request, result: object) -> dict:
    body = json.loads(request.content)
    return {"jsonrpc": "2.0", "id": body["id"], "result": result}


class TestRequestsAndHeaders:
    def test_json_response(self):
        seen: list[httpx.Request] = []

        def handler(request):
            seen.append(request)
            return _json(_result(request, {"tools": []}))

        transport = _transport(handler)
        response = transport.send(MCPRequest(method="tools/list", id=1))

        assert response.result == {"tools": []}
        headers = seen[0].headers
        assert headers["content-type"] == "application/json"
        assert headers["accept"] == "application/json, text/event-stream"
        assert "authorization" not in headers
        assert "mcp-session-id" not in headers
        assert "mcp-protocol-version" not in headers

    def test_token_session_and_protocol_headers(self):
        seen: list[httpx.Request] = []

        def handler(request):
            seen.append(request)
            return _json(_result(request, {}), headers={"mcp-session-id": "sess-1"})

        transport = _transport(handler, token="secret-token")
        transport.send(MCPRequest(method="initialize", id=1))
        transport.set_protocol_version("2025-06-18")
        transport.send(MCPRequest(method="tools/list", id=2))

        assert seen[0].headers["authorization"] == "Bearer secret-token"
        assert "mcp-session-id" not in seen[0].headers
        assert seen[1].headers["mcp-session-id"] == "sess-1"
        assert seen[1].headers["mcp-protocol-version"] == "2025-06-18"

    def test_empty_token_sends_no_authorization(self):
        seen: list[httpx.Request] = []

        def handler(request):
            seen.append(request)
            return _json(_result(request, {}))

        _transport(handler, token="").send(MCPRequest(method="ping", id=1))
        assert "authorization" not in seen[0].headers

    def test_error_response_is_returned(self):
        def handler(request):
            body = json.loads(request.content)
            return _json(
                {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "error": {"code": -32601, "message": "Not found"},
                }
            )

        response = _transport(handler).send(MCPRequest(method="nope", id=7))
        assert response.error["code"] == -32601


class TestListeningStream:
    @staticmethod
    def _wait(condition, timeout=5.0):
        import time

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not condition():
            time.sleep(0.01)
        return condition()

    def test_get_stream_delivers_notices_and_stops_on_405(self, monkeypatch):
        monkeypatch.setattr(StreamableHTTPTransport, "LISTEN_RETRY_BASE", 0.0)
        gets: list[httpx.Request] = []
        posted: list[dict] = []
        notifications: list[str] = []

        def handler(request):
            if request.method == "GET":
                gets.append(request)
                if len(gets) == 1:
                    return _sse(
                        {
                            "jsonrpc": "2.0",
                            "method": "notifications/tools/list_changed",
                        },
                        {"jsonrpc": "2.0", "id": "srv-1", "method": "ping"},
                        # Nothing on this stream answers one of ALP's requests.
                        {"jsonrpc": "2.0", "id": None, "result": {}},
                    )
                return httpx.Response(405)
            body = json.loads(request.content)
            posted.append(body)
            return httpx.Response(202)

        transport = _transport(handler, token="tok")
        transport.on_notification = lambda method, params: notifications.append(method)
        transport._session_id = "sess-1"
        transport.set_protocol_version("2025-11-25")
        transport.start_listening()
        transport.start_listening()  # idempotent

        assert self._wait(lambda: len(gets) == 2)
        assert self._wait(
            lambda: (
                transport._listener is not None and not transport._listener.is_alive()
            )
        )
        assert notifications == ["notifications/tools/list_changed"]
        assert posted == [{"jsonrpc": "2.0", "id": "srv-1", "result": {}}]
        headers = gets[0].headers
        assert headers["accept"] == "text/event-stream"
        assert "content-type" not in headers
        assert headers["mcp-session-id"] == "sess-1"
        assert headers["mcp-protocol-version"] == "2025-11-25"
        assert headers["authorization"] == "Bearer tok"
        transport.close()

    @pytest.mark.parametrize("status", [401, 403, 404, 405])
    def test_client_errors_stop_listening_at_once(self, status):
        gets = []

        def handler(request):
            gets.append(request.method)
            return httpx.Response(status)

        transport = _transport(handler)
        transport.start_listening()
        assert self._wait(lambda: not transport._listener.is_alive())
        assert gets == ["GET"]
        transport.close()

    def test_repeated_failures_give_up(self, monkeypatch):
        monkeypatch.setattr(StreamableHTTPTransport, "LISTEN_RETRY_BASE", 0.0)
        gets = []

        def handler(request):
            gets.append(request.method)
            return httpx.Response(503)

        transport = _transport(handler)
        transport.start_listening()
        assert self._wait(lambda: not transport._listener.is_alive())
        assert len(gets) == StreamableHTTPTransport.LISTEN_MAX_FAILURES
        transport.close()

    def test_close_stops_the_listener(self, monkeypatch):
        monkeypatch.setattr(StreamableHTTPTransport, "LISTEN_RETRY_BASE", 30.0)

        def handler(request):
            return httpx.Response(503)

        transport = _transport(handler)
        transport.start_listening()
        assert self._wait(lambda: transport._listener is not None)
        listener = transport._listener
        transport.close()
        assert self._wait(lambda: not listener.is_alive(), timeout=2.0)
        transport.start_listening()  # a closed transport does not listen again
        assert transport._listener is listener

    @pytest.mark.parametrize("list_changed", [True, False])
    def test_client_listens_only_when_the_server_announces_changes(self, list_changed):
        gets = []

        def handler(request):
            if request.method == "GET":
                gets.append(request)
                return httpx.Response(405)
            body = json.loads(request.content)
            if body.get("method") == "initialize":
                return _json(
                    _result(
                        request,
                        {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {"tools": {"listChanged": list_changed}},
                            "serverInfo": {"name": "fake"},
                        },
                    )
                )
            return httpx.Response(202)

        transport = _transport(handler)
        client = MCPClient(transport)
        client.initialize()
        if list_changed:
            assert self._wait(lambda: len(gets) == 1)
        else:
            assert transport._listener is None
            assert gets == []
        client.close()


class TestEventStream:
    def test_skips_notifications_and_answers_server_requests(self):
        posted: list[dict] = []
        notifications: list[str] = []

        def handler(request):
            body = json.loads(request.content)
            posted.append(body)
            if body.get("method") == "tools/list":
                return _sse(
                    {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"},
                    {"jsonrpc": "2.0", "id": "srv-1", "method": "ping"},
                    {
                        "jsonrpc": "2.0",
                        "id": "srv-2",
                        "method": "sampling/createMessage",
                    },
                    {"jsonrpc": "2.0", "id": 99, "result": {"stale": True}},
                    _result(request, {"tools": [{"name": "echo"}]}),
                    keep_open=True,
                )
            return httpx.Response(202)

        transport = _transport(handler)
        transport.on_notification = lambda method, params: notifications.append(method)
        response = transport.send(MCPRequest(method="tools/list", id=3))

        assert response.result == {"tools": [{"name": "echo"}]}
        assert notifications == ["notifications/tools/list_changed"]
        replies = {msg["id"]: msg for msg in posted if "method" not in msg}
        assert replies["srv-1"]["result"] == {}
        assert replies["srv-2"]["error"]["code"] == -32601

    def test_multiline_data_event(self):
        def handler(request):
            payload = json.dumps(_result(request, {"ok": True}), indent=1)
            data = "".join(f"data: {line}\n" for line in payload.splitlines())
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=(": keep-alive\n\n" + data + "\n").encode(),
            )

        response = _transport(handler).send(MCPRequest(method="x", id=4))
        assert response.result == {"ok": True}

    def test_stream_without_answer_is_a_protocol_error(self):
        def handler(request):
            return _sse({"jsonrpc": "2.0", "method": "notifications/message"})

        with pytest.raises(MCPTransportError) as exc_info:
            _transport(handler).send(MCPRequest(method="x", id=5))
        assert exc_info.value.code == "protocol"


class TestFailures:
    @pytest.mark.parametrize(
        ("status", "headers", "token", "code"),
        [
            (
                401,
                {"www-authenticate": 'Bearer resource_metadata="https://a/b"'},
                None,
                "oauth_required",
            ),
            (401, {"www-authenticate": "Basic"}, None, "auth_required"),
            (401, {}, "bad-token", "auth_rejected"),
            (403, {}, "token", "forbidden"),
        ],
    )
    def test_auth_failures(self, status, headers, token, code):
        def handler(request):
            return httpx.Response(status, headers=headers)

        with pytest.raises(MCPAuthError) as exc_info:
            _transport(handler, token=token).send(MCPRequest(method="x", id=1))
        assert exc_info.value.code == code
        assert "bad-token" not in str(exc_info.value)

    def test_redirect_is_not_followed(self):
        calls: list[str] = []

        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(307, headers={"location": "https://evil.test/mcp"})

        with pytest.raises(MCPTransportError) as exc_info:
            _transport(handler, token="t").send(MCPRequest(method="x", id=1))
        assert exc_info.value.code == "redirect"
        assert "evil.test" in str(exc_info.value)
        assert calls == [URL]

    def test_session_expiry(self):
        responses = iter(
            [
                _json(
                    {"jsonrpc": "2.0", "id": 1, "result": {}},
                    headers={"mcp-session-id": "s"},
                ),
                httpx.Response(404),
            ]
        )
        transport = _transport(lambda request: next(responses))
        transport.send(MCPRequest(method="initialize", id=1))
        with pytest.raises(MCPTransportError) as exc_info:
            transport.send(MCPRequest(method="tools/list", id=2))
        assert exc_info.value.code == "session_expired"
        assert transport._session_id is None

    def test_plain_404_is_an_http_error(self):
        with pytest.raises(MCPTransportError) as exc_info:
            _transport(lambda r: httpx.Response(404)).send(MCPRequest(method="x", id=1))
        assert exc_info.value.code == "http_status"

    def test_429_is_rate_limited(self):
        with pytest.raises(MCPTransportError) as exc_info:
            _transport(lambda r: httpx.Response(429)).send(MCPRequest(method="x", id=1))
        assert exc_info.value.code == "rate_limited"
        assert "HTTP 429" in str(exc_info.value)

    def test_connect_error(self):
        def handler(request):
            raise httpx.ConnectError("refused")

        with pytest.raises(MCPTransportError) as exc_info:
            _transport(handler).send(MCPRequest(method="x", id=1))
        assert exc_info.value.code == "connect_failed"
        assert str(exc_info.value).endswith("https://mcp.example.test")  # no path

    def test_timeout(self):
        def handler(request):
            raise httpx.ReadTimeout("slow")

        with pytest.raises(MCPTransportError) as exc_info:
            _transport(handler).send(MCPRequest(method="x", id=1))
        assert exc_info.value.code == "timeout"

    def test_oversized_response(self):
        def handler(request):
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": 1, "result": "x" * 500}
            )

        with pytest.raises(MCPTransportError) as exc_info:
            _transport(handler, max_message_bytes=100).send(
                MCPRequest(method="x", id=1)
            )
        assert exc_info.value.code == "response_too_large"

    def test_empty_body(self):
        with pytest.raises(MCPTransportError) as exc_info:
            _transport(lambda r: httpx.Response(200)).send(MCPRequest(method="x", id=1))
        assert exc_info.value.code == "protocol"


class TestLifecycle:
    def test_notification_accepts_202(self):
        seen: list[httpx.Request] = []

        def handler(request):
            seen.append(request)
            return httpx.Response(202)

        _transport(handler).send_notification(
            MCPRequest(method="notifications/initialized", id=None)
        )
        assert "id" not in json.loads(seen[0].content)

    def test_close_deletes_session_and_rejects_later_requests(self):
        methods: list[str] = []

        def handler(request):
            methods.append(request.method)
            if request.method == "DELETE":
                assert request.headers["mcp-session-id"] == "sess-9"
                return httpx.Response(200)
            return _json(_result(request, {}), headers={"mcp-session-id": "sess-9"})

        transport = _transport(handler)
        transport.send(MCPRequest(method="initialize", id=1))
        transport.close()
        transport.close()  # idempotent

        assert methods == ["POST", "DELETE"]
        with pytest.raises(MCPTransportError) as exc_info:
            transport.send(MCPRequest(method="x", id=2))
        assert exc_info.value.code == "closed"

    def test_client_handshake_and_paginated_discovery(self):
        def handler(request):
            if request.method == "GET":
                return httpx.Response(405)  # No listening stream offered.
            body = json.loads(request.content)
            method = body.get("method")
            if method == "initialize":
                return _json(
                    _result(
                        request,
                        {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {"tools": {"listChanged": True}},
                            "serverInfo": {"name": "fake", "version": "1"},
                        },
                    ),
                    headers={"mcp-session-id": "abc"},
                )
            if method == "notifications/initialized":
                return httpx.Response(202)
            cursor = body.get("params", {}).get("cursor")
            if cursor is None:
                page = {
                    "tools": [{"name": "a", "inputSchema": {"type": "object"}}],
                    "nextCursor": "p2",
                }
            else:
                page = {"tools": [{"name": "b"}]}
            return _sse(_result(request, page))

        client = MCPClient(_transport(handler))
        client.initialize()
        tools = client.list_tools()

        assert [tool.name for tool in tools] == ["a", "b"]
        assert client.protocol_version == "2025-11-25"
        assert client.server_info == {"name": "fake", "version": "1"}
        client.close()
