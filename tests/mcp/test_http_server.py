"""The Streamable HTTP binding of ALP's MCP server, over a real loopback socket.

Requests are sent with the standard library's ``http.client`` so every
header, including ``Host`` and ``Origin``, is under the test's control.
"""

from __future__ import annotations

import base64
import http.client
import json
import socket
import threading
import time

import pytest

from alp.core.types import ToolResult
from alp.mcp.http_server import (
    BindError,
    MCPHttpApp,
    _listen,
    allowed_hosts,
    check_bind_host,
)
from alp.mcp.protocol import (
    META_CLIENT_CAPABILITIES,
    META_PROTOCOL_VERSION,
    PROTOCOL_VERSION,
)
from alp.mcp.server import MCPServer
from alp.tools._stubs import BaseTool, ToolSpec
from alp.tools.calculator import CalculatorTool
from alp.tools.think import ThinkTool

uvicorn = pytest.importorskip("uvicorn")

META = {META_PROTOCOL_VERSION: PROTOCOL_VERSION, META_CLIENT_CAPABILITIES: {}}
ACCEPT = "application/json, text/event-stream"


class _GateTool(BaseTool):
    tool_id = "gate"

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="gate",
            description="test",
            parameters={"type": "object", "properties": {}},
        )

    def execute(self, **params) -> ToolResult:
        self.started.set()
        self.release.wait(timeout=10)
        return ToolResult(tool_name="gate", content="done", success=True)


class _Endpoint:
    def __init__(self, server: MCPServer, *, origins=frozenset()) -> None:
        self.server = server
        sock = _listen("127.0.0.1", 0)
        self.port = sock.getsockname()[1]
        self.app = MCPHttpApp(
            server, hosts=allowed_hosts("127.0.0.1", self.port), allowed_origins=origins
        )
        config = uvicorn.Config(
            self.app, lifespan="off", log_level="warning", access_log=False
        )
        self.uv = uvicorn.Server(config)
        self.thread = threading.Thread(
            target=self.uv.run, kwargs={"sockets": [sock]}, daemon=True
        )
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.uv.started and time.monotonic() < deadline:
            time.sleep(0.01)
        self._sock = sock

    def close(self) -> None:
        self.uv.should_exit = True
        self.thread.join(timeout=10)
        self.app.close()
        self._sock.close()

    def request(
        self,
        body,
        *,
        method: str = "POST",
        path: str = "/mcp",
        headers: dict[str, str] | None = None,
        host: str | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader(
                "Host", host if host is not None else f"127.0.0.1:{self.port}"
            )
            data = b""
            if body is not None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
            for name, value in (headers or {}).items():
                conn.putheader(name, value)
            conn.putheader("Content-Length", str(len(data)))
            conn.endheaders(data)
            response = conn.getresponse()
            return (
                response.status,
                {k.lower(): v for k, v in response.getheaders()},
                response.read(),
            )
        finally:
            conn.close()


def _body(method: str, params: dict | None = None, id=1, meta=True) -> dict:
    p = dict(params or {})
    if meta:
        p["_meta"] = dict(META)
    return {"jsonrpc": "2.0", "id": id, "method": method, "params": p}


def _headers(method: str, name: str | None = None, **extra) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "Accept": ACCEPT,
        "MCP-Protocol-Version": PROTOCOL_VERSION,
        "Mcp-Method": method,
    }
    if name is not None:
        headers["Mcp-Name"] = name
    headers.update(extra)
    return headers


@pytest.fixture
def endpoint():
    ep = _Endpoint(MCPServer([CalculatorTool(), ThinkTool()], binding="http"))
    yield ep
    ep.close()


def _call(ep, method="tools/list", params=None, name=None, **kw):
    return ep.request(_body(method, params), headers=_headers(method, name), **kw)


class TestHappyPath:
    def test_discover(self, endpoint):
        status, headers, body = _call(endpoint, "server/discover")
        assert status == 200
        assert headers["content-type"] == "application/json"
        assert headers["cache-control"] == "no-store"
        assert "mcp-session-id" not in headers
        result = json.loads(body)["result"]
        assert result["supportedVersions"] == [PROTOCOL_VERSION]

    def test_tools_call(self, endpoint):
        status, _, body = _call(
            endpoint,
            "tools/call",
            {"name": "calculator", "arguments": {"expression": "32*32"}},
            name="calculator",
        )
        assert status == 200
        assert json.loads(body)["result"]["content"][0]["text"] == "1024.0"

    def test_base64_mcp_name(self, endpoint):
        encoded = "=?base64?" + base64.b64encode(b"think").decode() + "?="
        status, _, body = endpoint.request(
            _body("tools/call", {"name": "think", "arguments": {"thought": "t"}}),
            headers=_headers("tools/call", encoded),
        )
        assert status == 200, body

    def test_session_headers_are_ignored(self, endpoint):
        status, headers, _ = endpoint.request(
            _body("tools/list"),
            headers=_headers(
                "tools/list", **{"Mcp-Session-Id": "abc", "Last-Event-ID": "5"}
            ),
        )
        assert status == 200
        assert "mcp-session-id" not in headers

    def test_accept_wildcard(self, endpoint):
        status, _, _ = endpoint.request(
            _body("tools/list"), headers=_headers("tools/list", Accept="*/*")
        )
        assert status == 200


class TestRejections:
    @pytest.mark.parametrize("method", ["GET", "DELETE", "PUT"])
    def test_non_post_is_405(self, endpoint, method):
        status, headers, _ = endpoint.request(
            None, method=method, headers={"Accept": ACCEPT}
        )
        assert status == 405
        assert headers["allow"] == "POST"

    def test_other_path_is_404(self, endpoint):
        status, _, _ = endpoint.request(
            _body("tools/list"), path="/v1/mcp", headers=_headers("tools/list")
        )
        assert status == 404

    @pytest.mark.parametrize(
        "host", ["evil.test", "evil.test:80", "127.0.0.1:1", "localhost"]
    )
    def test_unexpected_host_is_403(self, endpoint, host):
        status, _, _ = endpoint.request(
            _body("tools/list"), headers=_headers("tools/list"), host=host
        )
        assert status == 403

    def test_localhost_alias_is_allowed(self, endpoint):
        status, _, _ = endpoint.request(
            _body("tools/list"),
            headers=_headers("tools/list"),
            host=f"localhost:{endpoint.port}",
        )
        assert status == 200

    def test_origin_is_403_unless_allowed(self, endpoint):
        status, _, _ = endpoint.request(
            _body("tools/list"),
            headers=_headers("tools/list", Origin="https://evil.test"),
        )
        assert status == 403

    def test_allowed_origin(self):
        ep = _Endpoint(
            MCPServer([ThinkTool()]), origins=frozenset({"http://localhost:3000"})
        )
        try:
            status, _, _ = ep.request(
                _body("tools/list"),
                headers=_headers("tools/list", Origin="http://localhost:3000"),
            )
            assert status == 200
        finally:
            ep.close()

    def test_content_type_is_415(self, endpoint):
        status, _, _ = endpoint.request(
            _body("tools/list"),
            headers=_headers("tools/list", **{"Content-Type": "text/plain"}),
        )
        assert status == 415

    @pytest.mark.parametrize("accept", ["application/json", "text/event-stream", ""])
    def test_accept_is_406(self, endpoint, accept):
        status, _, _ = endpoint.request(
            _body("tools/list"), headers=_headers("tools/list", Accept=accept)
        )
        assert status == 406

    def test_body_too_large_is_413(self, endpoint):
        status, _, _ = endpoint.request(
            b'{"pad":"' + b"x" * (1024 * 1024 + 10) + b'"}',
            headers=_headers("tools/list"),
        )
        assert status == 413

    def test_parse_error_is_400(self, endpoint):
        status, _, body = endpoint.request(b"{nope", headers=_headers("tools/list"))
        assert status == 400
        assert json.loads(body)["error"]["code"] == -32700

    @pytest.mark.parametrize(
        "message",
        [
            [{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}],
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {}},
            {"jsonrpc": "2.0", "id": 1, "result": {}},
        ],
    )
    def test_non_requests_are_400(self, endpoint, message):
        status, _, body = endpoint.request(message, headers=_headers("tools/list"))
        assert status == 400
        assert json.loads(body)["error"]["code"] == -32600

    def test_legacy_initialize_is_400_unsupported_version(self, endpoint):
        status, headers, body = endpoint.request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {}},
            },
            headers={"Content-Type": "application/json", "Accept": ACCEPT},
        )
        assert status == 400
        error = json.loads(body)["error"]
        assert error["code"] == -32022
        assert error["data"]["supported"] == [PROTOCOL_VERSION]
        assert "mcp-session-id" not in headers

    def test_missing_meta_is_400_invalid_params(self, endpoint):
        status, _, body = endpoint.request(
            _body("tools/list", meta=False), headers=_headers("tools/list")
        )
        assert status == 400
        assert json.loads(body)["error"]["code"] == -32602

    @pytest.mark.parametrize(
        "override",
        [
            {"MCP-Protocol-Version": "2025-11-25"},
            {"Mcp-Method": "tools/call"},
        ],
    )
    def test_header_mismatch_is_400(self, endpoint, override):
        status, _, body = endpoint.request(
            _body("tools/list"), headers=_headers("tools/list", **override)
        )
        assert status == 400
        assert json.loads(body)["error"]["code"] == -32020

    def test_missing_routing_header_is_400(self, endpoint):
        headers = _headers("tools/list")
        del headers["Mcp-Method"]
        status, _, body = endpoint.request(_body("tools/list"), headers=headers)
        assert status == 400
        assert json.loads(body)["error"]["code"] == -32020

    def test_tools_call_needs_matching_mcp_name(self, endpoint):
        params = {"name": "calculator", "arguments": {"expression": "1"}}
        for name in (None, "think", "=?base64?!!!?="):
            status, _, body = endpoint.request(
                _body("tools/call", params), headers=_headers("tools/call", name)
            )
            assert status == 400
            assert json.loads(body)["error"]["code"] == -32020

    def test_other_version_with_matching_header_is_400_unsupported(self, endpoint):
        body = _body("tools/list")
        body["params"]["_meta"][META_PROTOCOL_VERSION] = "2025-11-25"
        status, _, raw = endpoint.request(
            body,
            headers=_headers("tools/list", **{"MCP-Protocol-Version": "2025-11-25"}),
        )
        assert status == 400
        assert json.loads(raw)["error"]["code"] == -32022

    @pytest.mark.parametrize("method", ["ping", "resources/list"])
    def test_unknown_method_is_404(self, endpoint, method):
        status, _, body = _call(endpoint, method)
        assert status == 404
        assert json.loads(body)["error"]["code"] == -32601

    def test_rejected_calls_never_run_a_tool(self):
        tool = _GateTool()
        tool.release.set()
        ep = _Endpoint(MCPServer([tool]))
        try:
            ep.request(
                _body("tools/call", {"name": "gate"}),
                headers=_headers("tools/call", "x"),
            )
            ep.request(
                _body("tools/call", {"name": "gate"}, meta=False),
                headers=_headers("tools/call", "gate"),
            )
            assert not tool.started.is_set()
        finally:
            ep.close()


class TestCancellation:
    def test_disconnect_cancels_the_run(self):
        tool = _GateTool()
        server = MCPServer([tool])
        runs = []
        real_new_run = server.new_run

        def tracking_new_run():
            run = real_new_run()
            runs.append(run)
            return run

        server.new_run = tracking_new_run
        ep = _Endpoint(server)
        try:
            body = json.dumps(_body("tools/call", {"name": "gate"})).encode()
            sock = socket.create_connection(("127.0.0.1", ep.port), timeout=5)
            head = "".join(
                f"{k}: {v}\r\n" for k, v in _headers("tools/call", "gate").items()
            )
            sock.sendall(
                (
                    f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{ep.port}\r\n{head}"
                    f"Content-Length: {len(body)}\r\n\r\n"
                ).encode()
                + body
            )
            assert tool.started.wait(timeout=5)
            sock.close()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not (runs and runs[0].cancelled):
                time.sleep(0.02)
            assert runs and runs[0].cancelled
        finally:
            tool.release.set()
            ep.close()


class TestBindPolicy:
    @pytest.mark.parametrize(
        "host", ["127.0.0.1", "127.0.0.2", "::1", "[::1]", "localhost"]
    )
    def test_loopback_allowed(self, host):
        check_bind_host(host)

    @pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.10", "example.com"])
    def test_other_addresses_refused(self, host):
        with pytest.raises(BindError):
            check_bind_host(host)

    def test_allowed_hosts(self):
        assert allowed_hosts("127.0.0.1", 8765) == frozenset(
            {"127.0.0.1:8765", "localhost:8765", "[::1]:8765"}
        )
