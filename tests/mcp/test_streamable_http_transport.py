"""StreamableHTTPTransport against an in-memory HTTP server (httpx.MockTransport)."""

from __future__ import annotations

import base64
import json
import threading
import time
from collections.abc import Callable

import httpx
import pytest

from alp.mcp.client import MCPClient
from alp.mcp.protocol import (
    META_CLIENT_CAPABILITIES,
    META_PROTOCOL_VERSION,
    PROTOCOL_VERSION,
    MCPAuthError,
    MCPRequest,
    MCPTransportError,
)
from alp.mcp.transport import StreamableHTTPTransport, encode_header_value

URL = "https://mcp.example.test/mcp"

Handler = Callable[[httpx.Request], httpx.Response]


def _transport(handler: Handler, **kwargs) -> StreamableHTTPTransport:
    return StreamableHTTPTransport(
        URL, http_transport=httpx.MockTransport(handler), **kwargs
    )


def _req(method: str, params: dict | None = None, id: int = 1, **kw) -> MCPRequest:
    meta = {META_PROTOCOL_VERSION: PROTOCOL_VERSION, META_CLIENT_CAPABILITIES: {}}
    return MCPRequest(method, {**(params or {}), "_meta": meta}, id=id, **kw)


def _json(body: object, *, status: int = 200, headers: dict | None = None):
    return httpx.Response(status, json=body, headers=headers or {})


def _sse(*messages: object, keep_open: bool = False):
    events = "".join(f"event: message\ndata: {json.dumps(m)}\n\n" for m in messages)

    def stream():
        yield events.encode()
        if keep_open:
            # A server may keep the stream open after the response; the
            # transport must stop reading once its answer arrived.
            raise AssertionError("transport read past the response event")

    return httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content=stream()
    )


def _result(request: httpx.Request, result: object) -> dict:
    body = json.loads(request.content)
    return {"jsonrpc": "2.0", "id": body["id"], "result": result}


class TestRequestsAndHeaders:
    def test_json_response_and_required_headers(self):
        seen: list[httpx.Request] = []

        def handler(request):
            seen.append(request)
            return _json(_result(request, {"tools": []}))

        response = _transport(handler).send(_req("tools/list"))

        assert response.result == {"tools": []}
        headers = seen[0].headers
        assert seen[0].method == "POST"
        assert headers["content-type"] == "application/json"
        assert headers["accept"] == "application/json, text/event-stream"
        assert headers["mcp-protocol-version"] == PROTOCOL_VERSION
        assert headers["mcp-method"] == "tools/list"
        assert "mcp-name" not in headers
        assert "authorization" not in headers
        assert "mcp-session-id" not in headers

    def test_body_version_and_header_agree(self):
        seen: list[httpx.Request] = []

        def handler(request):
            seen.append(request)
            return _json(_result(request, {}))

        _transport(handler).send(_req("server/discover"))
        body = json.loads(seen[0].content)
        assert (
            body["params"]["_meta"][META_PROTOCOL_VERSION]
            == seen[0].headers["mcp-protocol-version"]
        )

    def test_tools_call_routing_headers(self):
        seen: list[httpx.Request] = []

        def handler(request):
            seen.append(request)
            return _json(_result(request, {"content": []}))

        _transport(handler).send(
            _req(
                "tools/call",
                {"name": "search", "arguments": {"region": "Zürich", "n": 3}},
                header_params={"Region": "Zürich", "Count": 3, "Flag": True},
            )
        )
        headers = seen[0].headers
        assert headers["mcp-method"] == "tools/call"
        assert headers["mcp-name"] == "search"
        encoded = base64.b64encode("Zürich".encode()).decode()
        assert headers["mcp-param-region"] == f"=?base64?{encoded}?="
        assert headers["mcp-param-count"] == "3"
        assert headers["mcp-param-flag"] == "true"
        assert "Region" not in json.loads(seen[0].content)

    def test_session_ids_are_never_echoed(self):
        seen: list[httpx.Request] = []

        def handler(request):
            seen.append(request)
            return _json(_result(request, {}), headers={"mcp-session-id": "sess-1"})

        transport = _transport(handler)
        transport.send(_req("server/discover", id=1))
        transport.send(_req("tools/list", id=2))
        assert all("mcp-session-id" not in r.headers for r in seen)

    def test_token(self):
        seen: list[httpx.Request] = []

        def handler(request):
            seen.append(request)
            return _json(_result(request, {}))

        _transport(handler, token="secret-token").send(_req("tools/list"))
        assert seen[0].headers["authorization"] == "Bearer secret-token"

    def test_empty_token_sends_no_authorization(self):
        seen: list[httpx.Request] = []

        def handler(request):
            seen.append(request)
            return _json(_result(request, {}))

        _transport(handler, token="").send(_req("tools/list"))
        assert "authorization" not in seen[0].headers

    def test_error_response_is_returned(self):
        def handler(request):
            body = json.loads(request.content)
            return _json(
                {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "error": {"code": -32603, "message": "x"},
                }
            )

        response = _transport(handler).send(_req("tools/list", id=7))
        assert response.error["code"] == -32603

    @pytest.mark.parametrize(("status", "code"), [(400, -32022), (404, -32601)])
    def test_modern_errors_on_4xx_are_returned(self, status, code):
        def handler(request):
            body = json.loads(request.content)
            return _json(
                {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "error": {"code": code, "message": "m"},
                },
                status=status,
            )

        response = _transport(handler).send(_req("server/discover", id=3))
        assert response.error["code"] == code


class TestHeaderEncoding:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("plain", "plain"),
            (True, "true"),
            (False, "false"),
            (42, "42"),
            (" padded", "=?base64?IHBhZGRlZA==?="),
            ("=?base64?abc?=", "=?base64?PT9iYXNlNjQ/YWJjPz0=?="),
            ("", "=?base64??="),
        ],
    )
    def test_values(self, value, expected):
        assert encode_header_value(value) == expected


class TestEventStream:
    def test_ignores_notifications_and_server_requests(self):
        posted: list[dict] = []

        def handler(request):
            body = json.loads(request.content)
            posted.append(body)
            return _sse(
                {"jsonrpc": "2.0", "method": "notifications/progress"},
                {"jsonrpc": "2.0", "id": "srv-1", "method": "ping"},
                {"jsonrpc": "2.0", "id": 99, "result": {"stale": True}},
                _result(request, {"tools": [{"name": "echo"}]}),
                keep_open=True,
            )

        response = _transport(handler).send(_req("tools/list", id=3))
        assert response.result == {"tools": [{"name": "echo"}]}
        assert len(posted) == 1  # nothing answered the server's request

    def test_multiline_data_event(self):
        def handler(request):
            payload = json.dumps(_result(request, {"ok": True}), indent=1)
            data = "".join(f"data: {line}\n" for line in payload.splitlines())
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=(": keep-alive\n\n" + data + "\n").encode(),
            )

        assert _transport(handler).send(_req("x", id=4)).result == {"ok": True}

    @pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
    def test_lines_and_characters_split_across_chunks(self, newline):
        """Only LF, CRLF and CR end a line; U+2028 is part of the text."""
        text = "a\u2028b\x85ü"

        def handler(request):
            payload = json.dumps(_result(request, text), ensure_ascii=False)
            events = f"event: message{newline}data: {payload}{newline}{newline}"
            chunks = (bytes([byte]) for byte in events.encode())
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=chunks
            )

        assert _transport(handler).send(_req("x")).result == text

    def test_a_line_that_never_ends_is_refused_early(self):
        """Regression: the size limit applied only once the line had ended."""
        read: list[int] = []

        def one_line():
            for index in range(1000):
                read.append(index)
                yield b"x" * 64

        def handler(request):
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=one_line()
            )

        with pytest.raises(MCPTransportError) as exc_info:
            _transport(handler, max_message_bytes=1000).send(_req("x"))
        assert exc_info.value.code == "response_too_large"
        assert len(read) < 20

    def test_stream_without_answer_is_a_protocol_error(self):
        def handler(request):
            return _sse({"jsonrpc": "2.0", "method": "notifications/message"})

        with pytest.raises(MCPTransportError) as exc_info:
            _transport(handler).send(_req("x", id=5))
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
        with pytest.raises(MCPAuthError) as exc_info:
            _transport(
                lambda r: httpx.Response(status, headers=headers), token=token
            ).send(_req("x"))
        assert exc_info.value.code == code
        assert "bad-token" not in str(exc_info.value)

    def test_redirect_is_not_followed(self):
        calls: list[str] = []

        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(307, headers={"location": "https://evil.test/mcp"})

        with pytest.raises(MCPTransportError) as exc_info:
            _transport(handler, token="t").send(_req("x"))
        assert exc_info.value.code == "redirect"
        assert "evil.test" in str(exc_info.value)
        assert calls == [URL]

    @pytest.mark.parametrize("status", [404, 405])
    def test_non_mcp_endpoint(self, status):
        with pytest.raises(MCPTransportError) as exc_info:
            _transport(lambda r: httpx.Response(status)).send(_req("x"))
        assert exc_info.value.code == "http_status"
        assert PROTOCOL_VERSION in str(exc_info.value)

    def test_400_without_json_rpc_body_is_an_http_error(self):
        with pytest.raises(MCPTransportError) as exc_info:
            _transport(lambda r: httpx.Response(400, text="bad")).send(_req("x"))
        assert exc_info.value.code == "http_status"

    def test_429_is_rate_limited(self):
        with pytest.raises(MCPTransportError) as exc_info:
            _transport(lambda r: httpx.Response(429)).send(_req("x"))
        assert exc_info.value.code == "rate_limited"

    def test_connect_error(self):
        def handler(request):
            raise httpx.ConnectError("refused")

        with pytest.raises(MCPTransportError) as exc_info:
            _transport(handler).send(_req("x"))
        assert exc_info.value.code == "connect_failed"
        assert str(exc_info.value).endswith("https://mcp.example.test")  # no path

    def test_timeout(self):
        def handler(request):
            raise httpx.ReadTimeout("slow")

        with pytest.raises(MCPTransportError) as exc_info:
            _transport(handler).send(_req("x"))
        assert exc_info.value.code == "timeout"

    def test_oversized_response(self):
        def handler(request):
            return httpx.Response(
                200, json={"jsonrpc": "2.0", "id": 1, "result": "x" * 500}
            )

        with pytest.raises(MCPTransportError) as exc_info:
            _transport(handler, max_message_bytes=100).send(_req("x"))
        assert exc_info.value.code == "response_too_large"

    def test_empty_body(self):
        def handler(request):
            return httpx.Response(200, headers={"content-type": "application/json"})

        with pytest.raises(MCPTransportError) as exc_info:
            _transport(handler).send(_req("x"))
        assert exc_info.value.code == "protocol"

    def test_unexpected_content_type(self):
        with pytest.raises(MCPTransportError) as exc_info:
            _transport(lambda r: httpx.Response(200, text="hi")).send(_req("x"))
        assert exc_info.value.code == "protocol"


class _LiveBody(httpx.SyncByteStream):
    """A body that sends *chunk* again and again, for three seconds at most."""

    def __init__(self, chunk: bytes, pause: float = 0.02) -> None:
        self._chunk = chunk
        self._pause = pause
        self.closed = threading.Event()

    def __iter__(self):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            yield self._chunk
            time.sleep(self._pause)

    def close(self) -> None:
        self.closed.set()


class TestDeadline:
    """Regression: only each read had a time limit, not the whole exchange."""

    @staticmethod
    def _time_out(transport: StreamableHTTPTransport) -> None:
        started = time.monotonic()
        with pytest.raises(MCPTransportError) as exc_info:
            transport.send(_req("x"), timeout=0.3)
        assert exc_info.value.code == "timeout"
        assert time.monotonic() - started < 1.5

    @pytest.mark.parametrize(
        ("content_type", "chunk"),
        [
            ("text/event-stream", b": keep-alive\n\n"),
            ("text/event-stream", b"x"),
            ("application/json", b" "),
        ],
    )
    def test_a_stream_that_stays_alive_ends_and_is_closed(self, content_type, chunk):
        body = _LiveBody(chunk)

        def handler(request):
            if json.loads(request.content)["id"] == 2:
                return _json(_result(request, "next"))
            return httpx.Response(
                200, headers={"content-type": content_type}, stream=body
            )

        transport = _transport(handler)
        self._time_out(transport)
        # The transport is free for the next request, and the server learns
        # that this one is cancelled.
        assert transport.send(_req("x", id=2), timeout=5).result == "next"
        assert body.closed.wait(1.5)
        transport.close()

    def test_a_read_that_starts_before_the_deadline_does_not_extend_it(self):
        body = _LiveBody(b": keep-alive\n\n", pause=2.5)

        def handler(request):
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, stream=body
            )

        self._time_out(_transport(handler))

    def test_slow_headers_do_not_extend_it(self):
        def handler(request):
            time.sleep(2.5)
            return _json(_result(request, {}))

        self._time_out(_transport(handler))


class TestLifecycle:
    def test_only_post_is_ever_sent(self):
        methods: list[str] = []

        def handler(request):
            methods.append(request.method)
            return _json(_result(request, {}), headers={"mcp-session-id": "s"})

        transport = _transport(handler)
        transport.send(_req("server/discover"))
        transport.close()
        transport.close()  # idempotent
        assert methods == ["POST"]
        with pytest.raises(MCPTransportError) as exc_info:
            transport.send(_req("x", id=2))
        assert exc_info.value.code == "closed"

    def test_client_discover_and_paginated_listing(self):
        def handler(request):
            assert request.method == "POST"
            body = json.loads(request.content)
            method = body["method"]
            assert request.headers["mcp-method"] == method
            if method == "server/discover":
                return _json(
                    _result(
                        request,
                        {
                            "resultType": "complete",
                            "supportedVersions": [PROTOCOL_VERSION],
                            "capabilities": {"tools": {}},
                            "ttlMs": 60_000,
                            "cacheScope": "public",
                            "_meta": {
                                "io.modelcontextprotocol/serverInfo": {
                                    "name": "fake",
                                    "version": "1",
                                }
                            },
                        },
                    )
                )
            cursor = body["params"].get("cursor")
            if cursor is None:
                page = {
                    "tools": [{"name": "a", "inputSchema": {"type": "object"}}],
                    "nextCursor": "p2",
                    "ttlMs": 60_000,
                    "cacheScope": "public",
                }
            else:
                page = {
                    "tools": [{"name": "b", "inputSchema": {"type": "object"}}],
                    "ttlMs": 60_000,
                    "cacheScope": "public",
                }
            return _sse(_result(request, page))

        client = MCPClient(_transport(handler))
        client.discover()
        tools = client.list_tools()
        assert [tool.name for tool in tools] == ["a", "b"]
        assert client.protocol_version == PROTOCOL_VERSION
        assert client.server_info == {"name": "fake", "version": "1"}
        assert client.tools_ttl_seconds == 60.0
        client.close()
